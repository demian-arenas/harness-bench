"""Hypothesis property tests for carry idempotency and spend preservation."""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from harness_bench.dispatch import carry_campaign, run_campaign
from harness_bench.domain import BudgetPolicy
from harness_bench.fixtures import DeterministicFixtureRunner
from harness_bench.ledger import BudgetLedger
from harness_bench.schedule import build_sealed_schedule


@settings(max_examples=15, deadline=None)
@given(
    n_tasks=st.integers(min_value=2, max_value=5),
    reps=st.integers(min_value=2, max_value=4),
    seed=st.integers(min_value=1, max_value=10_000),
)
def test_carry_is_idempotent_and_conserves_spend(n_tasks: int, reps: int, seed: int) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        tasks = [f"task-{i:02d}" for i in range(n_tasks)]
        harnesses = ["stock", "config-v2"]
        policy = BudgetPolicy(
            limit_micro=100_000_000,
            budget_guard_micro=5_000_000,
            request_limit=5_000,
        )

        sched_v1 = build_sealed_schedule(
            tasks=tasks, harnesses=harnesses, repetitions=reps, seed=seed, code_version="v1"
        )
        root_v1 = base / "attempt1"
        # Halt after rep 1 via injected rep>1 bug
        run_campaign(
            root_v1,
            schedule=sched_v1,
            policy=policy,
            runner=DeterministicFixtureRunner(reject_repetition_gt=1),
            infra_streak_limit=3,
        )

        sched_v2 = build_sealed_schedule(
            tasks=tasks, harnesses=harnesses, repetitions=reps, seed=seed, code_version="v2"
        )
        root_v2 = base / "campaign"

        first = carry_campaign(
            source_root=root_v1, dest_root=root_v2, dest_schedule=sched_v2, policy=policy
        )
        snap_after_first = BudgetLedger(root_v2 / "budget.sqlite", policy).snapshot()

        second = carry_campaign(
            source_root=root_v1, dest_root=root_v2, dest_schedule=sched_v2, policy=policy
        )
        snap_after_second = BudgetLedger(root_v2 / "budget.sqlite", policy).snapshot()

        assert first.carried_scored == n_tasks * len(harnesses)
        assert second.carried_scored == first.carried_scored
        assert second.copied_ledger_rows == 0
        assert snap_after_second == snap_after_first
        assert snap_after_second.committed_micro <= snap_after_second.admissible_limit_micro
