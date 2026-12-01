"""Merkle commitments and deterministic challenge sampling."""
from .codec import canon, fields, hex_value, require, sha, uint


def u32(number):
    return number.to_bytes(4, "big")


def leaf(job_id, index, value):
    return sha(b"\x00" + hex_value(job_id) + u32(index) + canon(value))


def parent(left, right):
    return sha(b"\x01" + left + right)


def tree(job_id, values):
    require(1 <= len(values) <= 64, "Invalid leaf count")
    levels = [[leaf(job_id, i, value) for i, value in enumerate(values)]]
    while len(levels[-1]) > 1:
        level = levels[-1]
        levels.append([parent(level[i], level[min(i + 1, len(level) - 1)])
                       for i in range(0, len(level), 2)])
    return levels


def path(levels, index):
    result = []
    for level in levels[:-1]:
        result.append(level[min(index ^ 1, len(level) - 1)].hex())
        index //= 2
    return result


def matches(job_id, index, value, siblings, n, root):
    if type(siblings) is not list or len(siblings) != (n - 1).bit_length():
        return False
    current = leaf(job_id, index, value)
    for item in siblings:
        other = hex_value(item)
        if index ^ 1 >= n and current != other:
            return False
        current = parent(other, current) if index % 2 else parent(current, other)
        n, index = (n + 1) // 2, index // 2
    return current.hex() == root


def indices(chain, job_id, commit_id, job):
    n, k = int(job["spec"]["n"]), int(job["spec"]["k"])
    if job["spec"]["mode"] == "VP1":
        return list(range(n))
    prefix = b"\x02" + b"".join(hex_value(value) for value in
                                (chain, job_id, commit_id, job["root"], job["seed"]))
    ceiling = (2**256 // n) * n
    chosen = set()
    for counter in range(4096):
        value = int.from_bytes(sha(prefix + u32(counter)), "big")
        if value < ceiling:
            chosen.add(value % n)
        if len(chosen) == k:
            return sorted(chosen)
    require(False, "Challenge sampling limit", "SAMPLING_LIMIT")


def check_openings(blob, job, values, selected):
    fields(blob, "openings")
    openings = blob["openings"]
    require(type(openings) is list and len(openings) == len(selected), "Wrong opening count")
    n = int(job["spec"]["n"])
    for index, opening in zip(selected, openings):
        fields(opening, "i value siblings")
        require(uint(opening["i"]) == index, "Wrong opening index")
        value = opening["value"]
        if value != values[index] or not matches(job["job_id"], index, value,
                                                opening["siblings"], n, job["root"]):
            return False
    return True
