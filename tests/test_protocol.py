"""Conformance and economic regression coverage."""
import copy
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vectra.codec import (
    ATOM, INITIAL, RESERVE, RuleError, address, canon, parse, public_key, verify,
)
from vectra.compute import OPERATIONS, demo_images, demo_model, model_arrays
from vectra.core import (
    apply_tx, block_id, create_block, genesis_id, initial_state, invariant, sign_tx,
)
from vectra.proof import check_openings, indices, matches, path, tree
from vectra.store import Store

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def network():
    customer, producer, verifier, worker = (
        Ed25519PrivateKey.from_private_bytes(bytes([i]) * 32) for i in range(1, 5)
    )
    who = lambda key: address(public_key(key))
    genesis = {"v": "1", "network": "test", "producer_key": public_key(producer),
               "verifier_key": public_key(verifier), "alloc": {who(customer): str(INITIAL)},
               "model_hash": "0" * 64}
    return genesis, customer, producer, verifier, worker


def add(state, genesis, key, tx_type, height, **payload):
    who = address(public_key(key))
    nonce = state["accounts"].get(who, {}).get("nonce", "0")
    chain = genesis_id(genesis)
    return apply_tx(state, height, sign_tx(key, chain, tx_type, nonce, payload), genesis, chain)


def prepare(network, price=100 * ATOM):
    genesis, customer, producer, verifier, worker = network
    state = initial_state(genesis)
    add(state, genesis, worker, "REGISTER_NODE", 1, kinds=["BLOCK_SUM_V1"],
        ram_mib="4096", arch="arm64", rate="1", price="1")
    job = add(state, genesis, customer, "CREATE_JOB", 1, kind="BLOCK_SUM_V1",
              mode="VP2", n="3", k="2", input_hash="01" * 32, price=str(price))
    return state, job


def verified(network, state, job):
    genesis, customer, producer, verifier, worker = network
    add(state, genesis, worker, "ACCEPT_JOB", 2, job_id=job)
    add(state, genesis, worker, "SUBMIT_RESULT", 2, job_id=job, result_hash="02" * 32, root="03" * 32)
    with pytest.raises(RuleError, match="later block"):
        add(state, genesis, verifier, "ISSUE_CHALLENGE", 2, job_id=job, seed="04" * 32)
    add(state, genesis, verifier, "ISSUE_CHALLENGE", 3, job_id=job, seed="04" * 32)
    add(state, genesis, worker, "RESPOND_CHALLENGE", 3, job_id=job, response_hash="05" * 32)
    return lambda verdict: add(state, genesis, verifier, "VERIFY_RESULT", 3, job_id=job,
                               verdict=verdict, evidence_hash="06" * 32)


def test_rfc8032_and_canonical():
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    key = Ed25519PrivateKey.from_private_bytes(seed)
    assert public_key(key) == "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    assert key.sign(b"").hex() == ("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                                 "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
    assert canon({"z": "4", "a": "2"}) == b'{"a":"2","z":"4"}'
    assert canon({"ascii": "\x7f"}) == b'{"ascii":"\x7f"}'
    for raw in (b'{"a":"1","a":"2"}', b'{"x":2}', b'{"x":null}', b'{"x":"\xff"}'):
        with pytest.raises(RuleError):
            parse(raw)


def test_three_compute_operations():
    ai = OPERATIONS["AI_INFER_INT8_V1"]
    assert canon(demo_model()) == (FIXTURES / "demo-model.json").read_bytes()
    assert canon(demo_images()) == (FIXTURES / "demo-input.json").read_bytes()
    model = model_arrays(demo_model())
    output = {"values": [ai(image, model) for image in demo_images()["items"]]}
    assert canon(output) == (FIXTURES / "demo-output.json").read_bytes()
    assert ai(["0"] * 64, model) == "0"
    with pytest.raises(RuleError):
        ai(["256"] * 64, model)
    ident = [[str(int(i == j)) for j in range(4)] for i in range(4)]
    other = [[str(i * j - 4) for j in range(4)] for i in range(4)]
    assert OPERATIONS["MATMUL_INT_V1"]({"a": ident, "b": other}, None) == other
    assert canon(OPERATIONS["BLOCK_SUM_V1"](["-2", "1", "10"], None)) == b'{"sum":"9","sumsq":"105"}'


@pytest.mark.parametrize("n", [1, 3, 32, 64])
def test_merkle(n):
    job = "2a" * 32
    values = list(map(str, range(n)))
    levels = tree(job, values)
    root = levels[-1][0].hex()
    for i in range(n):
        siblings = path(levels, i)
        assert matches(job, i, values[i], siblings, n, root)
        assert not matches(job, i, "fake", siblings, n, root)
        assert not matches(job, i, values[i], siblings + ["00" * 32], n, root)


def test_challenge_and_wrong_value():
    job_id = "22" * 32
    values = ["1", "0", "2"]
    levels = tree(job_id, values)
    job = {"spec": {"mode": "VP2", "n": "3", "k": "2"}, "job_id": job_id,
           "root": levels[-1][0].hex(), "seed": "44" * 32}
    selection = indices("11" * 32, job_id, "33" * 32, job)
    assert selection == indices("11" * 32, job_id, "33" * 32, job)
    assert len(set(selection)) == 2
    openings = [{"i": str(i), "value": values[i], "siblings": path(levels, i)} for i in selection]
    assert check_openings({"openings": openings}, job, values, selection)
    openings[0]["value"] = "fake"
    assert not check_openings({"openings": openings}, job, values, selection)


