import csv

import pytest

from vectra.numeric_batch import accumulate, numeric_result, read_rows, row_hash
from vectra.parallel_pilot import export_csv


def test_numeric_rows_and_csv_export_are_exact(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("01; -2; +3\n\n-1000;0;1000\n", encoding="utf-8-sig")
    rows = read_rows(source)
    assert rows == (("1", "-2", "3"), ("-1000", "0", "1000"))
    values = [numeric_result(row, row_hash(row)) for row in rows]
    assert values == [{"sum": "2", "sumsq": "14"}, {"sum": "0", "sumsq": "2000000"}]
    assert accumulate(rows, values) == {"cells": 6, "sum": 2, "sumsq": 2000014}
    with pytest.raises(ValueError, match="не совпала"):
        numeric_result(rows[1], row_hash(rows[0]))

    destination = tmp_path / "output.csv"
    export_csv(destination, (), [], {
        "operation": "numeric", "values": values, "summary": accumulate(rows, values),
        "shards": [{"first": 1, "last": 1, "worker": 2}, {"first": 2, "last": 2, "worker": 2}],
    })
    with destination.open(encoding="utf-8-sig", newline="") as file:
        output = list(csv.reader(file, delimiter=";"))
    assert output[1:] == [
        ["1", "2", "14", "2", "Совпал"], ["2", "0", "2000000", "2", "Совпал"], ["Итого", "2", "2000014"],
    ]


@pytest.mark.parametrize("text", [
    "1;2\n3",
    "value,amount\n1,2",
    "1001\n0",
    "1;=1+1\n2;3",
    "1.5\n1",
    "0\n" * 33,
])
def test_numeric_invalid_csv_rejected(tmp_path, text):
    source = tmp_path / "invalid.csv"
    source.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        read_rows(source)
