"""Run signed batch settlement on an isolated Genesis producer and replica."""
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
from secrets import token_hex
import subprocess
import sys
from tempfile import mkdtemp

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .batches import PILOT_NETWORK, challenge_checks, check_count, partition
from .client import Client, wait_for
from .codec import address, public_key, read_key, require
from .parallel_pilot import pilot


class BatchLedger:
    def __init__(self, producer, replica, directory, budget, update, verification):
        self.producer, self.replica = producer, replica
        self.customer = read_key(directory / "customer.key")
        self.verifier = read_key(directory / "verifier.key")
        self.budget, self.update = budget, update
        self.verification = verification
        self.batch_id = None

    def open(self, profile, hashes, worker_count):
        self.update("status", "Резервирую бюджет пакета в Genesis…")
        miners = [Ed25519PrivateKey.generate() for _ in range(worker_count)]
        self.keys = [public_key(key) for key in miners]
        transaction = self.producer.send(self.customer, "OPEN_BATCH_V2", {
            "model": profile, "inputs": hashes, "workers": self.keys, "price": str(self.budget),
            "mode": self.verification,
        })
        self.batch_id = transaction["tx_id"]
        return self.batch_id, [key.private_bytes_raw() for key in miners]

    def challenge(self, shards, reassigned):
        self.update("status", "Фиксирую подписанные результаты в Genesis…")
        for entry in reassigned:
            self.producer.send(self.customer, "REASSIGN_SHARD", {
                "batch_id": self.batch_id, "slot": str(entry["slot"] - 1),
                "worker": self.keys[entry["to_worker"] - 1],
            })
        commit = self.producer.send(self.customer, "COMMIT_BATCH", {
            "batch_id": self.batch_id,
            "outputs": [{"root": shard["root"], "sig": shard["sig"]} for shard in shards],
        })
        self.update("stage", ("commit", f"Блок {commit['height']}"))
        self.update("status", "Фиксация подтверждена. Выбираю элементы в следующем блоке…")
        seed = token_hex(32)
        challenge = self.producer.send(self.verifier, "CHALLENGE_BATCH",
                                       {"batch_id": self.batch_id, "seed": seed})
        batch = self.producer.get("batches/" + self.batch_id)
        require(batch["status"] == "CHALLENGED" and int(challenge["height"]) > int(commit["height"])
                and batch["challenge_seed"] == seed and batch["commit_tx"] == commit["tx_id"],
                "Invalid challenge")
        checked = challenge_checks(self.batch_id, batch, seed)
        require(checked == [[int(i) for i in shard["checked"]] for shard in batch["shards"]],
                "Selection does not match the challenge")
        require([shard["root"] for shard in shards] == [shard["root"] for shard in batch["shards"]],
                "Commitment roots differ")
        self.update("stage", ("challenge", f"Блок {challenge['height']}"))
        return checked

    def settle(self, shards, evidence):
        from .__main__ import compare

        self.update("status", "Проверка прошла. Провожу выплаты в Genesis…")
        evidence_hash = self.producer.upload(evidence)
        transaction = self.producer.send(self.verifier, "SETTLE_BATCH_PROVEN", {
            "batch_id": self.batch_id, "evidence_hash": evidence_hash,
        })
        aligned = compare(self.producer, self.replica, announce=False)
        route = "batches/" + self.batch_id
        batch = self.producer.get(route)
        require(batch["status"] == "SETTLED" and batch["evidence_hash"] == evidence_hash
                and self.replica.get(route) == batch,
                "Replica disagrees about the payout")
        balances = {key: int(self.producer.get("accounts/" + address(key))["balance"]) for key in self.keys}
        payouts = {key: 0 for key in self.keys}
        for result, record in zip(shards, batch["shards"], strict=True):
            key = self.keys[result["worker"] - 1]
            require(record["worker"] == key, "Payout recipient differs from the process that signed the result")
            receipt = record["receipt"]
            amount = int(receipt["worker_pay"]) + int(receipt["reward"])
            result["payout_atoms"] = amount
            result["budget_atoms"] = int(record["budget"])
            payouts[key] += amount
        require(balances == payouts, "On-chain balance differs from the verified receipts")
        return {"batch_id": self.batch_id, "transaction": transaction["tx_id"],
                "height": int(transaction["height"]), "replica_height": aligned["height"],
                "commit_height": int(batch["commit_height"]), "challenge_height": int(batch["challenge_height"]),
                "evidence_hash": evidence_hash,
                "budget_atoms": self.budget, "paid_atoms": sum(payouts.values()),
                "accounts": [{"worker": i + 1, "address": address(key), "balance_atoms": balances[key]}
                             for i, key in enumerate(self.keys)]}

    def refund(self):
        if self.batch_id:
            route = "batches/" + self.batch_id
            if self.producer.get(route)["status"] in ("OPEN", "COMMITTED", "CHALLENGED"):
                self.producer.send(self.customer, "CANCEL_BATCH", {"batch_id": self.batch_id})


def paid_pilot(inputs, model_path, workers, budget, update=lambda kind, data: None, *,
               simulate_failure=False, run_dir=Path("run/settlements"), operation="images",
               verification="VP1"):
    from .__main__ import init, join, ready
    from .dashboard import loopback_ports

    for first, stop in partition(len(inputs), workers):
        check_count(verification, stop - first)
    require(budget >= len(inputs), "The budget must cover at least one atom per element")
    run_dir.mkdir(parents=True, exist_ok=True)
    prefix = datetime.now().strftime("%Y-%m-%d_%H-%M-%S_")
    directory = Path(mkdtemp(prefix=prefix, dir=run_dir))
    chain = init(directory, PILOT_NETWORK, announce=False)
    ports = loopback_ports()
    producer, replica = [Client(f"http://127.0.0.1:{port}") for port in ports]
    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe":
        executable = executable.with_name("python.exe")

    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    update("status", "Запускаю отдельную цепочку и реплику…")
    with ExitStack() as stack:
        def start(role, config, port):
            log = stack.enter_context((directory / f"{role}.log").open("wb"))
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            process = subprocess.Popen([str(executable), "-m", "vectra", "node", "--role", role,
                                        "--config", str(config), "--port", str(port)],
                                       stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
            stack.callback(stop, process)

        start("producer", directory / "producer.json", ports[0])
        status = wait_for(lambda: ready(producer), 20)
        require(status["chain_id"] == chain, "Producer port belongs to a different chain")
        join(directory / "replica", producer.url, chain, announce=False)
        start("replica", directory / "replica" / "replica.json", ports[1])
        status = wait_for(lambda: ready(replica), 20)
        require(status["chain_id"] == chain, "Replica port belongs to a different chain")
        ledger = BatchLedger(producer, replica, directory, budget, update, verification)
        try:
            report = pilot(inputs, model_path, workers, update, simulate_failure=simulate_failure,
                           ledger=ledger, operation=operation, verification=verification)
        except Exception:
            try:
                ledger.refund()
            except Exception as error:
                raise RuntimeError(f"Не подтверждён возврат бюджета. Журнал: {directory}. {error}") from error
            raise
        report["settlement"]["directory"] = str(directory)
        (directory / "settlement.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report
