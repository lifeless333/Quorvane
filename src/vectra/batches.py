"""Deterministic accounting for the parallel-pilot chain."""
from .codec import address, digest, fields, hex_value, require, uint, verify
from .proof import indices

PILOT_NETWORK = "vectra-parallel-pilot"
MODEL_HASH = "c0c3f76d93fa3fd6580652a45618618a220fced18babf65774ed169de0432ad5"
BLOCK_SUM_PROFILE = digest("VCT:BATCH:PROFILE:1", {
    "operation": "BLOCK_SUM_V1", "input": "CANONICAL_INT_ROW", "output": "SUM_AND_SUMSQ",
})
PROFILES = {"images": MODEL_HASH, "numeric": BLOCK_SUM_PROFILE}
BATCH_TYPES = {
    "OPEN_BATCH": "model inputs workers price",
    "OPEN_BATCH_V2": "model inputs workers price mode",
    "REASSIGN_SHARD": "batch_id slot worker",
    "COMMIT_BATCH": "batch_id outputs",
    "CHALLENGE_BATCH": "batch_id seed",
    "SETTLE_BATCH": "batch_id outputs",
    "SETTLE_BATCH_PROVEN": "batch_id evidence_hash",
    "CANCEL_BATCH": "batch_id",
}


def partition(count, workers):
    if not 2 <= workers <= 4 or not workers <= count <= 32:
        raise ValueError("Нужно от 2 до 32 элементов и от 2 до 4 исполнителей. Каждый получает хотя бы один элемент.")
    quotient, remainder = divmod(count, workers)
    bounds = [i * quotient + min(i, remainder) for i in range(workers + 1)]
    return list(zip(bounds[:-1], bounds[1:]))


def output_id(batch_id, slot, root):
    return digest("VCT:BATCH:OUTPUT:1", {"batch_id": batch_id, "slot": str(slot), "root": root})


def workload_id(profile, inputs):
    return digest("VCT:PILOT:BATCH:1", {"model": profile, "inputs": inputs})


def shard_id(job, first, stop):
    return digest("VCT:PILOT:SHARD:1", {"job": job, "start": str(first), "stop": str(stop)})


