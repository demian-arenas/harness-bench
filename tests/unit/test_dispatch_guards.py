"""Regression tests for dispatcher reservation fencing, carry conflicts, and read-only probes."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pytest

from harness_bench.cli.main import _policy_from_args, build_parser
from harness_bench.dispatch import (
    AttemptRow,
    AttemptStore,
    CellRunOutcome,
    DispatchError,
    run_campaign,
)
from harness_bench.domain import BudgetPolicy, CellSpec
from harness_bench.ledger import BudgetLedger
from harness_bench.schedule import build_sealed_schedule


class _UnsettledRunner:
    """Reserves a request and returns normally without settling or fencing it."""

    def __init__(self, status: Literal["scored", "infra_invalid"]) -> None:
        self._status = status

    def run_cell(
        self,
        *,
        cell: CellSpec,
        attempt: int,
        cell_id: str,
        ledger: BudgetLedger,
    ) -> CellRunOutcome:
        ledger.reserve(request_id=f"{cell_id}-t00", cell_id=cell_id, wire_sha256="leak")
        return CellRunOutcome(
            status=self._status,
            reward=1.0 if self._status == "scored" else None,
            duration_sec=0.0,
            reason="completed" if self._status == "scored" else "runner_reported_invalid",
        )


@pytest.mark.parametrize("status", ["scored", "infra_invalid"])
def test_run_campaign_fences_reservations_left_open_by_runner(
    tmp_path: Path, status: Literal["scored", "infra_invalid"]
) -> None:
    policy = BudgetPolicy(limit_micro=50_000_000, budget_guard_micro=1_000_000, request_limit=50)
    sched = build_sealed_schedule(tasks=["t1", "t2"], harnesses=["h"], repetitions=1, seed=3)
    root = tmp_path / "leak"

    result = run_campaign(
        root,
        schedule=sched,
        policy=policy,
        runner=_UnsettledRunner(status),
        max_attempts=1,
        infra_streak_limit=10,
    )
    assert result.attempts_executed == 2

    ledger = BudgetLedger(root / "budget.sqlite", policy)
    snap = ledger.snapshot()
    assert snap.reserved_count == 0
    assert snap.active_reserved_micro == 0
    assert snap.fenced_count == 2
    for row in AttemptStore.read_attempts_readonly(root / "dispatch.sqlite", sched):
        req = ledger.get_request(f"{row.cell_id}-t00")
        assert req is not None and req.state == "fenced"
        assert req.fence_reason == "runner_returned_unsettled"


def _row(idx: int, attempt: int, cell_id: str, status: Any = "scored") -> AttemptRow:
    return AttemptRow(
        idx=idx,
        attempt=attempt,
        cell_id=cell_id,
        status=status,
        reason="completed" if status == "scored" else "crash_recovery",
        reward=1.0 if status == "scored" else None,
        started_at=1.0,
        finished_at=2.0,
        duration_sec=1.0,
        carried_from=None,
    )


def _store(tmp_path: Path) -> AttemptStore:
    sched = build_sealed_schedule(tasks=["t1", "t2"], harnesses=["h"], repetitions=1, seed=5)
    return AttemptStore(tmp_path / "dispatch.sqlite", sched)


def test_carry_rejects_second_scored_row_for_same_cell(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.insert_carried_attempts_batch([_row(0, 1, "c-0-a1")], source_label="src") == 1

    with pytest.raises(DispatchError, match="already has a scored attempt"):
        store.insert_carried_attempts_batch([_row(0, 2, "c-0-a2")], source_label="src")

    # Identical re-carry stays idempotent.
    assert store.insert_carried_attempts_batch([_row(0, 1, "c-0-a1")], source_label="src") == 0
    assert [(r.idx, r.attempt) for r in store.list_attempts()] == [(0, 1)]


def test_carry_wraps_cell_id_collision_and_rolls_back(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.insert_carried_attempts_batch([_row(0, 1, "c-shared")], source_label="src")

    batch = [_row(1, 1, "c-1-a1", "infra_invalid"), _row(1, 2, "c-shared")]
    with pytest.raises(DispatchError, match="cell_id='c-shared'") as excinfo:
        store.insert_carried_attempts_batch(batch, source_label="src")
    assert isinstance(excinfo.value.__cause__, sqlite3.IntegrityError)
    assert [(r.idx, r.attempt) for r in store.list_attempts()] == [(0, 1)]


class _ProbeFailingConnection:
    def __init__(self) -> None:
        self.closed = False

    def execute(self, sql: str, *_args: object) -> Any:
        if "sqlite_master" in sql:
            raise sqlite3.OperationalError("unable to open database file")
        return None

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("opener", ["dispatch", "ledger"])
def test_readonly_probe_failure_closes_first_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opener: str
) -> None:
    db_path = tmp_path / "x.sqlite"
    sqlite3.connect(db_path).close()
    real_connect = sqlite3.connect
    first = _ProbeFailingConnection()
    calls: list[str] = []

    def fake_connect(database: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(database)
        if len(calls) == 1:
            return first
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fake_connect)
    if opener == "dispatch":
        con = AttemptStore._connect_readonly(db_path)
    else:
        con = BudgetLedger._connect_readonly(db_path)
    try:
        assert first.closed
        assert "immutable=1" in calls[1]
    finally:
        con.close()


def test_cli_usd_amounts_convert_exactly_with_decimal() -> None:
    args = build_parser().parse_args(
        ["run", "--seal", "s.json", "--root", "r", "--limit-usd", "1.0000005", "--guard-usd", "0.1"]
    )
    assert args.limit_usd == Decimal("1.0000005")
    policy = _policy_from_args(args)
    # float(1.0000005) * 1e6 rounds to 1_000_001; exact half-even Decimal gives 1_000_000.
    assert policy.limit_micro == 1_000_000
    assert policy.budget_guard_micro == 100_000

    with pytest.raises(SystemExit):
        build_parser().parse_args(["run", "--seal", "s.json", "--root", "r", "--limit-usd", "nan"])
