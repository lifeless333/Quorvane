"""Prepare local PNG/JPEG images and export their reproducible brightness labels."""
import csv
import json

from .codec import RuleError, fields, require, uint

MAX_IMAGES = 32
LABELS = {"0": "Левая треть", "1": "Средняя треть", "2": "Правая треть"}


def prepare_images(paths):
    from PIL import Image, ImageOps

    require(1 <= len(paths) <= MAX_IMAGES, "Выбери от 1 до 32 изображений.")
    vectors = []
    for path in paths:
        try:
            require(path.is_file(), "Файл недоступен.")
            require(path.stat().st_size <= 20 * 1024 * 1024, "Файл больше 20 МиБ.")
            with Image.open(path, formats=("PNG", "JPEG")) as image:
                require(image.width * image.height <= 16_000_000, "Изображение больше 16 мегапикселей.")
                require(not getattr(image, "is_animated", False), "Нужен статический PNG или JPEG.")
                rgba = ImageOps.exif_transpose(image).convert("RGBA")
                background = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
                grayscale = Image.alpha_composite(background, rgba).convert("L")
                pixels = grayscale.resize((9, 8), Image.Resampling.BOX).tobytes()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            reason = str(error) if isinstance(error, RuleError) else "не удалось прочитать PNG или JPEG."
            raise RuleError("IMAGE", f"{path.name}: {reason}") from error
        vector = []
        # The unchanged model sums columns 0–2, 3–5 and 6–7. Feed one
        # equally weighted mean per image third into the corresponding band.
        for i in range(0, 72, 9):
            a, b, c = (str(sum(pixels[i + offset:i + offset + 3]) // 3) for offset in (0, 3, 6))
            vector.extend((a, "0", "0", b, "0", "0", c, "0"))
        vectors.append(vector)
    return {"names": [path.name for path in paths], "items": vectors}


def read_batch(path):
    with path.open("rb") as file:
        data = file.read(131_073)
    require(len(data) <= 131_072, "Image batch file is too large")
    batch = json.loads(data)
    fields(batch, "names items")
    names, items = batch["names"], batch["items"]
    require(type(names) is list and type(items) is list and 1 <= len(items) == len(names) <= MAX_IMAGES,
            "Invalid image batch length")
    require(all(isinstance(name, str) and 1 <= len(name) <= 255
                and "/" not in name and "\\" not in name for name in names), "Invalid image names")
    for item in items:
        require(type(item) is list and len(item) == 64, "Invalid image input length")
        for value in item:
            uint(value, upper=255)
    return batch


def checked_count(mode, count):
    if mode == "VP1":
        return count
    require(count >= 2, "VP-2 requires at least two images", "IMAGE_COUNT")
    return max(1, count // 4)


def write_csv(path, event):
    checked = set(event["indices"])
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file, delimiter=";")
        writer.writerow(("Файл", "Самая светлая область", "Пересчитано проверяющим"))
        for index, (name, value) in enumerate(zip(event["image_names"], event["image_values"], strict=True)):
            if name.lstrip().startswith(("=", "+", "-", "@")):
                name = "'" + name
            writer.writerow((name, LABELS[value], "Да" if index in checked else "Нет"))
