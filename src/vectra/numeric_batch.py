"""CSV input and exact per-row statistics for BLOCK_SUM_V1."""
import csv
import io
import re

from .codec import digest

MAX_CSV_BYTES = 128 * 1024
INTEGER = re.compile(r"[+-]?[0-9]{1,4}")


def read_rows(path):
    with path.open("rb") as file:
        raw = file.read(MAX_CSV_BYTES + 1)
    if len(raw) > MAX_CSV_BYTES:
        raise ValueError("CSV больше 128 КиБ.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as error:
        raise ValueError("Сохрани CSV в кодировке UTF-8.") from error
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = ";" if ";" in first else ","
    rows = []
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        for cells in reader:
            cells = [cell.strip() for cell in cells]
            if not cells or cells == [""]:
                continue
            if len(rows) == 32:
                raise ValueError("В пакете допускается до 32 строк данных.")
            if not 1 <= len(cells) <= 64 or (rows and len(cells) != len(rows[0])):
                raise ValueError(f"Строка {reader.line_num}: нужен одинаковый размер от 1 до 64 столбцов.")
            if any(not INTEGER.fullmatch(cell) or not -1000 <= int(cell) <= 1000 for cell in cells):
                raise ValueError(f"Строка {reader.line_num}: нужны целые числа от −1000 до 1000, без заголовка.")
            rows.append(tuple(str(int(cell)) for cell in cells))
    except csv.Error as error:
        raise ValueError(f"Строка {reader.line_num}: неверный формат CSV.") from error
    return tuple(rows)


def row_hash(row):
    return digest("VCT:PILOT:NUMERIC:ROW:1", list(row))


def numeric_result(row, checksum):
    from .compute import block_sum

    if row_hash(row) != checksum:
        raise ValueError("Строка данных не совпала с заданием.")
    return block_sum(list(row), None)


def accumulate(rows, values):
    if len(rows) != len(values):
        raise ValueError("Число результатов не совпало с числом строк.")
    return {"cells": sum(len(row) for row in rows),
            "sum": sum(int(value["sum"]) for value in values),
            "sumsq": sum(int(value["sumsq"]) for value in values)}
