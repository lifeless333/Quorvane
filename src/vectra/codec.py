"""Canonical data and Ed25519 identities for Genesis."""
import hashlib
import json
import os
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)

MAX_UINT = 2**64 - 1
ATOM = 100_000_000
CAP = 100_000_000 * ATOM
RESERVE = 100 * ATOM
INITIAL = 10_000 * ATOM


class RuleError(ValueError):
    def __init__(self, code, message, status=422):
        super().__init__(message)
        self.code = code
        self.status = status


def require(condition, message, code="RULE", status=422):
    if not condition:
        raise RuleError(code, message, status)


def check_tree(value):
    if type(value) is str:
        require(value.isascii(), "Expected ASCII string", "FORMAT", 400)
    elif type(value) is list:
        for item in value:
            check_tree(item)
    elif type(value) is dict:
        for key, item in value.items():
            require(type(key) is str and key.isascii(), "Expected ASCII key", "FORMAT", 400)
            check_tree(item)
    else:
        raise RuleError("FORMAT", "Expected string, array or object", 400)


def canon(value):
    check_tree(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("ascii")


def parse(raw):
    def unique(pairs):
        mapping = dict(pairs)
        require(len(mapping) == len(pairs), "Duplicate JSON key", "FORMAT", 400)
        return mapping

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        check_tree(value)
    except RuleError:
        raise
    except (UnicodeError, ValueError, RecursionError) as error:
        raise RuleError("FORMAT", "Invalid JSON", 400) from error
    return value


def fields(value, names):
    require(type(value) is dict and value.keys() == set(names.split()),
            "Unexpected fields", "FORMAT", 400)


def uint(value, lower=0, upper=MAX_UINT):
    require(type(value) is str and re.fullmatch(r"0|[1-9][0-9]{0,19}", value),
            "Expected canonical unsigned integer", "FORMAT", 400)
    result = int(value)
    require(lower <= result <= upper, "Integer out of range")
    return result


def parse_test_budget(value):
    match = re.fullmatch(r"([0-9]{1,5})(?:[.,]([0-9]{1,8}))?", value.strip())
    require(match, "Enter a VCT budget with up to 8 decimal places")
    whole, fraction = match.groups()
    amount = int(whole) * ATOM + int((fraction or "").ljust(8, "0"))
    require(1 <= amount <= INITIAL, "Testing budget must be between 0.00000001 and 10000 VCT")
    return amount


def hex_value(value, length=32):
    require(type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % (2 * length), value),
            "Invalid hex value", "FORMAT", 400)
    return bytes.fromhex(value)


def sha(data):
    return hashlib.sha256(data).digest()


def digest(tag, value):
    return sha(tag.encode("ascii") + b"\0" + canon(value)).hex()


def address(public):
    hex_value(public)
    return digest("VCT:ADDR:1", public)


def public_key(private):
    return private.public_key().public_bytes_raw().hex()


def verify(public, identity, signature):
    key = Ed25519PublicKey.from_public_bytes(hex_value(public))
    try:
        key.verify(hex_value(signature, 64), hex_value(identity))
    except InvalidSignature as error:
        raise RuleError("SIGNATURE", "Invalid Ed25519 signature", 400) from error


def new_key(path):
    key = Ed25519PrivateKey.generate()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(key.private_bytes_raw())
    return key


def read_key(path):
    return Ed25519PrivateKey.from_private_bytes(path.read_bytes())
