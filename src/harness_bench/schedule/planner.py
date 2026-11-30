"""Deterministic task-blocked schedule generator and SHA-256 sealing."""

from __future__ import annotations

import json
import random
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from harness_bench.domain import CellSpec, canonical_json, sha256_canonical

SCHEDULE_SCHEMA = "harness-bench-schedule/v1"


class ScheduleIntegrityError(Exception):
    """Raised when a sealed schedule fails cryptographic integrity verification."""


class SealedSchedule(BaseModel):
    """Immutable, SHA-256 sealed task-blocked campaign schedule."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = SCHEDULE_SCHEMA
    seed: int
    tasks: tuple[str, ...]
    harnesses: tuple[str, ...]
    repetitions: int = Field(ge=1)
    code_version: str = Field(min_length=1)
    cells: tuple[CellSpec, ...]
    schedule_sha256: str
    seal_sha256: str

    def verify(self) -> None:
        """Fail closed if schedule or seal hashes do not match canonical contents."""
        expected_schedule = compute_schedule_sha256(self.cells)
        if self.schedule_sha256 != expected_schedule:
            raise ScheduleIntegrityError(
                f"schedule_sha256 mismatch: expected {expected_schedule}, got {self.schedule_sha256}"
            )
        expected_seal = compute_seal_sha256(
            schema_version=self.schema_version,
            seed=self.seed,
            tasks=self.tasks,
            harnesses=self.harnesses,
            repetitions=self.repetitions,
            code_version=self.code_version,
            schedule_sha256=self.schedule_sha256,
        )
        if self.seal_sha256 != expected_seal:
            raise ScheduleIntegrityError(
                f"seal_sha256 mismatch: expected {expected_seal}, got {self.seal_sha256}"
            )

    def save(self, path: Path) -> None:
        self.verify()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(canonical_json(self.model_dump(mode="json")) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> SealedSchedule:
        raw = json.loads(path.read_text(encoding="utf-8"))
        sealed = cls.model_validate(raw)
        sealed.verify()
        return sealed


def compute_schedule_sha256(cells: tuple[CellSpec, ...]) -> str:
    """Hash the ordered cell schedule independently of code_version."""
    return sha256_canonical([cell.model_dump(mode="json") for cell in cells])


def compute_seal_sha256(
    *,
    schema_version: str,
    seed: int,
    tasks: tuple[str, ...],
    harnesses: tuple[str, ...],
    repetitions: int,
    code_version: str,
    schedule_sha256: str,
) -> str:
    """Hash the full campaign seal binding schedule, inputs, and code_version."""
    return sha256_canonical(
        {
            "schema_version": schema_version,
            "seed": seed,
            "tasks": list(tasks),
            "harnesses": list(harnesses),
            "repetitions": repetitions,
            "code_version": code_version,
            "schedule_sha256": schedule_sha256,
        }
    )


def build_sealed_schedule(
    *,
    tasks: list[str] | tuple[str, ...],
    harnesses: list[str] | tuple[str, ...],
    repetitions: int,
    seed: int,
    code_version: str = "v1",
) -> SealedSchedule:
    """Generate a deterministic, task-blocked, SHA-256 sealed schedule.

    Each repetition shuffles tasks deterministically, and within each
    (repetition, task) block shuffles harnesses so all harnesses execute
    adjacent to one another on the same task. This preserves balance across
    harnesses even if a campaign halts early on a budget guard.
    """
    unique_tasks = tuple(dict.fromkeys(tasks))
    unique_harnesses = tuple(dict.fromkeys(harnesses))
    if not unique_tasks:
        raise ValueError("tasks must be non-empty")
    if not unique_harnesses:
        raise ValueError("harnesses must be non-empty")
    if repetitions < 1:
        raise ValueError("repetitions must be >= 1")

    rng = random.Random(seed)
    cells: list[CellSpec] = []
    idx = 0
    for rep in range(1, repetitions + 1):
        rep_tasks = list(unique_tasks)
        rng.shuffle(rep_tasks)
        for task_id in rep_tasks:
            block_harnesses = list(unique_harnesses)
            rng.shuffle(block_harnesses)
            for harness in block_harnesses:
                cells.append(
                    CellSpec(
                        index=idx,
                        task_id=task_id,
                        harness=harness,
                        repetition=rep,
                    )
                )
                idx += 1

    cell_tuple = tuple(cells)
    schedule_sha = compute_schedule_sha256(cell_tuple)
    seal_sha = compute_seal_sha256(
        schema_version=SCHEDULE_SCHEMA,
        seed=seed,
        tasks=unique_tasks,
        harnesses=unique_harnesses,
        repetitions=repetitions,
        code_version=code_version,
        schedule_sha256=schedule_sha,
    )
    sealed = SealedSchedule(
        schema_version=SCHEDULE_SCHEMA,
        seed=seed,
        tasks=unique_tasks,
        harnesses=unique_harnesses,
        repetitions=repetitions,
        code_version=code_version,
        cells=cell_tuple,
        schedule_sha256=schedule_sha,
        seal_sha256=seal_sha,
    )
    sealed.verify()
    return sealed
