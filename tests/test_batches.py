from copy import deepcopy

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vectra.batches import BLOCK_SUM_PROFILE, MODEL_HASH, PILOT_NETWORK, output_id
from vectra.codec import ATOM, INITIAL, RuleError, address, public_key
from vectra.core import genesis_id, initial_state, sign_tx, transition


@pytest.mark.parametrize("profile", [MODEL_HASH, BLOCK_SUM_PROFILE])
def test_reassignment_pays_only_the_current_signer_and_only_once(profile):
    owner, verifier, producer, first, second = [Ed25519PrivateKey.generate() for _ in range(5)]
    addresses = [address(public_key(key)) for key in (owner, first, second)]
    g = {"v": "1", "network": PILOT_NETWORK, "producer_key": public_key(producer),
         "verifier_key": public_key(verifier), "model_hash": "00" * 32,
         "alloc": {addresses[0]: str(INITIAL)}}
    chain = genesis_id(g)
    price = 100 * ATOM + 1
    tx = sign_tx(owner, chain, "OPEN_BATCH", 0, {
        "model": profile, "price": str(price), "inputs": ["aa" * 32, "bb" * 32, "cc" * 32],
        "workers": [public_key(first), public_key(second)],
    })
    state, (identity,) = transition(initial_state(g), 1, [tx], g, chain)
    assert int(state["accounts"][addresses[0]]["balance"]) == INITIAL - price
    assert state["batches"][identity]["escrow"] == str(price)
    expired, _ = transition(state, 122, [], g, chain)
    assert expired["batches"][identity]["status"] == "EXPIRED"
    assert expired["accounts"][addresses[0]]["balance"] == str(INITIAL)
    reassign = sign_tx(owner, chain, "REASSIGN_SHARD", 1, {
        "batch_id": identity, "slot": "0", "worker": public_key(second),
    })
    state, _ = transition(state, 2, [reassign], g, chain)
    roots = ["ab" * 32, "cd" * 32]

    def settle(key, nonce):
        outputs = [{"root": root, "sig": signer.sign(bytes.fromhex(output_id(identity, slot, root))).hex()}
                   for slot, (signer, root) in enumerate(zip((key, second), roots, strict=True))]
        return sign_tx(verifier, chain, "SETTLE_BATCH", nonce, {"batch_id": identity, "outputs": outputs})

    before = deepcopy(state)
    with pytest.raises(RuleError):
        transition(state, 3, [settle(first, 0)], g, chain)
    assert state == before
    final, _ = transition(state, 3, [settle(second, 0)], g, chain)
    record = final["batches"][identity]
    assert record["status"] == "SETTLED" and record["escrow"] == "0"
    assert sum(int(shard["budget"]) for shard in record["shards"]) == price
    assert addresses[1] not in final["accounts"]
    assert int(final["accounts"][addresses[2]]["balance"]) > 0
    with pytest.raises(RuleError, match="already closed"):
        transition(final, 4, [settle(second, 1)], g, chain)
