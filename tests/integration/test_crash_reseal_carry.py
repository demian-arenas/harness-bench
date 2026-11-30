"""End-to-end offline integration tests: crash/carry, global spend preservation, and worker pool."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness_bench.dispatch import (
    CellRunOutcome,
    ScheduleMismatchError,
    carry_campaign,
    collect_failure_inclusive_records,
    run_campaign,
)
from harness_bench.domain import BudgetPolicy, CellSpec
from harness_bench.fixtures import DeterministicFixtureRunner
from harness_bench.ledger import BudgetLedger
from harness_bench.schedule import build_sealed_schedule


class _SpendThenFailRunner:
    """Spends real ledger budget before returning infra_invalid on attempt 1."""

    def __init__(self, *, fail_before_attempt: int) -> None:
        self._fail_before_attempt = fail_before_attempt

    def run_cell(
        self,
        *,
        cell: CellSpec,
        attempt: int,
        cell_id: str,
        ledger: BudgetLedger,
    ) -> CellRunOutcome:
        req_id = f"{cell_id}-r0"
        ledger.reserve(request_id=req_id, cell_id=cell_id, wire_sha256=req_id)
        ledger.settle(
            request_id=req_id,
            raw_usage={"input_tokens": 50_000, "output_tokens": 1_000},
        )
        if attempt < self._fail_before_attempt:
            return CellRunOutcome(
                status="infra_invalid", reward=None, duration_sec=5.0, reason="timeout_after_spend"
            )
        return CellRunOutcome(status="scored", reward=1.0, duration_sec=10.0, reason="completed")


def test_mid_campaign_bug_reseal_carry_and_fenced_stream_recovery(tmp_path: Path) -> None:
    tasks = [f"pub-task-{i:02d}" for i in range(6)]
    harnesses = ["stock", "config-v2", "wrapper-acp"]
    repetitions = 5
    seed = 20261115
    policy = BudgetPolicy(
        limit_micro=100_000_000,
        budget_guard_micro=5_000_000,
        request_limit=5_000,
    )

    sched_v1 = build_sealed_schedule(
        tasks=tasks,
        harnesses=harnesses,
        repetitions=repetitions,
        seed=seed,
        code_version="v1-rep-limit-bug",
    )
    root_attempt1 = tmp_path / "campaign-attempt1"
    res1 = run_campaign(
        root_attempt1,
        schedule=sched_v1,
        policy=policy,
        runner=DeterministicFixtureRunner(
            reject_repetition_gt=3,
            fence_on_cell=("pub-task-02", 2),
        ),
        infra_streak_limit=3,
    )

    assert res1.stop_reason == "infra_streak"
    assert res1.scored_cells == 54
    assert res1.infra_invalid_count == 3
    assert res1.reconciled_mismatch == 0

    snap1 = BudgetLedger(root_attempt1 / "budget.sqlite", policy).snapshot()
    assert snap1.fenced_count == 3
    assert snap1.fenced_micro == 3 * 3_585_000

    sched_v2 = build_sealed_schedule(
        tasks=tasks,
        harnesses=harnesses,
        repetitions=repetitions,
        seed=seed,
        code_version="v2-rep-limit-fixed",
    )
    assert sched_v2.schedule_sha256 == sched_v1.schedule_sha256
    assert sched_v2.seal_sha256 != sched_v1.seal_sha256

    root_final = tmp_path / "campaign"
    carry_report = carry_campaign(
        source_root=root_attempt1,
        dest_root=root_final,
        dest_schedule=sched_v2,
        policy=policy,
    )
    assert carry_report.carried_scored == 54
    assert carry_report.requeued_unscored == 36
    assert carry_report.copied_ledger_rows == snap1.request_count

    # Complete remaining cells using bounded concurrent workers
    res2 = run_campaign(
        root_final,
        schedule=sched_v2,
        policy=policy,
        runner=DeterministicFixtureRunner(reject_repetition_gt=None),
        infra_streak_limit=3,
        max_workers=4,
    )
    assert res2.stop_reason == "completed"
    assert res2.scored_cells == 90
    assert res2.attempts_executed == 36
    assert res2.reconciled_mismatch == 0

    records = collect_failure_inclusive_records(
        study_id="fixture-carry-test",
        roots=[root_attempt1, root_final],
        policy=policy,
    )
    assert len(records) == 93
    assert sum(1 for r in records if r.is_final_scored) == 90
    assert sum(1 for r in records if r.status == "infra_invalid") == 3
    assert sum(r.requests_fenced for r in records) == 3
    assert sum(r.fenced_reserved_micro for r in records) == 3 * 3_585_000

    final_snap = BudgetLedger(root_final / "budget.sqlite", policy).snapshot()
    assert sum(r.settled_cost_micro for r in records) == final_snap.settled_micro
    assert final_snap.committed_micro <= final_snap.admissible_limit_micro


def test_carry_preserves_infra_invalid_spend_in_global_campaign_budget(tmp_path: Path) -> None:
    """Spend from infra_invalid attempts must stay in the destination ledger after carry."""
    policy = BudgetPolicy(limit_micro=50_000_000, budget_guard_micro=5_000_000, request_limit=100)
    s1 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=7, code_version="v1"
    )
    r1 = tmp_path / "attempt1"
    # Allow 3 attempts (also verifies schema accepts attempt > 2) and fail first 2 with spend
    res1 = run_campaign(
        r1,
        schedule=s1,
        policy=policy,
        runner=_SpendThenFailRunner(fail_before_attempt=3),
        infra_streak_limit=10,
        max_attempts=3,
    )
    assert res1.scored_cells == 2
    assert res1.infra_invalid_count == 4

    snap1 = BudgetLedger(r1 / "budget.sqlite", policy).snapshot()
    assert snap1.settled_count == 6  # 4 infra_invalid + 2 scored

    s2 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=7, code_version="v2"
    )
    r2 = tmp_path / "campaign"
    # Invalidate t1 so it must rerun, while carrying ALL spend from r1 (including infra_invalid + invalidated)
    carry_campaign(
        source_root=r1,
        dest_root=r2,
        dest_schedule=s2,
        policy=policy,
        invalidate_predicate=lambda cell, _row: cell.task_id == "t1",
    )
    snap2 = BudgetLedger(r2 / "budget.sqlite", policy).snapshot()
    assert snap2.settled_micro == snap1.settled_micro
    assert snap2.settled_count == 6


def test_carry_rejects_mismatched_schedule(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=50_000_000, budget_guard_micro=5_000_000, request_limit=100)
    tasks = [f"t{i}" for i in range(6)]
    s1 = build_sealed_schedule(tasks=tasks, harnesses=["stock", "config-v2"], repetitions=2, seed=1)
    s2 = build_sealed_schedule(tasks=tasks, harnesses=["stock", "config-v2"], repetitions=2, seed=2)
    assert s1.schedule_sha256 != s2.schedule_sha256

    r1 = tmp_path / "r1"
    run_campaign(r1, schedule=s1, policy=policy, runner=DeterministicFixtureRunner())

    with pytest.raises(ScheduleMismatchError):
        carry_campaign(source_root=r1, dest_root=tmp_path / "r2", dest_schedule=s2, policy=policy)
