"""Run a versioned batch workload across several local processes."""
import argparse
import csv
import hashlib
from io import BytesIO
import json
import multiprocessing as mp
import os
from pathlib import Path
from time import perf_counter_ns

from .batches import MODEL_HASH, PROFILES, check_count, output_id, partition, shard_id, workload_id
from .codec import fields, require, uint
from .numeric_batch import accumulate, numeric_result, read_rows, row_hash
from .proof import matches, path as merkle_path, tree

def read_input(path):
    with Path(path).open("rb") as file:
        raw = file.read(20 * 1024 * 1024 + 1)
    if len(raw) > 20 * 1024 * 1024:
        raise ValueError(f"{Path(path).name}: файл больше 20 МиБ.")
    return raw


def hash_input(path):
    return hashlib.sha256(read_input(path)).hexdigest()


class Model:
    def __init__(self, path):
        import numpy as np
        import onnxruntime as ort

        self.np = np
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        self.std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        self.session.run(None, {self.input_name: np.zeros((1, 3, 224, 224), dtype=np.float32)})

    def predict(self, path, expected_hash):
        from PIL import Image, ImageOps

        raw = read_input(path)
        if hashlib.sha256(raw).hexdigest() != expected_hash:
            raise ValueError(f"{Path(path).name}: содержимое изменилось во время прогона.")
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG")) as image:
            if image.width * image.height > 16_000_000 or getattr(image, "is_animated", False):
                raise ValueError(f"{Path(path).name}: нужен статический PNG или JPEG, до 16 мегапикселей.")
            image = ImageOps.exif_transpose(image).convert("RGB")
            width, height = image.size
            scale = 256 / min(width, height)
            target = round(width * scale), round(height * scale)
            if max(target) > 8192:
                raise ValueError(f"{Path(path).name}: слишком большое соотношение сторон.")
            image = image.resize(target, Image.Resampling.BILINEAR)
            x, y = ((dimension - 224) // 2 for dimension in target)
            pixels = self.np.asarray(image.crop((x, y, x + 224, y + 224)), dtype=self.np.float32) / 255.0
        tensor = ((pixels - self.mean) / self.std).transpose(2, 0, 1)[None, ...].copy()
        return str(int(self.session.run(None, {self.input_name: tensor})[0].argmax()))


def evaluator(operation, model_path):
    return Model(model_path).predict if operation == "images" else numeric_result


def reveal_shard(values, levels, selected):
    return {"values": values, "openings": [
        {"i": str(index), "value": values[index], "siblings": merkle_path(levels, index)}
        for index in selected
    ]}


def run_worker(operation, model_path, channel, start, batch_id, seed):
    try:
        if batch_id is not None:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

            key = Ed25519PrivateKey.from_private_bytes(seed)
        predict = evaluator(operation, model_path)
        channel.send(("ready", os.getpid()))
        if not start.wait(90):
            raise TimeoutError("Не получен сигнал старта.")
        pending = {}
        while (task := channel.recv()) is not None:
            action, slot, *payload = task
            if action == "reveal":
                values, levels = pending.pop(slot)
                selected, = payload
                require(selected == sorted(set(selected)) and selected
                        and all(0 <= i < len(values) for i in selected), "Неверный запрос раскрытия.")
                channel.send(("revealed", slot, reveal_shard(values, levels, selected)))
                continue
            require(action == "compute" and slot not in pending, "Неизвестная или повторная команда.")
            job, inputs, hashes, interrupt = payload
            began = perf_counter_ns()
            values = []
            for item, checksum in zip(inputs, hashes, strict=True):
                values.append(predict(item, checksum))
                if interrupt:
                    # Deliberately stop after one calculation, before the commitment.
                    channel.send(("checkpoint", slot))
                    channel.recv()
                    return
            ended = perf_counter_ns()
            levels = tree(job, values)
            root = levels[-1][0].hex()
            signature = key.sign(bytes.fromhex(output_id(batch_id, slot, root))).hex() if batch_id else None
            pending[slot] = (values, levels)
            channel.send(("done", slot, began, ended, root, signature))
    except Exception as error:
        try:
            channel.send(("lost", str(error)))
        except (OSError, EOFError):
            pass
    finally:
        channel.close()


def receive(channels, timeout=90):
    from multiprocessing.connection import wait

    workers = {channel: worker for worker, channel in channels.items()}
    for channel in wait(workers, timeout=timeout):
        try:
            message = channel.recv()
        except (OSError, EOFError):
            message = ("lost", "Связь с процессом потеряна.")
        yield workers[channel], message


def wait_ready(channels):
    waiting = dict(channels)
    live = {}
    while waiting:
        received = list(receive(waiting))
        if not received:
            raise TimeoutError("Истекло время загрузки модели.")
        for worker, event in received:
            if event[0] != "ready":
                raise RuntimeError(f"Исполнитель {worker + 1}: {event[1]}")
            live[worker] = event[1]
            del waiting[worker]
    return live


def execute_shards(tasks, channels, processes, pids, start, simulate_failure, update):
    available = dict(channels)
    busy = {}
    complete = {}
    retries = {}
    reassigned = []

    def assign(worker, slot, interrupt=False):
        busy[worker] = slot
        try:
            channels[worker].send(("compute", *tasks[slot], interrupt))
        except (OSError, EOFError) as error:
            lose(worker, str(error))

    def lose(worker, reason):
        available.pop(worker)
        if processes[worker].is_alive():
            processes[worker].terminate()
        processes[worker].join()
        if worker not in busy:
            return
        slot = busy.pop(worker)
        if slot in retries:
            raise RuntimeError(f"Блок {slot + 1}: повторная попытка не удалась. {reason}")
        retries[slot] = worker

    for worker in range(len(channels)):
        assign(worker, worker, interrupt=simulate_failure and worker == 0)
    started = perf_counter_ns()
    start.set()
    while len(complete) < len(tasks):
        for slot, old in retries.items():
            if slot in complete or slot in busy.values():
                continue
            free = next((worker for worker in available if worker not in busy), None)
            if free is not None:
                assign(free, slot)
                event = {"slot": slot + 1, "from_worker": old + 1, "to_worker": free + 1,
                         "from_pid": pids[old], "to_pid": pids[free]}
                reassigned.append(event)
                update("retry", event)
        if not available:
            raise RuntimeError("Для незавершённых блоков не осталось исполнителей.")
        received = list(receive(available))
        if not received:
            raise TimeoutError("Истекло время ожидания блоков.")
        for worker, event in received:
            kind, *row = event
            if kind == "checkpoint":
                lose(worker, "Имитирован отказ до фиксации результата.")
            elif kind == "lost":
                lose(worker, row[0])
            elif kind == "done" and busy.get(worker) == row[0]:
                slot, began, ended, root, signature = row
                del busy[worker]
                complete[slot] = (worker, began, ended, root, signature)
            else:
                raise RuntimeError("Получен неожиданный результат.")
    return complete, reassigned, started


def collect_reveals(channels, completed, selected):
    # One worker can have multiple committed blocks after a reassignment.
    remaining = {}
    for slot, record in sorted(completed.items()):
        remaining.setdefault(record[0], []).append(slot)

    def request(worker):
        slot = remaining[worker][0]
        try:
            channels[worker].send(("reveal", slot, selected[slot]))
        except (OSError, EOFError) as error:
            raise RuntimeError(f"Блок {slot + 1}: исполнитель не раскрыл результат.") from error

    for worker in remaining:
        request(worker)
    reveals = {}
    while remaining:
        responses = list(receive({worker: channels[worker] for worker in remaining}, timeout=15))
        if not responses:
            raise TimeoutError("Истекло время ожидания раскрытия результатов.")
        for worker, event in responses:
            slot = remaining[worker][0]
            if event[0] != "revealed" or event[1] != slot:
                raise RuntimeError(f"Блок {slot + 1}: исполнитель не раскрыл результат.")
            reveals[slot] = event[2]
            remaining[worker].pop(0)
            if remaining[worker]:
                request(worker)
            else:
                del remaining[worker]
    return [reveals[slot] for slot in range(len(completed))]


def verify_selected(job, inputs, hashes, shards, reveals, selection, predict, mode, operation="images"):
    if operation == "numeric":
        from .compute import check_output

    values = []
    evidence = []
    for shard, reveal, indices in zip(shards, reveals, selection, strict=True):
        first, last = shard["first"] - 1, shard["last"]
        size = last - first
        require(indices == sorted(set(indices)) and len(indices) == check_count(mode, size)
                and all(0 <= index < size for index in indices), "Неверная выборка блока.")
        fields(reveal, "values openings")
        results, openings = reveal["values"], reveal["openings"]
        require(type(results) is list and len(results) == size and type(openings) is list
                and len(openings) == len(indices), "Неполное раскрытие блока.")
        for result in results:
            if operation == "numeric":
                check_output("BLOCK_SUM_V1", result)
            else:
                uint(result, upper=999)
        identity = shard_id(job, first, last)
        require(tree(identity, results)[-1][0].hex() == shard["root"],
                f"Раскрытие блока {shard['slot']} расходится с подписанным корнем.")
        for index, opening in zip(indices, openings, strict=True):
            fields(opening, "i value siblings")
            position = first + index
            result = results[index]
            if (opening["i"] != str(index) or opening["value"] != result
                    or not matches(identity, index, result, opening["siblings"], size, shard["root"])
                    or predict(inputs[position], hashes[position]) != result):
                raise ValueError(f"Результат не прошёл проверку. Блок {shard['slot']}, элемент {position + 1}.")
        values.extend(results)
        shard["checked_indices"] = [first + index for index in indices]
        evidence.append({"slot": str(shard["slot"] - 1), "root": shard["root"], "openings": openings})
    return values, evidence


def pilot(inputs, model_path, workers, update=lambda kind, data: None, *,
          simulate_failure=False, ledger=None, operation="images", verification="VP1"):
    profile = PROFILES[operation]
    ranges = partition(len(inputs), workers)
    require(verification == "VP1" or ledger is not None, "Выборочная проверка требует цепочки Genesis.")
    if operation == "images" and hashlib.sha256(model_path.read_bytes()).hexdigest() != MODEL_HASH:
        raise ValueError("Не совпал SHA‑256 модели MobileNetV2.")
    hasher = hash_input if operation == "images" else row_hash
    hashes = [hasher(item) for item in inputs]
    batch_id, seeds = ledger.open(profile, hashes, workers) if ledger else (None, [None] * workers)
    job = workload_id(profile, hashes)
    tasks = [
        (slot, shard_id(job, first, last), inputs[first:last], hashes[first:last])
        for slot, (first, last) in enumerate(ranges)
    ]
    ctx = mp.get_context("spawn")
    start = ctx.Event()
    channels = {}
    processes = {}
    try:
        update("status", "Подготавливаю процессы исполнителей…")
        for slot in range(workers):
            control, child = ctx.Pipe()
            try:
                process = ctx.Process(target=run_worker, args=(
                    operation, model_path, child, start, batch_id, seeds[slot],
                ))
                process.start()
            except Exception:
                control.close()
                raise
            finally:
                child.close()
            processes[slot] = process
            channels[slot] = control
        pids = wait_ready(channels)
        update("ready", [(slot + 1, pids[slot], first + 1, last)
                         for slot, (first, last) in enumerate(ranges)])
        update("status", "Исполнители обрабатывают свои блоки…")
        complete, reassigned, started = execute_shards(
            tasks, channels, processes, pids, start, simulate_failure, update,
        )
        shards = []
        for slot, (first, last) in enumerate(ranges):
            worker, began, ended, commitment, signature = complete[slot]
            shards.append({"slot": slot + 1, "worker": worker + 1, "pid": pids[worker],
                           "first": first + 1, "last": last, "root": commitment,
                           "began_ns": began, "ended_ns": ended, "sig": signature,
                           "ms": round((ended - began) / 1e6, 2)})
        selected = ledger.challenge(shards, reassigned) if ledger else [list(range(b - a)) for a, b in ranges]
        update("status", "Запрашиваю раскрытие результатов и путей Меркла…")
        reveals = collect_reveals(channels, complete, selected)
    finally:
        # Closing the worker's only peer also releases an idle worker.
        for channel in channels.values():
            channel.close()
        for process in processes.values():
            process.join(timeout=1)
            if process.is_alive():
                process.terminate()
                process.join()

    update("status", "Пересчитываю все элементы…" if verification == "VP1" else
           "Пересчитываю выбранные элементы каждого блока…")
    reference = evaluator(operation, model_path)
    began = perf_counter_ns()
    values, openings = verify_selected(
        job, inputs, hashes, shards, reveals, selected, reference, verification, operation,
    )
    verification_ms = round((perf_counter_ns() - began) / 1e6, 2)
    evidence = {"batch_id": batch_id or job, "mode": verification, "shards": openings}
    settlement = ledger.settle(shards, evidence) if ledger else None
    checked = [index for shard in shards for index in shard["checked_indices"]]
    first_finished = min(s["ended_ns"] for s in shards)
    last_started = max(s["began_ns"] for s in shards)
    return {"job": job, "operation": operation, "profile": profile,
            "summary": accumulate(inputs, values) if operation == "numeric" else None,
            "items": len(values), "values": values, "shards": shards, "reassigned": reassigned,
            "settlement": settlement, "verification": verification,
            "checked_indices": checked, "evidence": evidence,
            "all_overlap_ms": round(max(0, first_finished - last_started) / 1e6, 2),
            "parallel_ms": round((max(s["ended_ns"] for s in shards) - started) / 1e6, 2),
            "serial_ms": verification_ms if verification == "VP1" else None,
            "verification_ms": verification_ms, "verified": len(checked)}


def load_labels(path):
    labels = path.read_text(encoding="utf-8").splitlines()
    if len(labels) != 1000:
        raise ValueError("Нужен список из 1000 классов ImageNet.")
    return labels


def export_csv(destination, paths, labels, report):
    checked = set(report.get("checked_indices", range(len(report["values"]))))
    with Path(destination).open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        if report.get("operation") == "numeric":
            writer.writerow(("Строка данных", "Сумма", "Сумма квадратов", "Исполнитель", "Результат сверки"))
            for i, value in enumerate(report["values"], 1):
                worker = next(s["worker"] for s in report["shards"] if s["first"] <= i <= s["last"])
                writer.writerow((i, value["sum"], value["sumsq"], worker,
                                 "Совпал" if i - 1 in checked else "Вне выборки"))
            totals = report["summary"]
            writer.writerow(("Итого", totals["sum"], totals["sumsq"]))
            return
        writer.writerow(("Файл", "Класс MobileNetV2", "Исполнитель", "Результат сверки"))
        for i, (path, value) in enumerate(zip(paths, report["values"], strict=True), 1):
            name = Path(path).name
            if name.lstrip().startswith(("=", "+", "-", "@")):
                name = "'" + name
            worker = next(s["worker"] for s in report["shards"] if s["first"] <= i <= s["last"])
            writer.writerow((name, labels[int(value)], worker,
                             "Совпал" if i - 1 in checked else "Вне выборки"))


def main():
    from .pilot_window import launch

    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, default=Path("pilot-assets/model.onnx"))
    parser.add_argument("--labels", type=Path, default=Path("pilot-assets/labels.txt"))
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--simulate-failure", action="store_true")
    parser.add_argument("--numeric-csv", type=Path, help="Numeric rows instead of image files")
    parser.add_argument("--budget", help="Test VCT budget; enables on-chain settlement")
    parser.add_argument("--verification", choices=("VP1", "VP2"), default="VP1")
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args()
    if args.files and args.numeric_csv:
        parser.error("Choose either --numeric-csv or image files")
    if args.files or args.numeric_csv:
        if args.verification == "VP2" and not args.budget:
            parser.error("VP2 requires --budget to anchor the challenge on-chain")
        operation = "numeric" if args.numeric_csv else "images"
        inputs = read_rows(args.numeric_csv) if args.numeric_csv else args.files
        if args.budget:
            from .codec import parse_test_budget
            from .pilot_chain import paid_pilot

            result = paid_pilot(inputs, args.model, args.workers, parse_test_budget(args.budget),
                                simulate_failure=args.simulate_failure, operation=operation,
                                verification=args.verification)
        else:
            result = pilot(inputs, args.model, args.workers, simulate_failure=args.simulate_failure,
                           operation=operation)
        print(json.dumps(result, indent=2))
    else:
        launch(args.model, args.labels)


if __name__ == "__main__":
    mp.freeze_support()
    main()
