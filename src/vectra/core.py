"""Pure protocol validation and state transitions."""
import copy
import re

from .batches import BATCH_TYPES, PILOT_NETWORK, apply_batch, refund_batch

from .codec import (
    CAP, INITIAL, MAX_UINT, RESERVE, address, canon, digest, fields,
    hex_value, public_key, require, uint, verify,
)

KINDS = {"AI_INFER_INT8_V1", "MATMUL_INT_V1", "BLOCK_SUM_V1"}
SCHEMAS = {
    "TRANSFER": "to amount",
    "REGISTER_NODE": "kinds ram_mib arch rate price",
    "CREATE_JOB": "kind mode n k input_hash price",
    "ACCEPT_JOB": "job_id",
    "SUBMIT_RESULT": "job_id result_hash root",
    "ISSUE_CHALLENGE": "job_id seed",
    "RESPOND_CHALLENGE": "job_id response_hash",
    "VERIFY_RESULT": "job_id verdict evidence_hash",
    "SETTLE_JOB": "job_id",
    "CANCEL_JOB": "job_id",
    **BATCH_TYPES,
}
TRANSITIONS = {
    "ACCEPT_JOB": "OPEN",
    "SUBMIT_RESULT": "ASSIGNED",
    "ISSUE_CHALLENGE": "COMMITTED",
    "RESPOND_CHALLENGE": "CHALLENGED",
    "VERIFY_RESULT": "RESPONDED",
    "SETTLE_JOB": "VERIFIED",
    "CANCEL_JOB": "OPEN",
}


def valid_network(network):
    require(isinstance(network, str) and re.fullmatch("[a-z0-9-]{1,48}", network),
            "Invalid network name")


def genesis_id(genesis):
    fields(genesis, "v network producer_key verifier_key alloc model_hash")
    require(genesis["v"] == "1", "Unsupported genesis version", "FORMAT", 400)
    valid_network(genesis["network"])
    for key in ("producer_key", "verifier_key", "model_hash"):
        hex_value(genesis[key])
    require(genesis["producer_key"] != genesis["verifier_key"], "Duplicate role keys")
    alloc = genesis["alloc"]
    require(type(alloc) is dict, "Invalid genesis allocations")
    for account_id in alloc:
        hex_value(account_id)
    require(sum(uint(amount, 1) for amount in alloc.values()) == INITIAL,
            "Invalid genesis supply")
    return digest("VCT:GENESIS:1", genesis)


def initial_state(genesis):
    return {
        "accounts": {a: {"balance": b, "nonce": "0"} for a, b in genesis["alloc"].items()},
        "jobs": {}, "profiles": {}, "issued": str(INITIAL), "burned": "0", "bonus_used": "0",
    }


def account(state, account_id):
    return state["accounts"].get(account_id, {"balance": "0", "nonce": "0"})


def move(state, account_id, delta):
    if delta:
        current = account(state, account_id)
        balance = int(current["balance"]) + delta
        require(0 <= balance <= MAX_UINT, "Insufficient balance or overflow")
        state["accounts"][account_id] = {**current, "balance": str(balance)}


def sign_tx(key, chain, kind, nonce, payload):
    body = {"v": "1", "chain_id": chain, "type": kind, "pub": public_key(key),
            "nonce": str(nonce), "payload": payload}
    identity = digest("VCT:TX:1", body)
    return {"body": body, "sig": key.sign(bytes.fromhex(identity)).hex()}


def validate_tx(tx, chain):
    fields(tx, "body sig")
    require(len(canon(tx)) <= 4096, "Transaction too large", "TOO_LARGE", 413)
    body = tx["body"]
    fields(body, "v chain_id type pub nonce payload")
    require(body["v"] == "1", "Unsupported transaction version", "FORMAT", 400)
    require(body["chain_id"] == chain, "Wrong chain", "CHAIN", 409)
    kind = body["type"]
    require(type(kind) is str and kind in SCHEMAS, "Unknown transaction type", "UNKNOWN_TYPE")
    fields(body["payload"], SCHEMAS[kind])
    identity = digest("VCT:TX:1", body)
    verify(body["pub"], identity, tx["sig"])
    return identity


