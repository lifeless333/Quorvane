"""HTTP transport and signed transaction submission."""
import time
import urllib.error
import urllib.request

from .codec import RuleError, address, canon, parse, public_key, sha
from .core import sign_tx

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Client:
    def __init__(self, url):
        self.url = url.rstrip("/")

    def request(self, path, method="GET", data=None, limit=1024 * 1024):
        request = urllib.request.Request(self.url + "/v1/" + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with OPENER.open(request, timeout=4) as response:
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise RuleError("LIMIT", "Oversized response")
                return raw
        except urllib.error.HTTPError as error:
            try:
                info = parse(error.read(4096))["error"]
            except (ValueError, KeyError, TypeError):
                info = {"code": "HTTP", "message": str(error)}
            raise RuleError(info["code"], info["message"], error.code) from error

    def get(self, path):
        return parse(self.request(path))

    def upload(self, blob):
        raw = canon(blob)
        identity = sha(raw).hex()
        self.request("blobs/" + identity, "PUT", raw)
        return identity

    def download(self, identity):
        raw = self.request("blobs/" + identity, limit=256 * 1024)
        blob = parse(raw)
        if sha(raw).hex() != identity or canon(blob) != raw:
            raise RuleError("BAD_BLOB", "Blob hash or bytes mismatch")
        return blob

    def send(self, key, kind, payload):
        signer = address(public_key(key))
        chain = self.get("status")["chain_id"]
        nonce = self.get("accounts/" + signer)["nonce"]
        tx = sign_tx(key, chain, kind, nonce, payload)
        ack = parse(self.request("txs", "POST", canon(tx)))
        identity = ack["tx_id"]

        def included():
            receipt = self.get("txs/" + identity)
            if receipt["status"] == "dropped":
                raise RuleError("DROPPED", "Transaction dropped: " + identity)
            return receipt if receipt["status"] == "included" else None

        return wait_for(included, 25)


def wait_for(check, timeout=90, pause=0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result is not None:
            return result
        time.sleep(pause)
    raise TimeoutError("Timed out waiting for operation")
