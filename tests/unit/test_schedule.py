"""Unit tests for deterministic task-blocked schedule sealing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness_bench.schedule import (
    ScheduleIntegrityError,
    SealedSchedule,
    build_sealed_schedule,
)


def test_schedule_is_deterministic_and_task_blocked() -> None:
    tasks = ["task-a", "task-b", "task-c", "task-d"]
    harnesses = ["stock", "config-v2", "wrapper-acp"]

    s1 = build_sealed_schedule(tasks=tasks, harnesses=harnesses, repetitions=4, seed=20261115)
    s2 = build_sealed_schedule(tasks=tasks, harnesses=harnesses, repetitions=4, seed=20261115)

    assert s1 == s2
    assert len(s1.cells) == 4 * 3 * 4

    # Verify strict task-blocking: every contiguous block of len(harnesses) cells
    # shares the same (repetition, task_id) and covers all harnesses exactly once.
    block_size = len(harnesses)
    for start in range(0, len(s1.cells), block_size):
        block = s1.cells[start : start + block_size]
        assert len({c.task_id for c in block}) == 1
        assert len({c.repetition for c in block}) == 1
        assert {c.harness for c in block} == set(harnesses)


def test_reseal_preserves_schedule_sha_while_updating_seal_sha() -> None:
    tasks = ["t1", "t2"]
    harnesses = ["h1", "h2"]

    v1 = build_sealed_schedule(
        tasks=tasks, harnesses=harnesses, repetitions=3, seed=42, code_version="commit-a"
    )
    v2 = build_sealed_schedule(
        tasks=tasks, harnesses=harnesses, repetitions=3, seed=42, code_version="commit-b"
    )

    assert v1.schedule_sha256 == v2.schedule_sha256
    assert v1.seal_sha256 != v2.seal_sha256


def test_tampered_seal_file_fails_closed(tmp_path: Path) -> None:
    sealed = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1", "h2"], repetitions=2, seed=7
    )
    path = tmp_path / "seal.json"
    sealed.save(path)

    loaded = SealedSchedule.load(path)
    assert loaded == sealed

    # Tamper with a cell task_id on disk
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["cells"][0]["task_id"] = "tampered-task"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ScheduleIntegrityError):
        SealedSchedule.load(path)