def refund(state, job, status):
    move(state, job["customer"], int(job["escrow"]))
    job.update(status=status, escrow="0")
    job.pop("deadline", None)


def expire(state, height):
    for _, job in sorted(state["jobs"].items()):
        if "deadline" in job and height > int(job["deadline"]):
            refund(state, job, "EXPIRED")
    for batch in state.get("batches", {}).values():
        if "deadline" in batch and height > int(batch["deadline"]):
            refund_batch(state, batch, "EXPIRED", move)


def split_budget(price):
    check = price * 5 // 100
    producer = price * 3 // 100
    burn = price * 2 // 100
    worker = price - check - producer - burn
    return worker, check, producer, burn


def settle(state, job, authority, verifier):
    price = int(job["escrow"])
    worker, check, producer, burn = split_budget(price)
    reward = min(burn, RESERVE - int(state["bonus_used"]), CAP - int(state["issued"]))
    for payee, amount in ((job["worker"], worker + reward), (verifier, check), (authority, producer)):
        move(state, payee, amount)
    for key, amount in (("issued", reward), ("burned", burn), ("bonus_used", reward)):
        state[key] = str(int(state[key]) + amount)
    job.update(status="SETTLED", escrow="0", receipt={
        "worker_pay": str(worker), "verifier_pay": str(check), "producer_pay": str(producer),
        "burn": str(burn), "reward": str(reward),
    })


def advance_job(state, height, kind, payload, sender, authority, verifier):
    hex_value(payload["job_id"])
    job = state["jobs"].get(payload["job_id"])
    require(job is not None and job["status"] == TRANSITIONS[kind],
            "Job missing or wrong status", "STATUS", 409)

    if kind == "ACCEPT_JOB":
        profile = state["profiles"].get(sender)
        require(sender not in (job["customer"], verifier) and profile is not None
                and job["spec"]["kind"] in profile["kinds"], "Ineligible worker")
        job.update(status="ASSIGNED", worker=sender, deadline=str(height + 24))
    elif kind == "CANCEL_JOB":
        require(sender == job["customer"], "Only customer may cancel")
        refund(state, job, "CANCELLED")
    elif kind == "SUBMIT_RESULT":
        require(sender == job["worker"], "Only assigned worker may commit")
        for field in ("result_hash", "root"):
            hex_value(payload[field])
        job.update(status="COMMITTED", result_hash=payload["result_hash"],
                   root=payload["root"], commit_height=str(height), deadline=str(height + 12))
    elif kind == "ISSUE_CHALLENGE":
        require(sender == verifier and height > int(job["commit_height"]),
                "Challenge requires the verifier and a later block", "STATUS", 409)
        hex_value(payload["seed"])
        job.update(status="CHALLENGED", seed=payload["seed"], deadline=str(height + 12))
    elif kind == "RESPOND_CHALLENGE":
        require(sender == job["worker"], "Only assigned worker may respond")
        hex_value(payload["response_hash"])
        job.update(status="RESPONDED", response_hash=payload["response_hash"], deadline=str(height + 12))
    elif kind == "VERIFY_RESULT":
        require(sender == verifier and payload["verdict"] in ("PASS", "FAIL"), "Invalid verdict")
        hex_value(payload["evidence_hash"])
        job.update(verdict=payload["verdict"], evidence_hash=payload["evidence_hash"])
        if job["verdict"] == "PASS":
            job.update(status="VERIFIED")
            del job["deadline"]
        else:
            refund(state, job, "REJECTED")
    elif kind == "SETTLE_JOB":
        settle(state, job, authority, verifier)


