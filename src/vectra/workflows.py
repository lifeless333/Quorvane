"""Worker and verifier workflows for the Genesis demonstration."""
import json
import os
import platform
import urllib.error
from time import perf_counter_ns

from .client import wait_for
from .codec import ATOM, RuleError, address, fields, public_key, require
from .compute import OPERATIONS, check_output, demo_images, input_items, model_arrays
from .core import KINDS, block_id, split_budget
from .image_batch import checked_count
from .proof import check_openings, indices, path, tree

TERMINAL = {"SETTLED", "REJECTED", "CANCELLED", "EXPIRED"}


def emit(event, **values):
    print(json.dumps({"event": event, **values}, ensure_ascii=True), flush=True)


def note(job, status):
    if job["status"] in TERMINAL:
        raise RuleError("TERMINAL", "Job ended: " + job["status"])
    return job if job["status"] == status else None


def published(client, job_id, status):
    return wait_for(lambda: note(client.get("jobs/" + job_id), status))


def value_for(client, job):
    kind = job["spec"]["kind"]
    items = input_items(client.download(job["spec"]["input_hash"]), int(job["spec"]["n"]))
    model = None
    if kind == "AI_INFER_INT8_V1":
        model = model_arrays(client.download(client.get("genesis")["model_hash"]))
    return OPERATIONS[kind], items, model


def selection(client, job):
    chain = client.get("status")["chain_id"]
    commit = block_id(client.get("blocks/" + job["commit_height"]))
    return indices(chain, job["job_id"], commit, job)


def worker(client, key, fault=False, job_id=None):
    who = address(public_key(key))
    arch = platform.machine().lower()
    arch = {"amd64": "x86_64", "aarch64": "arm64"}.get(arch, arch)
    client.send(key, "REGISTER_NODE", {
        "kinds": sorted(KINDS), "ram_mib": os.environ.get("VECTRA_RAM_MIB", "4096"),
        "arch": arch, "rate": "1", "price": "1",
    })
    emit("worker_ready", address=who, arch=arch)

    def find_job():
        if job_id is not None:
            candidate = client.get("jobs/" + job_id)
            return note(candidate, "OPEN") if candidate["customer"] != who else None
        return next((job for job in client.get("jobs")["jobs"]
                     if job["status"] == "OPEN" and job["customer"] != who), None)

    job = wait_for(find_job, timeout=120)
    job_id = job["job_id"]
    body = {"job_id": job_id}
    client.send(key, "ACCEPT_JOB", body)
    operation, items, model = value_for(client, job)
    started = perf_counter_ns()
    values = [operation(item, model) for item in items]
    emit("worker_compute", job_id=job_id, compute_ms=round((perf_counter_ns() - started) / 1e6, 3))
    result = client.upload({"values": values})
    levels = tree(job_id, values)
    root = levels[-1][0].hex()
    commit = client.send(key, "SUBMIT_RESULT", {**body, "result_hash": result, "root": root})
    challenge = published(client, job_id, "CHALLENGED")
    selected = selection(client, challenge)
    openings = [{"i": str(i), "value": values[i], "siblings": path(levels, i)} for i in selected]
    if fault:
        require(job["spec"]["kind"] == "AI_INFER_INT8_V1", "Demo fault requires AI task")
        openings[0]["value"] = str((int(openings[0]["value"]) + 1) % 3)
    response = client.upload({"openings": openings})
    client.send(key, "RESPOND_CHALLENGE", {**body, "response_hash": response})
    emit("worker_response", job_id=job_id, commit_height=commit["height"], indices=selected)
    return wait_for(lambda: terminal_job(client, job_id))


def terminal_job(client, job_id):
    job = client.get("jobs/" + job_id)
    return job if job["status"] in TERMINAL else None


def verify_result(client, job, selected):
    from time import sleep

    for attempt in range(2):
        try:
            operation, items, model = value_for(client, job)
            result = client.download(job["result_hash"])
            response = client.download(job["response_hash"])
            break
        except (RuleError, urllib.error.URLError, TimeoutError) as error:
            missing = not isinstance(error, RuleError) or error.status in (404, 503)
            if not missing:
                return "BAD_BLOB", None
            if attempt == 1:
                return "UNAVAILABLE", None
            sleep(0.25)

    try:
        fields(result, "values")
        values = result["values"]
        require(type(values) is list and len(values) == len(items), "Invalid result count")
        for value in values:
            check_output(job["spec"]["kind"], value)
        if tree(job["job_id"], values)[-1][0].hex() != job["root"]:
            return "BAD_BLOB", None
    except RuleError:
        return "BAD_BLOB", None
    try:
        if not check_openings(response, job, values, selected):
            return "BAD_PATH", None
    except RuleError:
        return "BAD_PATH", None
    try:
        for i in selected:
            expected = operation(items[i], model)
            if expected != values[i]:
                return "WRONG_VALUE", None
    except RuleError:
        return "BAD_BLOB", None
    sample = selected[0]
    return "OK", {"index": sample, "expected": operation(items[sample], model), "actual": values[sample]}