def check_count(mode, size):
    if mode == "VP1":
        return size
    require(mode == "VP2" and size >= 2, "Для выборочной проверки нужно минимум два элемента на блок.")
    return max(1, size // 4)


def challenge_checks(batch_id, batch, seed):
    params = batch["input"]
    job = workload_id(params["model"], params["inputs"])
    checks = []
    for shard in batch["shards"]:
        size = int(shard["stop"]) - int(shard["first"])
        selected = indices(batch_id, shard_id(job, shard["first"], shard["stop"]), batch["commit_tx"], {
            "root": shard["root"], "seed": seed,
            "spec": {"mode": params["mode"], "n": str(size), "k": str(check_count(params["mode"], size))},
        })
        checks.append(selected)
    return checks


def signed_roots(batch_id, shards, outputs):
    require(type(outputs) is list and len(outputs) == len(shards), "Incomplete batch outputs")
    for index, (shard, output) in enumerate(zip(shards, outputs, strict=True)):
        fields(output, "root sig")
        hex_value(output["root"])
        verify(shard["worker"], output_id(batch_id, index, output["root"]), output["sig"])
    return [output["root"] for output in outputs]


def apply_batch(state, height, kind, body, sender, authority, verifier, identity, *, move, settle):
    batches = state.setdefault("batches", {})
    if kind in ("OPEN_BATCH", "OPEN_BATCH_V2"):
        inputs, workers = body["inputs"], body["workers"]
        require(sender not in (verifier, authority) and body["model"] in PROFILES.values(),
                "Invalid owner or work profile")
        require(type(inputs) is list and type(workers) is list, "Invalid batch shape")
        try:
            ranges = partition(len(inputs), len(workers))
        except ValueError as error:
            require(False, str(error))
        if kind == "OPEN_BATCH_V2":
            for first, stop in ranges:
                check_count(body["mode"], stop - first)
        for value in (*inputs, *workers):
            hex_value(value)
        addresses = {address(key) for key in workers}
        require(len(addresses) == len(workers) and not addresses.intersection((sender, verifier, authority)),
                "Miners must have distinct keys and roles")
        require(sum("deadline" in batch for batch in batches.values()) < 64, "Too many open batches")
        amount = uint(body["price"], len(inputs))
        move(state, sender, -amount)
        batches[identity] = {"customer": sender, "status": "OPEN", "deadline": str(height + 120),
                             "input": body, "escrow": str(amount),
                             "shards": [{"worker": key, "retry": "0", "first": str(first), "stop": str(stop)}
                                        for key, (first, stop) in zip(workers, ranges, strict=True)]}
        return

    batch_id = body["batch_id"]
    hex_value(batch_id)
    batch = batches.get(batch_id)
    require(batch is not None and "deadline" in batch, "Batch missing or already closed", "STATUS", 409)
    shards = batch["shards"]
    if kind == "REASSIGN_SHARD":
        index = uint(body["slot"], 0, len(shards) - 1)
        worker = body["worker"]
        shard = shards[index]
        require(batch["status"] == "OPEN" and sender == batch["customer"] and shard["retry"] == "0"
                and worker in batch["input"]["workers"] and worker != shard["worker"],
                "Invalid shard reassignment")
        shard.update(worker=worker, retry="1")
        return
    if kind == "CANCEL_BATCH":
        require(sender == batch["customer"], "Only the customer can cancel")
        refund_batch(state, batch, "CANCELLED", move)
        return

    if kind == "COMMIT_BATCH":
        require("mode" in batch["input"] and batch["status"] == "OPEN" and sender == batch["customer"],
                "Commit requires an open proof-enabled batch and its customer")
        roots = signed_roots(batch_id, shards, body["outputs"])
        for shard, root in zip(shards, roots, strict=True):
            shard["root"] = root
        batch.update(status="COMMITTED", commit_tx=identity, commit_height=str(height))
        return

    if kind == "CHALLENGE_BATCH":
        require(sender == verifier and batch["status"] == "COMMITTED"
                and height > int(batch["commit_height"]), "Challenge requires an earlier commitment")
        hex_value(body["seed"])
        for shard, checked in zip(shards, challenge_checks(batch_id, batch, body["seed"]), strict=True):
            shard["checked"] = [str(index) for index in checked]
        batch.update(status="CHALLENGED", challenge_seed=body["seed"], challenge_height=str(height))
        return

    require(sender == verifier, "Only the verifier can accept a batch")
    if kind == "SETTLE_BATCH":
        require(batch["status"] == "OPEN" and "mode" not in batch["input"],
                "This batch requires a commitment and challenge")
        roots = signed_roots(batch_id, shards, body["outputs"])
    else:
        require(batch["status"] == "CHALLENGED", "Proof settlement requires a challenge")
        hex_value(body["evidence_hash"])
        batch["evidence_hash"] = body["evidence_hash"]
        roots = [shard["root"] for shard in shards]

    count = len(batch["input"]["inputs"])
    budget = int(batch["escrow"])
    for shard, root in zip(shards, roots, strict=True):
        first, stop = int(shard["first"]), int(shard["stop"])
        amount = budget * stop // count - budget * first // count
        payout = {"escrow": str(amount), "worker": address(shard["worker"])}
        settle(state, payout, authority, verifier)
        shard.update(budget=str(amount), root=root, receipt=payout["receipt"])
    batch.update(status="SETTLED", escrow="0")
    del batch["deadline"]


def refund_batch(state, batch, status, move):
    move(state, batch["customer"], int(batch["escrow"]))
    batch.update(status=status, escrow="0")
    del batch["deadline"]
