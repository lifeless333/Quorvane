"""Bounded, integer-only execution of versioned compute operations."""
import re

import numpy as np

from .codec import fields, require


def scalar(value, low, high):
    require(type(value) is str and re.fullmatch(r"0|-?[1-9][0-9]{0,19}", value),
            "Invalid integer tensor")
    result = int(value)
    require(low <= result <= high, "Tensor value out of range")
    return result


def vector(values, size, low, high):
    require(type(values) is list and len(values) == size, "Invalid vector shape")
    return np.array([scalar(v, low, high) for v in values], dtype=np.int64)


def matrix(values, rows, cols, low, high):
    require(type(values) is list and len(values) == rows, "Invalid matrix shape")
    return np.stack([vector(row, cols, low, high) for row in values])


def model_arrays(model):
    fields(model, "w1 b1 w2 b2")
    return (matrix(model["w1"], 8, 64, -127, 127), vector(model["b1"], 8, -127, 127),
            matrix(model["w2"], 3, 8, -127, 127), vector(model["b2"], 3, -127, 127))


def infer(image, model):
    w1, b1, w2, b2 = model
    pixels = vector(image, 64, 0, 255)
    hidden = np.maximum(w1 @ pixels + b1, 0)
    return str(int(np.argmax(w2 @ hidden + b2)))


def matmul(item, _model):
    fields(item, "a b")
    result = matrix(item["a"], 4, 4, -100, 100) @ matrix(item["b"], 4, 4, -100, 100)
    return [[str(v) for v in row] for row in result.tolist()]


def block_sum(item, _model):
    require(type(item) is list and 1 <= len(item) <= 64, "Invalid sum block")
    numbers = vector(item, len(item), -1000, 1000)
    return {"sum": str(int(numbers.sum())), "sumsq": str(int(numbers @ numbers))}


OPERATIONS = {"AI_INFER_INT8_V1": infer, "MATMUL_INT_V1": matmul, "BLOCK_SUM_V1": block_sum}


def input_items(blob, n):
    fields(blob, "items")
    items = blob["items"]
    require(type(items) is list and len(items) == n, "Wrong item count")
    return items


def check_output(kind, value):
    if kind == "AI_INFER_INT8_V1":
        scalar(value, 0, 2)
    elif kind == "MATMUL_INT_V1":
        matrix(value, 4, 4, -40000, 40000)
    else:
        fields(value, "sum sumsq")
        scalar(value["sum"], -64000, 64000)
        scalar(value["sumsq"], 0, 64000000)


def demo_model():
    # Three hand-set brightness filters feed a three-class linear head.
    weights = [[str(int(index % 8 // 3 == group)) for index in range(64)] for group in range(3)]
    weights.extend([["0"] * 64 for _ in range(5)])
    return {"w1": weights, "b1": ["0"] * 8,
            "w2": [[str(int(i == j)) for i in range(8)] for j in range(3)], "b2": ["0"] * 3}


def demo_images():
    return {"items": [[str(100 + i if col % 8 // 3 == i % 3 else i) for col in range(64)]
                      for i in range(32)]}
