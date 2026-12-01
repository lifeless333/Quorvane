"""Read a completed desktop run's chain without opening its signing keys."""
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
import sqlite3

from .codec import address, digest, parse
from .core import genesis_id


ROLE_NAMES = {
    "customer": "Заказчик",
    "worker": "Исполнитель",
    "verifier": "Проверяющий",
    "producer": "Производитель",
}


@dataclass(frozen=True)
class LedgerView:
    accounts: dict
    names: dict
    blocks: list
    activity: list
    jobs: list

    def name(self, account_id):
        return self.names.get(account_id, "Другой адрес")


def open_ledger(session, job_events):
    return open_network(session / "network", job_events)


def open_network(network, job_events=()):
    genesis = parse((network / "genesis.json").read_bytes())
    uri = (network / "producer.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        meta = dict(db.execute("SELECT key, value FROM meta WHERE key IN ('chain', 'state')"))
        if meta["chain"].decode("ascii") != genesis_id(genesis):
            raise ValueError("Blockchain database belongs to another run")
        state = parse(meta["state"])
        blocks = [(identity, parse(body)) for identity, body in
                  db.execute("SELECT id, body FROM block ORDER BY height DESC")]

    roles = defaultdict(list)
    for role in ("verifier", "producer"):
        roles[address(genesis[f"{role}_key"])].append(ROLE_NAMES[role])
    for account_id in genesis["alloc"]:
        roles[account_id].append(ROLE_NAMES["customer"])
    for event in job_events:
        for role, account_id in event.get("roles", {}).items():
            name = ROLE_NAMES.get(role)
            if name and name not in roles[account_id]:
                roles[account_id].append(name)
    for job in state["jobs"].values():
        worker = job.get("worker")
        if worker and ROLE_NAMES["worker"] not in roles[worker]:
            roles[worker].append(ROLE_NAMES["worker"])
    names = {account_id: " / ".join(labels) for account_id, labels in roles.items()}

    activity = []
    jobs = []
    for _, block in blocks:
        for tx in reversed(block["txs"]):
            body = tx["body"]
            kind, payload = body["type"], body["payload"]
            height = int(block["header"]["height"])
            if kind == "CREATE_JOB":
                job_id = digest("VCT:TX:1", body)
                jobs.append({"id": job_id, "height": height, "data": state["jobs"][job_id]})
            if kind not in ("TRANSFER", "SETTLE_JOB"):
                continue
            identity = digest("VCT:TX:1", body)
            if kind == "TRANSFER":
                recipient = payload["to"]
                names.setdefault(recipient, "Получатель перевода")
                activity.append({"kind": kind, "height": height, "id": identity,
                                 "amount": int(payload["amount"]), "from": address(body["pub"]),
                                 "to": recipient})
            else:
                job = state["jobs"][payload["job_id"]]
                activity.append({"kind": kind, "height": height, "id": identity,
                                 "amount": int(job["spec"]["price"]), "job": payload["job_id"],
                                 "from": job["customer"], "to": job["worker"], "receipt": job["receipt"]})
    return LedgerView(state["accounts"], names, blocks, activity, jobs)
