"""SQLite-backed canonical chain, transaction index and blob storage."""
import sqlite3

from .codec import canon, digest, hex_value, parse, require, sha
from .core import authenticate_block, block_id, genesis_id, initial_state, validate_block

BLOB_LIMIT = 256 * 1024
BLOB_QUOTA = 64 * 1024 * 1024


class Store:
    def __init__(self, path, genesis):
        self.genesis = genesis
        self.chain = genesis_id(genesis)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS block (height INTEGER PRIMARY KEY, id TEXT NOT NULL, body BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS tx (id TEXT PRIMARY KEY, height INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS blob (id TEXT PRIMARY KEY, body BLOB NOT NULL);
        """)
        chain = self.get("chain")
        if chain is None:
            with self.db:
                self.set("chain", self.chain.encode())
                self.set("state", canon(initial_state(genesis)))
        else:
            require(chain.decode() == self.chain, "SQLite belongs to another chain")

    def get(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    @property
    def halted(self):
        return self.get("conflict") is not None

    def state(self):
        return parse(self.get("state"))

    def tip(self):
        row = self.db.execute("SELECT height,id,body FROM block ORDER BY height DESC LIMIT 1").fetchone()
        if row is None:
            return 0, self.chain, digest("VCT:STATE:1", self.state())
        return row[0], row[1], parse(row[2])["header"]["state_root"]

    def block(self, height):
        if height >= 2**63:
            return None
        row = self.db.execute("SELECT body FROM block WHERE height=?", (height,)).fetchone()
        return parse(row[0]) if row else None

    def accept(self, block):
        require(not self.halted, "Conflicting history", "HALTED", 503)
        incoming = authenticate_block(block, self.genesis, self.chain)
        height, previous, _ = self.tip()
        identity = block_id(block)
        if incoming <= height:
            old = self.block(incoming)
            if block_id(old) != identity:
                with self.db:
                    self.set("conflict", canon({"first": old, "second": block}))
                require(False, "Conflicting signed headers", "HALTED", 503)
            return
        updated, identities = validate_block(block, self.genesis, self.chain,
                                               self.state(), height + 1, previous)
        with self.db:
            self.db.execute("INSERT INTO block VALUES (?,?,?)", (incoming, identity, canon(block)))
            self.db.executemany("INSERT INTO tx VALUES (?,?)", [(i, incoming) for i in identities])
            self.set("state", canon(updated))

    def tx_height(self, identity):
        row = self.db.execute("SELECT height FROM tx WHERE id=?", (identity,)).fetchone()
        return row[0] if row else None

    def blob(self, identity):
        row = self.db.execute("SELECT body FROM blob WHERE id=?", (identity,)).fetchone()
        return row[0] if row else None

    def put_blob(self, identity, raw):
        hex_value(identity)
        require(len(raw) <= BLOB_LIMIT, "Blob exceeds limit", "TOO_LARGE", 413)
        require(sha(raw).hex() == identity and canon(parse(raw)) == raw, "Invalid blob bytes")
        if self.blob(identity) is not None:
            return False
        total = self.db.execute("SELECT COALESCE(SUM(length(body)),0) FROM blob").fetchone()[0]
        require(total + len(raw) <= BLOB_QUOTA, "Blob storage full", "QUOTA", 503)
        with self.db:
            self.db.execute("INSERT INTO blob VALUES (?, ?)", (identity, raw))
        return True