def demo(client, directory, mode, expected, own_keys, *, price=100 * ATOM, include_transfer=True,
         on_created=None, batch=None):
    customer = own_keys(directory / "customer.key")
    verifier = own_keys(directory / "verifier.key")
    customer_id = address(public_key(customer))
    if include_transfer:
        recipient_id = address(public_key(own_keys(directory / "demo-recipient.key")))
        if client.get("accounts/" + recipient_id)["balance"] == "0":
            transfer = client.send(customer, "TRANSFER", {"to": recipient_id, "amount": str(10 * ATOM)})
            emit("transfer", **transfer)
    genesis = client.get("genesis")
    roles = {"customer": customer_id, "verifier": address(genesis["verifier_key"]),
             "producer": address(genesis["producer_key"])}
    before = {name: int(client.get("accounts/" + who)["balance"])
              for name, who in roles.items()}
    require(before["customer"] >= price, "Insufficient balance for this job budget", "INSUFFICIENT_BALANCE")
    inputs = demo_images() if batch is None else {"items": batch["items"]}
    count = len(inputs["items"])
    check_count = checked_count(mode, count)
    image_hash = client.upload(inputs)
    spec = {"kind": "AI_INFER_INT8_V1", "mode": mode, "n": str(count),
            "k": str(check_count), "input_hash": image_hash, "price": str(price)}
    created = client.send(customer, "CREATE_JOB", spec)
    job_id = created["tx_id"]
    body = {"job_id": job_id}
    emit("job_created", mode=mode, job_id=job_id, height=created["height"], price_atoms=price)
    if on_created is not None:
        on_created(job_id)
    committed = published(client, job_id, "COMMITTED")
    emit("job_stage", job_id=job_id, stage="COMMITTED", height=committed["commit_height"])
    roles["worker"] = committed["worker"]
    before["worker"] = int(client.get("accounts/" + committed["worker"])["balance"])
    challenge = client.send(verifier, "ISSUE_CHALLENGE", {**body, "seed": os.urandom(32).hex()})
    emit("job_stage", job_id=job_id, stage="CHALLENGED", height=challenge["height"])
    response_job = published(client, job_id, "RESPONDED")
    selected = selection(client, response_job)
    started = perf_counter_ns()
    reason, sample = verify_result(client, response_job, selected)
    verification_ms = round((perf_counter_ns() - started) / 1e6, 3)
    verdict = "PASS" if reason == "OK" else "FAIL"
    evidence = {"job_id": job_id, "indices": [str(i) for i in selected],
                "response_hash": response_job["response_hash"], "result_hash": response_job["result_hash"],
                "verdict": verdict, "reason": reason}
    evidence_hash = client.upload(evidence)
    client.send(verifier, "VERIFY_RESULT", {**body, "verdict": verdict, "evidence_hash": evidence_hash})
    if verdict == "PASS":
        client.send(customer, "SETTLE_JOB", body)
    final = wait_for(lambda: terminal_job(client, job_id))
    deltas = {name: int(client.get("accounts/" + who)["balance"]) - before[name]
              for name, who in roles.items()}
    image_fields = {}
    if batch is not None and final["status"] == "SETTLED":
        image_fields = {"image_names": batch["names"],
                        "image_values": client.download(committed["result_hash"])["values"]}
    emit("job_final", job_id=job_id, status=final["status"], commit_height=committed["commit_height"],
         challenge_height=challenge["height"], merkle_root=committed["root"], mode=mode,
         result_hash=committed["result_hash"], indices=selected, reason=reason, sample=sample,
         price_atoms=price, item_count=int(spec["n"]),
         roles=roles, delta_atoms=deltas, receipt=final.get("receipt"),
         verification_ms=verification_ms, **image_fields)
    require(final["status"] == ("SETTLED" if expected == "passed" else "REJECTED"),
            "Unexpected demo outcome")
    if expected == "passed":
        worker_pay, verifier_pay, producer_pay, burn = split_budget(price)
        typical = {"customer": -price, "verifier": verifier_pay, "producer": producer_pay}
        require(all(deltas[name] == amount for name, amount in typical.items()),
                "Unexpected demo fee payout")
        receipt = final["receipt"]
        require(int(receipt["burn"]) == burn and int(receipt["worker_pay"]) == worker_pay
                and deltas["worker"] == worker_pay + int(receipt["reward"]),
                "Unexpected demo worker payout")
    else:
        require(all(amount == 0 for amount in deltas.values()), "Unexpected demo rejection payout")
    return final
