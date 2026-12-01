import csv
import json

import pytest

from vectra.codec import RuleError
from vectra.image_batch import checked_count, prepare_images, read_batch, write_csv


def test_jpeg_and_png_map_equal_thirds(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    draw = pytest.importorskip("PIL.ImageDraw")
    from vectra.compute import demo_model, infer, model_arrays

    paths = [tmp_path / name for name in ("лево.png", "центр.jpg", "право.png")]
    for index, path in enumerate(paths):
        image = Image.new("RGB", (90, 48), "#111111")
        draw.Draw(image).rectangle((index * 30, 0, index * 30 + 29, 47), fill="#eeeeee")
        image.save(path)
    inputs = prepare_images(paths)
    params = model_arrays(demo_model())
    assert [infer(vector, params) for vector in inputs["items"]] == ["0", "1", "2"]
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps(inputs, ensure_ascii=False), encoding="utf-8")
    assert read_batch(manifest) == inputs


def test_short_batches_have_valid_proof_sizes():
    assert checked_count("VP1", 1) == 1
    assert checked_count("VP2", 2) == 1
    assert checked_count("VP2", 32) == 8
    with pytest.raises(RuleError, match="two images"):
        checked_count("VP2", 1)


def test_invalid_pixels_and_csv_formula_filenames(tmp_path):
    manifest = tmp_path / "batch.json"
    manifest.write_text(json.dumps({"names": ["file.png"], "items": [["256"] * 64]}))
    with pytest.raises(RuleError):
        read_batch(manifest)
    csv_path = tmp_path / "report.csv"
    write_csv(csv_path, {"indices": [1], "image_names": ["=1+1.png", "край.jpg"],
                         "image_values": ["0", "2"]})
    with csv_path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.reader(file, delimiter=";"))
    assert rows[1] == ["'=1+1.png", "Левая треть", "Нет"]
    assert rows[2] == ["край.jpg", "Правая треть", "Да"]
