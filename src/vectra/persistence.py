"""Single-writer leases and read-only archives for local chains."""
from contextlib import closing, contextmanager
import sqlite3

from .codec import RuleError


@contextmanager
def writer_lease(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise RuleError("LOCAL_BUSY", "This local chain is already running") from error
            raise
        try:
            yield
        finally:
            db.rollback()


def archive_chain(network, destination):
    source = (network / "producer.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source, uri=True)) as db:
        # Backup includes committed pages still in WAL and keeps the archived balance fixed.
        with closing(sqlite3.connect(destination / "producer.sqlite")) as snapshot:
            db.backup(snapshot)
            snapshot.execute("PRAGMA journal_mode=DELETE")
    (destination / "genesis.json").write_bytes((network / "genesis.json").read_bytes())
