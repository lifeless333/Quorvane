"""Command line for running and demonstrating Genesis."""
import argparse
import json
import platform
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
from contextlib import ExitStack
from pathlib import Path

from .client import Client, wait_for
from .codec import (
    ATOM, INITIAL, RuleError, address, canon, new_key, parse, parse_test_budget,
    public_key, read_key, require, sha,
)
from .compute import demo_model
from .core import block_id, genesis_id, valid_network
from .history import log_event
from .image_batch import checked_count, read_batch
from .persistence import archive_chain, writer_lease
from .workflows import demo, emit, worker


def empty(directory):
    require(not directory.exists() or not any(directory.iterdir()), "Directory must be empty")
    directory.mkdir(parents=True, exist_ok=True)


def save(path, data):
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_bytes(canon(data))
    temporary.replace(path)


def load(path):
    return parse(path.read_bytes())


def init(directory, network, *, announce=True):
    valid_network(network)
    empty(directory)
    producer, verifier, customer, _ = (
        new_key(directory / f"{role}.key")
        for role in ("producer", "verifier", "customer", "demo-recipient")
    )
    model = demo_model()
    genesis = {"v": "1", "network": network, "producer_key": public_key(producer),
               "verifier_key": public_key(verifier),
               "alloc": {address(public_key(customer)): str(INITIAL)},
               "model_hash": sha(canon(model)).hex()}
    chain = genesis_id(genesis)
    save(directory / "genesis.json", genesis)
    save(directory / "model.json", model)
    save(directory / "producer.json", {"db": "producer.sqlite", "key": "producer.key"})
    if announce:
        emit("genesis", chain_id=chain, directory=str(directory))
    return chain


def join(directory, upstream, chain, *, announce=True):
    genesis = Client(upstream).get("genesis")
    require(genesis_id(genesis) == chain, "Unexpected chain ID")
    empty(directory)
    save(directory / "genesis.json", genesis)
    save(directory / "replica.json", {"db": "replica.sqlite", "upstream": upstream})
    if announce:
        emit("joined", chain_id=chain, directory=str(directory))


def node(args):
    import uvicorn

    from .api import Node, application
    from .store import Store

    directory = args.config.parent
    config = load(args.config)
    genesis = load(directory / "genesis.json")
    database = directory / config["db"]
    with writer_lease(database.with_suffix(".writer-lock.sqlite")):
        store = Store(database, genesis)
        key = None
        if args.role == "producer":
            key = read_key(directory / config["key"])
            require(public_key(key) == genesis["producer_key"], "Producer key does not match genesis")
            store.put_blob(genesis["model_hash"], (directory / "model.json").read_bytes())
        uvicorn.run(application(Node(store, args.role, key, config.get("upstream"))),
                    host=args.host, port=args.port, access_log=False)


def compare(left, right, *, announce=True):
    origin = left.get("status")
    target = int(origin["height"])

    def aligned():
        current = left.get("status")
        replica = right.get("status")
        require(current["chain_id"] == replica["chain_id"], "Different networks")
        require(current["halted"] == replica["halted"] == "0", "Halted node")
        common = min(int(current["height"]), int(replica["height"]))
        if common:
            pair = [client.get(f"blocks/{common}") for client in (left, right)]
            require(block_id(pair[0]) == block_id(pair[1])
                    and pair[0]["header"]["state_root"] == pair[1]["header"]["state_root"],
                    "Replicas disagree")
        if common >= target and common:
            return {"height": common, "block_id": block_id(pair[0]),
                    "state_root": pair[0]["header"]["state_root"],
                    "lag": int(current["height"]) - int(replica["height"])}
        return None

    result = wait_for(aligned, 30)
    if announce:
        emit("replica_aligned", **result)
    return result


def ready(client):
    try:
        return client.get("status")
    except (urllib.error.URLError, TimeoutError):
        return None


