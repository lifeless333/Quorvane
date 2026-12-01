"""Regression checks for the desktop run history."""
import json

from vectra.history import finished_runs


def journal(directory, events):
    directory.mkdir()
    (directory / "events.jsonl").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )


def test_previous_runs_stay_sorted_and_independent(tmp_path):
    first = tmp_path / "2026-11-27_01-05-02_420001"
    second = tmp_path / "2026-11-27_01-09-32_420002"
    unfinished = tmp_path / "2026-11-27_01-12-18_420003"
    damaged = tmp_path / "2026-11-27_01-13-18_420004"
    missing = tmp_path / "does-not-exist"
    journal(first, [{"event": "replica_aligned", "height": 21},
                    {"event": "local_complete", "duration_seconds": 110.7}])
    journal(second, [{"event": "session_started", "run_type": "manual", "mode": "VP2"},
                     {"event": "replica_aligned", "height": 22},
                     {"event": "local_complete", "duration_seconds": 112.1}])
    journal(unfinished, [{"event": "job_created"}])
    journal(damaged, [{"event": "replica_aligned", "height": "?"}, {"event": "local_complete"}])
    (first / "heights.jsonl").write_text('[2,1,null]\nnot JSON\n[3,2,1]\n', encoding="ascii")
    (second / "heights.jsonl").write_text('[3,1,1]\n["wrong",1,1]\n[6,2,2]\n', encoding="ascii")

    newer, older = finished_runs(tmp_path)
    assert finished_runs(missing) == []
    assert (newer.directory, older.directory) == (second, first)
    assert (newer.duration, older.duration) == (112, 111)
    assert (newer.height, older.height) == (22, 21)
    assert (newer.kind, older.kind) == ("Задача · VP‑2", "Демо")
    assert older.title == "27.11.2026 · 01:05:02"
    assert list(older.points()) == [[2, 1, None], [3, 2, 1]]
    assert list(newer.points()) == [[3, 1, 1], [6, 2, 2]]