def test_verifier_recomputes_committed_wrong_value():
    from vectra.workflows import verify_result

    job_id = "2b" * 32
    values = [{"sum": "8", "sumsq": "5"}, {"sum": "7", "sumsq": "25"}]
    levels = tree(job_id, values)
    openings = [{"i": str(i), "value": value, "siblings": path(levels, i)}
                for i, value in enumerate(values)]
    blobs = {
        "input": {"items": [["1", "2"], ["3", "4"]]},
        "result": {"values": values},
        "response": {"openings": openings[:1]},
    }

    class Blobs:
        def download(self, identity):
            return blobs[identity]

    job = {"job_id": job_id, "spec": {"kind": "BLOCK_SUM_V1", "n": "2", "k": "1", "mode": "VP2",
                                     "input_hash": "input"}, "result_hash": "result",
           "response_hash": "response", "root": levels[-1][0].hex()}
    assert verify_result(Blobs(), job, [0])[0] == "WRONG_VALUE"
    blobs["response"] = {"openings": openings[1:]}
    assert verify_result(Blobs(), job, [1])[0] == "OK"


@pytest.mark.parametrize("price,used,expected", [
    (100 * ATOM, 0, [90 * ATOM, 5 * ATOM, 3 * ATOM, 2 * ATOM, 2 * ATOM]),
    (100 * ATOM, RESERVE, [90 * ATOM, 5 * ATOM, 3 * ATOM, 2 * ATOM, 0]),
    (100 * ATOM, RESERVE - 1, [90 * ATOM, 5 * ATOM, 3 * ATOM, 2 * ATOM, 1]),
    (21, 0, [20, 1, 0, 0, 0]),
])
def test_settlement(network, price, used, expected):
    genesis, customer, producer, _, _ = network
    state, job = prepare(network, price)
    verified(network, state, job)("PASS")
    state.update(bonus_used=str(used), issued=str(INITIAL + used))
    state["accounts"][address(public_key(producer))] = {"balance": str(used), "nonce": "0"}
    add(state, genesis, customer, "SETTLE_JOB", 4, job_id=job)
    receipt = state["jobs"][job]["receipt"]
    assert [int(receipt[k]) for k in ("worker_pay", "verifier_pay", "producer_pay", "burn", "reward")] == expected
    invariant(state)
    with pytest.raises(RuleError):
        add(state, genesis, customer, "SETTLE_JOB", 5, job_id=job)


def test_rejection_cancel_and_expiry(network):
    genesis, customer, _, _, worker = network
    customer_id = address(public_key(customer))
    for outcome in ("REJECTED", "CANCELLED"):
        state, job = prepare(network)
        if outcome == "REJECTED":
            verified(network, state, job)("FAIL")
        else:
            with pytest.raises(RuleError):
                add(state, genesis, worker, "CANCEL_JOB", 2, job_id=job)
            add(state, genesis, customer, "CANCEL_JOB", 2, job_id=job)
        assert state["jobs"][job]["status"] == outcome
        assert int(state["accounts"][customer_id]["balance"]) == INITIAL
        invariant(state)

    from vectra.core import transition

    state, job = prepare(network)
    chain = genesis_id(genesis)
    last, _ = transition(state, 13, [], genesis, chain)
    expired, _ = transition(last, 14, [], genesis, chain)
    assert last["jobs"][job]["status"] == "OPEN"
    assert expired["jobs"][job]["status"] == "EXPIRED"
    assert int(expired["accounts"][customer_id]["balance"]) == INITIAL


def test_atomic_replay_and_conflict(network, tmp_path):
    genesis, customer, producer, _, worker = network
    store = Store(tmp_path / "node.sqlite", genesis)
    tx = sign_tx(customer, store.chain, "TRANSFER", 0,
                 {"to": address(public_key(worker)), "amount": "3"})
    first = create_block(producer, store.state(), genesis, store.chain, 1, store.chain, [tx])
    expected = (FIXTURES / "genesis-vector.json").read_bytes()
    assert canon({"genesis": genesis, "chain_id": store.chain, "block": first,
                  "block_id": block_id(first)}) == expected
    tampered = copy.deepcopy(first)
    tampered["txs"].append(tx)
    with pytest.raises(RuleError, match="nonce"):
        store.accept(tampered)
    assert store.tip()[0] == 0 and store.tx_height("0" * 64) is None
    wrong_state = copy.deepcopy(first)
    wrong_state["header"]["state_root"] = "00" * 32
    wrong_state["sig"] = producer.sign(bytes.fromhex(block_id(wrong_state))).hex()
    with pytest.raises(RuleError, match="state root"):
        store.accept(wrong_state)
    store.accept(first)
    good_tip = store.tip()
    store.db.close()
    restarted = Store(tmp_path / "node.sqlite", genesis)
    assert restarted.tip() == good_tip
    replica = Store(tmp_path / "replica.sqlite", genesis)
    replica.accept(first)
    assert replica.tip() == good_tip
    assert replica.state()["issued"] == str(INITIAL)
    conflicting = create_block(producer, initial_state(genesis), genesis, store.chain, 1, store.chain, [])
    with pytest.raises(RuleError, match="Conflicting signed headers"):
        replica.accept(conflicting)
    assert replica.halted and replica.tip() == good_tip
    restarted.db.close()
    replica.db.close()


def test_tampered_transaction(network):
    from vectra.core import validate_tx

    genesis, customer, _, _, worker = network
    chain = genesis_id(genesis)
    tx = sign_tx(customer, chain, "TRANSFER", 0, {"to": address(public_key(worker)), "amount": "1"})
    with pytest.raises(RuleError, match="Wrong chain"):
        validate_tx(tx, "11" * 32)
    tx["body"]["payload"]["amount"] = "2"
    with pytest.raises(RuleError, match="Ed25519"):
        validate_tx(tx, chain)