class MemorySampler:
    def __init__(self, processes):
        self.processes = processes
        self.stop = threading.Event()
        self.peak = 0
        self.samples = 0

    def __enter__(self):
        import psutil

        def measure():
            while not self.stop.is_set():
                total = psutil.Process().memory_info().rss
                for process in tuple(self.processes):
                    try:
                        total += psutil.Process(process.pid).memory_info().rss
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                self.peak = max(self.peak, total)
                self.samples += 1
                self.stop.wait(1)

        self.thread = threading.Thread(target=measure, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()


def prepare_shared(network):
    if not network.exists():
        with tempfile.TemporaryDirectory(dir=network.parent) as directory:
            staged = Path(directory) / "network"
            init(staged, "vectra-local-shared", announce=False)
            new_key(staged / "worker.key")
            staged.rename(network)
    chain = genesis_id(load(network / "genesis.json"))
    emit("genesis", chain_id=chain, directory=str(network))
    return chain


def recover_previous_job(client, customer):
    jobs = client.get("jobs")["jobs"]
    if not jobs:
        return
    emit("recovering")
    owner = address(public_key(customer))
    for job in jobs:
        action = {"OPEN": "CANCEL_JOB", "VERIFIED": "SETTLE_JOB"}.get(job["status"])
        if job["customer"] == owner and action:
            route = "jobs/" + job["job_id"]
            try:
                client.send(customer, action, {"job_id": job["job_id"]})
            except RuleError:
                if client.get(route)["status"] == job["status"]:
                    raise
    wait_for(lambda: True if not client.get("jobs")["jobs"] else None, timeout=150)


def local(args, budget=None, shared=None, batch=None):
    directory = args.dir
    started = time.monotonic()
    network = shared or directory
    if shared is not None:
        empty(directory)
        chain = prepare_shared(shared)
    else:
        chain = init(directory, "vectra-genesis-local")
    emit("session_started", run_type="manual" if budget is not None else "demo", mode=args.mode,
         budget_atoms=budget, storage="shared" if shared is not None else "isolated",
         input_type="images" if batch is not None else "sample")
    left = f"http://127.0.0.1:{args.producer_port}"
    right = f"http://127.0.0.1:{args.replica_port}"
    root_client, replica = Client(left), Client(right)
    processes = []
    cases = {"vp1": ("VP1", "passed"), "vp2": ("VP2", "passed"),
             "reject": ("VP2", "rejected"), "manual": (args.mode, "passed")}
    schedule = ["manual"] if budget is not None else args.cases.split(",")

    def stop_process(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    with ExitStack() as stack:
        def spawn(log_name, *argv):
            logfile = stack.enter_context((directory / log_name).open("wb"))
            process = subprocess.Popen([sys.executable, "-m", "vectra", *map(str, argv)],
                                       stdout=logfile, stderr=subprocess.STDOUT)
            processes.append(process)
            stack.callback(stop_process, process)
            return process

        memory = stack.enter_context(MemorySampler(processes))
        spawn("producer.log", "node", "--role", "producer", "--config",
              network / "producer.json", "--port", args.producer_port)
        status = wait_for(lambda: ready(root_client), 25)
        require(status["chain_id"] == chain and status["role"] == "producer",
                "Producer port belongs to another run")
        replica_dir = network / "replica"
        if shared is not None and (replica_dir / "replica.json").is_file():
            require(genesis_id(load(replica_dir / "genesis.json")) == chain,
                    "Saved replica belongs to another network")
            save(replica_dir / "replica.json", {"db": "replica.sqlite", "upstream": left})
            emit("joined", chain_id=chain)
        else:
            join(replica_dir, left, chain)
        spawn("replica.log", "node", "--role", "replica", "--config",
              replica_dir / "replica.json", "--port", args.replica_port)
        status = wait_for(lambda: ready(replica), 25)
        require(status["chain_id"] == chain and status["role"] == "replica",
                "Replica port belongs to another run")
        key = network / "worker.key"
        if shared is not None:
            recover_previous_job(root_client, read_key(network / "customer.key"))
        else:
            new_key(key)
        for step, case in enumerate(schedule, 1):
            mode, expected = cases[case]
            options = ("--demo-fault", "wrong-sample") if case == "reject" else ()
            worker_log = f"worker-{step}-{case}.log"
            def start_worker(job_id=None):
                extra = ("--job-id", job_id) if job_id is not None else ()
                return spawn(worker_log, "worker", "--api", left, "--key", key,
                             "--once", *options, *extra)

            process = None

            def assign_worker(job_id):
                nonlocal process
                process = start_worker(job_id)

            if shared is None:
                process = start_worker()
            case_started = time.monotonic()
            demo(root_client, network, mode, expected, read_key,
                 price=budget if budget is not None else 100 * ATOM, include_transfer=budget is None,
                 on_created=assign_worker if shared is not None else None, batch=batch)
            require(process.wait(timeout=10) == 0, "Worker failed")
            if batch is not None:
                for line in (directory / worker_log).read_text(encoding="utf-8", errors="replace").splitlines():
                    report = log_event(line)
                    if report is not None and report["event"] == "worker_compute":
                        emit("job_timing", job_id=report["job_id"], compute_ms=report["compute_ms"])
                        break
            emit("case_timing", case=case, elapsed_seconds=round(time.monotonic() - case_started, 2))
        compare(root_client, replica)
        if shared is not None:
            archive_chain(shared, directory)
        metrics = {"duration_seconds": round(time.monotonic() - started, 2),
                   "peak_rss_sample_bytes": memory.peak, "rss_samples": memory.samples,
                   "platform": platform.platform(), "arch": platform.machine(),
                   "python": platform.python_version()}
        emit("local_complete", **metrics)
        (directory / "summary.json").write_text(
            json.dumps(metrics, indent=2) + "\n", encoding="utf-8")


def parser():
    root = argparse.ArgumentParser(prog="python -m vectra")
    commands = root.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init")
    initialize.add_argument("--dir", type=Path, required=True)
    initialize.add_argument("--network", required=True)

    connect = commands.add_parser("join")
    connect.add_argument("--dir", type=Path, required=True)
    connect.add_argument("--upstream", required=True)
    connect.add_argument("--chain-id", required=True)

    wallet = commands.add_parser("wallet")
    wallet.add_argument("action", choices=["new"])
    wallet.add_argument("--out", type=Path, required=True)

    serve = commands.add_parser("node")
    serve.add_argument("--role", choices=["producer", "replica"], required=True)
    serve.add_argument("--config", type=Path, required=True)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, required=True)

    run = commands.add_parser("worker")
    run.add_argument("--api", required=True)
    run.add_argument("--key", type=Path, required=True)
    run.add_argument("--once", action="store_true", required=True)
    run.add_argument("--demo-fault", choices=["wrong-sample"])
    run.add_argument("--job-id")

    show = commands.add_parser("demo")
    show.add_argument("scope", choices=["local"], nargs="?")
    show.add_argument("--dir", type=Path, required=True)
    show.add_argument("--api")
    show.add_argument("--mode", choices=["VP1", "VP2"])
    show.add_argument("--expect", choices=["passed", "rejected"])
    show.add_argument("--budget", help="VCT budget for a single local job (requires --mode)")
    show.add_argument("--network-dir", type=Path, help="Keep one chain for local manual jobs")
    show.add_argument("--image-batch", type=Path, help="Prepared JSON image batch for a single local job")
    show.add_argument("--producer-port", type=int, default=8100)
    show.add_argument("--replica-port", type=int, default=8101)
    show.add_argument("--cases", default="vp1,vp2,reject")

    check = commands.add_parser("compare")
    check.add_argument("--left", required=True)
    check.add_argument("--right", required=True)
    status = commands.add_parser("status")
    status.add_argument("--api", required=True)
    dashboard = commands.add_parser("dashboard")
    dashboard.add_argument("--dir", type=Path, default=Path("run/dashboard"))
    return root


def main():
    args = parser().parse_args()
    try:
        if args.command == "init":
            init(args.dir, args.network)
        elif args.command == "join":
            join(args.dir, args.upstream, args.chain_id)
        elif args.command == "wallet":
            key = new_key(args.out)
            emit("wallet", address=address(public_key(key)))
        elif args.command == "node":
            node(args)
        elif args.command == "worker":
            worker(Client(args.api), read_key(args.key), bool(args.demo_fault), args.job_id)
        elif args.command == "compare":
            compare(Client(args.left), Client(args.right))
        elif args.command == "status":
            emit("status", **Client(args.api).get("status"))
        elif args.command == "dashboard":
            from .dashboard import launch

            launch(args.dir)
        elif args.scope == "local":
            require(all(case in ("vp1", "vp2", "reject") for case in args.cases.split(",")),
                    "Invalid local cases")
            require(args.producer_port != args.replica_port, "Ports must differ")
            require((args.mode is None) == (args.budget is None),
                    "A single local job requires both --mode and --budget")
            budget = parse_test_budget(args.budget) if args.budget is not None else None
            batch = None
            if args.image_batch is not None:
                require(budget is not None, "--image-batch requires a single manual job")
                batch = read_batch(args.image_batch)
                checked_count(args.mode, len(batch["items"]))
            if args.network_dir is None:
                local(args, budget, batch=batch)
            else:
                shared = args.network_dir.resolve()
                archive = args.dir.resolve()
                require(budget is not None, "--network-dir requires a single manual job")
                require(not shared.is_relative_to(archive) and not archive.is_relative_to(shared),
                        "The archive and shared chain need separate directories")
                with writer_lease(shared.with_suffix(".lease.sqlite")):
                    local(args, budget, shared, batch)
        else:
            require(args.budget is None and args.network_dir is None and args.image_batch is None,
                    "Local options require demo local")
            require(args.api and args.mode and args.expect, "Expected --api, --mode and --expect")
            demo(Client(args.api), args.dir, args.mode, args.expect, read_key)
    except (RuleError, OSError, ValueError) as error:
        print(f"VECTRA: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
