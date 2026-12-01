"""Genesis HTTP API, producer queue and verified replica."""
import asyncio
import copy
import logging
import urllib.error
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .client import Client
from .codec import RuleError, canon, hex_value, parse, require, uint
from .core import account, apply_tx, create_block, expire, validate_tx
from .store import BLOB_LIMIT

LOG = logging.getLogger("vectra")


class Node:
    def __init__(self, store, role, key=None, upstream=None, tick=5):
        self.store, self.role, self.key, self.tick = store, role, key, tick
        self.peer = Client(upstream) if upstream else None
        self.pending = {}
        self.dropped = {}

    def leader(self):
        require(self.role == "producer" and not self.store.halted,
                "Producer unavailable", "UNAVAILABLE", 503)

    def receipt(self, identity):
        height = self.store.tx_height(identity)
        if height:
            return {"tx_id": identity, "status": "included", "height": str(height)}
        if identity in self.pending:
            return {"tx_id": identity, "status": "pending"}
        if identity in self.dropped:
            return {"tx_id": identity, "status": "dropped"}
        return None

    def enqueue(self, tx):
        self.leader()
        identity = validate_tx(tx, self.store.chain)
        known = self.receipt(identity)
        if known:
            return known, 200
        require(len(self.pending) < 256, "Queue full", "QUOTA", 503)
        height = self.store.tip()[0] + 1
        self.select(height, admit=tx)
        self.pending[identity] = tx
        return {"tx_id": identity, "status": "pending"}, 202

    def select(self, height, admit=None):
        state = self.store.state()
        expire(state, height)
        selected, discarded = {}, []
        size = 2
        for identity, tx in self.pending.items():
            amount = len(canon(tx)) + 1
            if admit is None and (len(selected) == 32 or size + amount + 1024 > 65536):
                break
            trial = copy.deepcopy(state)
            try:
                apply_tx(trial, height, tx, self.store.genesis, self.store.chain)
            except RuleError:
                discarded.append(identity)
            else:
                state = trial
                selected[identity] = tx
                size += amount
        if admit is not None:
            apply_tx(state, height, admit, self.store.genesis, self.store.chain)
        return selected, discarded

    def produce(self):
        height, prev, _ = self.store.tip()
        selected, discarded = self.select(height + 1)
        block = create_block(self.key, self.store.state(), self.store.genesis,
                             self.store.chain, height + 1, prev, list(selected.values()))
        self.store.accept(block)
        for identity in (*selected, *discarded):
            del self.pending[identity]
        for identity in discarded:
            self.dropped[identity] = None
        while len(self.dropped) > 1024:
            self.dropped.pop(next(iter(self.dropped)))

    async def replicate(self):
        remote = await asyncio.to_thread(self.peer.get, "status")
        require(remote["chain_id"] == self.store.chain, "Replica source uses a different chain")
        current = self.store.tip()[0]
        remote_height = uint(remote["height"])
        common = min(current, remote_height)
        if common:
            sample = await asyncio.to_thread(self.peer.get, f"blocks/{common}")
            require(sample["header"]["height"] == str(common), "Peer returned wrong height")
            self.store.accept(sample)
        for height in range(current + 1, min(current + 64, remote_height) + 1):
            block = await asyncio.to_thread(self.peer.get, f"blocks/{height}")
            require(block["header"]["height"] == str(height), "Peer returned wrong height")
            self.store.accept(block)

    async def run(self):
        while not self.store.halted:
            try:
                if self.role == "producer":
                    await asyncio.sleep(self.tick)
                    self.produce()
                    continue
                await self.replicate()
            except (RuleError, urllib.error.URLError, TimeoutError) as error:
                LOG.warning("%s: %s", self.role, error)
            await asyncio.sleep(0.5)


def present(value):
    require(value is not None, "Unknown object", "NOT_FOUND", 404)
    return value


async def read_limited(request, limit):
    body = bytearray()
    async for chunk in request.stream():
        require(len(body) + len(chunk) <= limit, "Request too large", "TOO_LARGE", 413)
        body.extend(chunk)
    return bytes(body)


def application(node):
    store = node.store

    @asynccontextmanager
    async def lifecycle(_app):
        task = asyncio.create_task(node.run())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            store.db.close()

    app = FastAPI(lifespan=lifecycle)

    @app.exception_handler(RuleError)
    async def errors(_request, error):
        return JSONResponse({"error": {"code": error.code, "message": str(error)}}, error.status)

    @app.get("/v1/status")
    async def status():
        height, identity, state = store.tip()
        return {"chain_id": store.chain, "height": str(height), "block_id": identity,
                "state_root": state, "role": node.role, "halted": str(int(store.halted))}

    @app.get("/v1/genesis")
    async def genesis():
        return store.genesis

    @app.get("/v1/blocks/{height}")
    async def block(height):
        return present(store.block(uint(height, 1)))

    @app.get("/v1/accounts/{who}")
    async def balance(who):
        hex_value(who)
        return {**account(store.state(), who), "address": who}

    @app.get("/v1/jobs")
    async def jobs():
        return {"jobs": [{**job, "job_id": identity}
                         for identity, job in sorted(store.state()["jobs"].items())
                         if int(job["escrow"]) > 0]}

    @app.get("/v1/jobs/{identity}")
    async def job(identity):
        hex_value(identity)
        return {**present(store.state()["jobs"].get(identity)), "job_id": identity}

    @app.get("/v1/batches/{identity}")
    async def batch(identity):
        hex_value(identity)
        return present(store.state().get("batches", {}).get(identity))

    @app.get("/v1/txs/{identity}")
    async def receipt(identity):
        hex_value(identity)
        return present(node.receipt(identity))

    @app.post("/v1/txs")
    async def submit(request: Request):
        node.leader()
        reply, code = node.enqueue(parse(await read_limited(request, 4096)))
        return JSONResponse(reply, code)

    @app.put("/v1/blobs/{identity}")
    async def upload(identity, request: Request):
        node.leader()
        added = store.put_blob(identity, await read_limited(request, BLOB_LIMIT))
        return JSONResponse({"hash": identity}, 201 if added else 200)

    @app.get("/v1/blobs/{identity}")
    async def download(identity):
        hex_value(identity)
        return Response(present(store.blob(identity)), media_type="application/json")

    return app
