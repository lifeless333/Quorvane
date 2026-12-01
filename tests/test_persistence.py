from pathlib import Path

import pytest

from vectra.codec import RuleError, canon, parse
from vectra.persistence import archive_chain, writer_lease
from vectra.store import Store
from vectra.ledger_view import open_ledger


def test_only_one_writer_can_lease_a_chain(tmp_path):
    path = tmp_path / "shared.lease.sqlite"
    with writer_lease(path):
        with pytest.raises(RuleError, match="already running"):
            with writer_lease(path):
                pytest.fail("Concurrent writer acquired lease")
    with writer_lease(path):
        assert path.is_file()


def test_archive_keeps_previous_wallet_snapshot(tmp_path):
    vector_path = Path(__file__).resolve().parents[1] / "fixtures" / "genesis-vector.json"
    vector = parse(vector_path.read_bytes())
    genesis = vector["genesis"]
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "genesis.json").write_bytes(canon(genesis))
    archive = tmp_path / "old-run" / "network"
    archive.mkdir(parents=True)
    store = Store(shared / "producer.sqlite", genesis)
    try:
        archive_chain(shared, archive)
        store.accept(vector["block"])
        old = open_ledger(archive.parent, [])
        assert len(old.blocks) == 0 and old.activity == []
        assert len(old.accounts) == 1
    finally:
        store.db.close()
