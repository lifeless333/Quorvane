from copy import deepcopy
import multiprocessing as mp

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vectra.batches import BLOCK_SUM_PROFILE, PILOT_NETWORK, challenge_checks, output_id, shard_id, workload_id
from vectra.codec import ATOM, INITIAL, RuleError, address, public_key
from vectra.core import genesis_id, initial_state, sign_tx, transition
from vectra.numeric_batch import row_hash
from vectra.parallel_pilot import reveal_shard, run_worker, verify_selected
from vectra.proof import tree


def test_proof_batch_must_commit_then_challenge_before_payment():
    owner, verifier, producer, first, second = [Ed25519PrivateKey.generate() for _ in range(5)]
    g = {"v": "1", "network": PILOT_NETWORK, "producer_key": public_key(producer),
         "verifier_key": public_key(verifier), "model_hash": "00" * 32,
         "alloc": {address(public_key(owner)): str(INITIAL)}}
    chain = genesis_id(g)
    budget = 100 * ATOM
    opened = sign_tx(owner, chain, "OPEN_BATCH_V2", 0, {
        "model": BLOCK_SUM_PROFILE, "price": str(budget), "inputs": ["aa" * 32] * 6,
        "workers": [public_key(first), public_key(second)], "mode": "VP2",
    })
    state, (identity,) = transition(initial_state(g), 1, [opened], g, chain)
    roots = ["ab" * 32, "cd" * 32]
    outputs = [{"root": root, "sig": signer.sign(bytes.fromhex(output_id(identity, slot, root))).hex()}
               for slot, (signer, root) in enumerate(zip((first, second), roots, strict=True))]
    premature = sign_tx(verifier, chain, "SETTLE_BATCH", 0, {"batch_id": identity, "outputs": outputs})
    with pytest.raises(RuleError, match="commitment and challenge"):
        transition(state, 2, [premature], g, chain)
    commit = sign_tx(owner, chain, "COMMIT_BATCH", 1, {"batch_id": identity, "outputs": outputs})
    challenge = sign_tx(verifier, chain, "CHALLENGE_BATCH", 0, {"batch_id": identity, "seed": "ff" * 32})
    with pytest.raises(RuleError, match="earlier commitment"):
        transition(state, 2, [commit, challenge], g, chain)
    state, _ = transition(state, 2, [commit], g, chain)
    with pytest.raises(RuleError, match="Invalid shard reassignment"):
        entry = sign_tx(owner, chain, "REASSIGN_SHARD", 2,
                        {"batch_id": identity, "slot": "0", "worker": public_key(second)})
        transition(state, 3, [entry], g, chain)
    settle = sign_tx(verifier, chain, "SETTLE_BATCH_PROVEN", 1,
                     {"batch_id": identity, "evidence_hash": "cc" * 32})
    state, _ = transition(state, 3, [challenge], g, chain)
    batch = state["batches"][identity]
    assert challenge_checks(identity, batch, "ff" * 32) == [
        list(map(int, shard["checked"])) for shard in batch["shards"]
    ]
    assert all(len(shard["checked"]) == 1 and int(shard["checked"][0]) < 3 for shard in batch["shards"])
    paid, _ = transition(state, 4, [settle], g, chain)
    assert paid["batches"][identity]["evidence_hash"] == "cc" * 32
    assert paid["batches"][identity]["status"] == "SETTLED"
    cancelled, _ = transition(state, 4, [sign_tx(owner, chain, "CANCEL_BATCH", 2, {"batch_id": identity})], g, chain)
    assert cancelled["accounts"][address(public_key(owner))]["balance"] == str(INITIAL)


def test_only_selected_positions_are_recomputed_and_wrong_samples_are_rejected():
    inputs = ["0", "1", "2", "3", "4", "5"]
    hashes = ["aa" * 32] * len(inputs)
    job = workload_id(BLOCK_SUM_PROFILE, hashes)
    # The signed roots commit to the wrong prediction at position 2.
    values = ["0", "1", "999", "3", "4", "5"]
    shards = [
        {"first": 1, "last": 3, "slot": 1, "root": tree(shard_id(job, 0, 3), values[:3])[-1][0].hex()},
        {"first": 4, "last": 6, "slot": 2, "root": tree(shard_id(job, 3, 6), values[3:])[-1][0].hex()},
    ]
    calls = []

    def predict(value, checksum):
        calls.append(value)
        return value

    def reveals(selected):
        parts = [values[:3], values[3:]]
        return [reveal_shard(part, tree(shard_id(job, i * 3, i * 3 + 3), part), indices)
                for i, (part, indices) in enumerate(zip(parts, selected, strict=True))]

    selection = [[1], [0]]
    valid = reveals(selection)
    assert verify_selected(job, inputs, hashes, shards, valid, selection, predict, "VP2")[0] == values
    assert calls == ["1", "3"]
    tampered = deepcopy(valid)
    tampered[0]["openings"][0]["siblings"][0] = "ff" * 32
    with pytest.raises(ValueError, match="Блок 1, элемент 2"):
        verify_selected(job, inputs, hashes, shards, tampered, selection, predict, "VP2")
    missing = deepcopy(valid)
    missing[0]["openings"].clear()
    with pytest.raises(ValueError, match="Неполное раскрытие"):
        verify_selected(job, inputs, hashes, shards, missing, selection, predict, "VP2")
    selection = [[2], [0]]
    with pytest.raises(ValueError, match="Блок 1, элемент 3"):
        verify_selected(job, inputs, hashes, shards, reveals(selection), selection, predict, "VP2")


def test_worker_only_sends_its_results_on_reveal_request():
    context = mp.get_context("spawn")
    start = context.Event()
    caller, child = context.Pipe()
    worker = context.Process(target=run_worker, args=("numeric", None, child, start, None, None))
    worker.start()
    child.close()
    rows = [("2", "3"), ("-1", "8")]
    hashes = [row_hash(row) for row in rows]
    try:
        assert caller.poll(15)
        assert caller.recv()[0] == "ready"
        caller.send(("compute", 0, "aa" * 32, rows, hashes, False))
        start.set()
        assert caller.poll(15)
        committed = caller.recv()
        assert committed[0] == "done" and len(committed) == 6 and len(committed[4]) == 64
        assert not caller.poll(0.1)
        caller.send(("reveal", 0, [1]))
        assert caller.poll(15)
        kind, slot, payload = caller.recv()
        assert (kind, slot) == ("revealed", 0)
        assert payload["values"] == [{"sum": "5", "sumsq": "13"}, {"sum": "7", "sumsq": "65"}]
        assert [opening["i"] for opening in payload["openings"]] == ["1"]
        caller.send(None)
    finally:
        caller.close()
        worker.join(3)
        if worker.is_alive():
            worker.terminate()
            worker.join()