def apply_tx(state, height, tx, genesis, chain):
    identity = validate_tx(tx, chain)
    body = tx["body"]
    sender = address(body["pub"])
    nonce = uint(body["nonce"], upper=MAX_UINT - 1)
    require(str(nonce) == account(state, sender)["nonce"], "Unexpected nonce", "NONCE", 409)
    authority = address(genesis["producer_key"])
    verifier = address(genesis["verifier_key"])
    kind, payload = body["type"], body["payload"]

    if kind in BATCH_TYPES:
        require(genesis["network"] == PILOT_NETWORK, "Batch settlement is only enabled on the pilot network")
        apply_batch(state, height, kind, payload, sender, authority, verifier, identity,
                    move=move, settle=settle)
    elif kind == "TRANSFER":
        to = payload["to"]
        hex_value(to)
        require(to != sender, "Self-transfer disallowed")
        amount = uint(payload["amount"], 1)
        move(state, sender, -amount)
        move(state, to, amount)
    elif kind == "REGISTER_NODE":
        kinds = payload["kinds"]
        require(type(kinds) is list and kinds and all(type(k) is str and k in KINDS for k in kinds)
                and kinds == sorted(set(kinds)), "Invalid kinds")
        require(payload["arch"] in ("arm64", "x86_64"), "Invalid architecture")
        for field in ("ram_mib", "rate", "price"):
            uint(payload[field], 1)
        state["profiles"][sender] = payload
    elif kind == "CREATE_JOB":
        require(sender != verifier and isinstance(payload["kind"], str) and payload["kind"] in KINDS,
                "Invalid job creator or kind")
        n = uint(payload["n"], 1, 64)
        k = uint(payload["k"], 1, n)
        require((payload["mode"] == "VP1" and k == n) or (payload["mode"] == "VP2" and k < n),
                "Invalid verification mode")
        hex_value(payload["input_hash"])
        price = uint(payload["price"], 1)
        require(sum(job["escrow"] != "0" for job in state["jobs"].values()) < 64,
                "Too many active jobs")
        move(state, sender, -price)
        state["jobs"][identity] = {"customer": sender, "spec": payload, "status": "OPEN",
                                   "deadline": str(height + 12), "escrow": str(price)}
    else:
        advance_job(state, height, kind, payload, sender, authority, verifier)

    state["accounts"][sender] = {**account(state, sender), "nonce": str(nonce + 1)}
    return identity


def invariant(state):
    held = sum(int(a["balance"]) for a in state["accounts"].values())
    held += sum(int(j["escrow"]) for j in state["jobs"].values())
    held += sum(int(b["escrow"]) for b in state.get("batches", {}).values())
    issued, burned, bonus = (int(state[k]) for k in ("issued", "burned", "bonus_used"))
    require(held == issued - burned and 0 <= bonus <= RESERVE and 0 <= burned <= issued <= CAP
            and issued == INITIAL + bonus, "Supply invariant")


def transition(state, height, txs, genesis, chain):
    updated = copy.deepcopy(state)
    expire(updated, height)
    ids = [apply_tx(updated, height, tx, genesis, chain) for tx in txs]
    invariant(updated)
    return updated, ids


def block_id(block):
    return digest("VCT:BLOCK:1", block["header"])


def authenticate_block(block, genesis, chain):
    fields(block, "header txs sig")
    header = block["header"]
    fields(header, "v chain_id height prev tx_root state_root producer")
    require(header["v"] == "1" and header["chain_id"] == chain, "Wrong block version or chain")
    require(header["producer"] == address(genesis["producer_key"]), "Wrong producer")
    for name in ("prev", "tx_root", "state_root"):
        hex_value(header[name])
    verify(genesis["producer_key"], block_id(block), block["sig"])
    return uint(header["height"], 1)


def validate_block(block, genesis, chain, state, height, prev):
    incoming = authenticate_block(block, genesis, chain)
    require(incoming == height and block["header"]["prev"] == prev, "Block does not extend tip")
    txs = block["txs"]
    require(type(txs) is list and len(txs) <= 32 and len(canon(block)) <= 65536, "Block exceeds limits")
    updated, ids = transition(state, height, txs, genesis, chain)
    require(block["header"]["state_root"] == digest("VCT:STATE:1", updated), "Invalid state root")
    require(block["header"]["tx_root"] == digest("VCT:TXS:1", ids), "Invalid transaction root")
    return updated, ids


def create_block(key, state, genesis, chain, height, prev, txs):
    updated, ids = transition(state, height, txs, genesis, chain)
    header = {"v": "1", "chain_id": chain, "height": str(height), "prev": prev,
              "producer": address(genesis["producer_key"]),
              "state_root": digest("VCT:STATE:1", updated), "tx_root": digest("VCT:TXS:1", ids)}
    block = {"header": header, "txs": txs}
    block["sig"] = key.sign(bytes.fromhex(block_id(block))).hex()
    return block
