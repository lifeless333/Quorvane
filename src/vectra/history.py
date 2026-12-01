"""Load finished dashboard runs without modifying their journals."""
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path


def log_event(line):
    try:
        value = json.loads(line)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) and "event" in value else None


@dataclass(frozen=True)
class RunRecord:
    directory: Path
    events: list
    duration: int
    height: int

    @property
    def kind(self):
        for event in self.events:
            if event["event"] == "session_started" and event.get("run_type") == "manual":
                mode = "VP‑1" if event.get("mode") == "VP1" else "VP‑2"
                return f"Общая · {mode}" if event.get("storage") == "shared" else f"Задача · {mode}"
        return "Демо"

    @property
    def title(self):
        try:
            date = datetime.strptime(self.directory.name, "%Y-%m-%d_%H-%M-%S_%f")
        except ValueError:
            return self.directory.name
        return date.strftime("%d.%m.%Y · %H:%M:%S")

    def points(self):
        try:
            samples = (self.directory / "heights.jsonl").read_text(encoding="ascii").splitlines()
        except (OSError, UnicodeError):
            return
        for sample in samples:
            try:
                values = json.loads(sample)
            except ValueError:
                continue
            if (isinstance(values, list) and len(values) == 3
                    and all(type(value) is int and value >= 0 for value in values[:2])
                    and (values[2] is None or type(values[2]) is int and values[2] >= 0)):
                yield values


def finished_runs(directory):
    try:
        sessions = sorted(directory.iterdir(), reverse=True)
    except OSError:
        return []
    records = []
    for session in sessions:
        try:
            journal = (session / "events.jsonl").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        events = [event for line in journal.splitlines() if (event := log_event(line))]
        by_kind = {event["event"]: event for event in events if isinstance(event["event"], str)}
        try:
            duration = round(by_kind["local_complete"]["duration_seconds"])
            height = int(by_kind["replica_aligned"]["height"])
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
        records.append(RunRecord(session, events, duration, height))
    return records
