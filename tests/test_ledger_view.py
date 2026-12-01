from pathlib import Path

from vectra.codec import address, canon, parse
from vectra.ledger_view import open_ledger
from vectra.store import Store


def test_ledger_reads_persisted_transfer_without_modifying_chain(tmp_path):
    network = tmp_path / "network"
    network.mkdir()
    vector = parse((Path(__file__).resolve().parents[1] / "fixtures" / "genesis-vector.json").read_bytes())
    genesis = vector["genesis"]
    (network / "genesis.json").write_bytes(canon(genesis))
    database = network / "producer.sqlite"
    store = Store(database, genesis)
    store.accept(vector["block"])
    store.db.close()
    original = database.read_bytes()

    snapshot = open_ledger(tmp_path, [])
    transfer, = snapshot.activity
    assert transfer["kind"] == "TRANSFER" and transfer["amount"] == 3
    assert snapshot.name(transfer["from"]) == "Заказчик"
    assert snapshot.name(transfer["to"]) == "Получатель перевода"
    assert int(snapshot.accounts[transfer["to"]]["balance"]) == 3
    assert snapshot.blocks[0][0] == vector["block_id"]
    assert snapshot.name(address(genesis["verifier_key"])) == "Проверяющий"
    assert database.read_bytes() == original
