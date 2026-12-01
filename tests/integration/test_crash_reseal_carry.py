"""End-to-end offline integration tests: crash/carry, global spend preservation, and worker pool."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from harness_bench.dispatch import (
    AttemptStore,
    CampaignLockError,
    CellRunOutcome,
    ScheduleMismatchError,
    carry_campaign,
    collect_failure_inclusive_records,
    run_campaign,
)
from harness_bench.domain import BudgetPolicy, CellSpec
from harness_bench.fixtures import DeterministicFixtureRunner
from harness_bench.ledger import BudgetExhaustedError, BudgetLedger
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


def test_carry_rejects_identical_seal_sha256(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=50_000_000, budget_guard_micro=5_000_000, request_limit=100)
    s1 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["stock"], repetitions=1, seed=1, code_version="v1"
    )
    r1 = tmp_path / "r1"
    run_campaign(r1, schedule=s1, policy=policy, runner=DeterministicFixtureRunner())

    with pytest.raises(ScheduleMismatchError, match="identical seal_sha256"):
        carry_campaign(source_root=r1, dest_root=tmp_path / "r2", dest_schedule=s1, policy=policy)


def test_collect_is_strictly_readonly_and_validates_schedules(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=50_000_000, budget_guard_micro=5_000_000, request_limit=100)
    s1 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["stock"], repetitions=1, seed=11, code_version="v1"
    )
    r1 = tmp_path / "attempt1"
    run_campaign(r1, schedule=s1, policy=policy, runner=DeterministicFixtureRunner())

    con = sqlite3.connect(str(r1 / "budget.sqlite"))
    before_checked = con.execute(
        "SELECT request_id, checked_at FROM reconciliations ORDER BY request_id"
    ).fetchall()
    con.close()

    time.sleep(0.02)
    records = collect_failure_inclusive_records(study_id="ro-check", roots=[r1], policy=policy)
    assert len(records) == 2

    con = sqlite3.connect(str(r1 / "budget.sqlite"))
    after_checked = con.execute(
        "SELECT request_id, checked_at FROM reconciliations ORDER BY request_id"
    ).fetchall()
    con.close()
    assert after_checked == before_checked

    # Mismatched schedule_sha256 across roots must fail closed.
    s_other = build_sealed_schedule(
        tasks=["t1", "t3"], harnesses=["stock"], repetitions=1, seed=11, code_version="v2"
    )
    r_other = tmp_path / "other"
    run_campaign(r_other, schedule=s_other, policy=policy, runner=DeterministicFixtureRunner())
    with pytest.raises(ScheduleMismatchError):
        collect_failure_inclusive_records(
            study_id="mismatch-check", roots=[r1, r_other], policy=policy
        )


def test_worker_pool_handles_runner_exception_and_records_budget_duration(tmp_path: Path) -> None:
    class _ExplodingRunner:
        def run_cell(
            self,
            *,
            cell: CellSpec,
            attempt: int,
            cell_id: str,
            ledger: BudgetLedger,
        ) -> CellRunOutcome:
            raise RuntimeError("boom")

    policy = BudgetPolicy(limit_micro=50_000_000, budget_guard_micro=5_000_000, request_limit=100)
    sched = build_sealed_schedule(
        tasks=[f"t{i}" for i in range(6)],
        harnesses=["h1"],
        repetitions=1,
        seed=5,
        code_version="v1",
    )
    root = tmp_path / "explode"
    res = run_campaign(
        root,
        schedule=sched,
        policy=policy,
        runner=_ExplodingRunner(),
        infra_streak_limit=3,
        max_attempts=1,
        max_workers=4,
    )
    assert res.stop_reason == "infra_streak"
    assert res.infra_invalid_count >= 3
    attempts = AttemptStore.read_attempts_readonly(root / "dispatch.sqlite", sched)
    assert all(a.status == "infra_invalid" for a in attempts)
    assert all(a.reason == "runner_exception:RuntimeError" for a in attempts)

    class _SlowBudgetExhaustedRunner:
        def run_cell(
            self,
            *,
            cell: CellSpec,
            attempt: int,
            cell_id: str,
            ledger: BudgetLedger,
        ) -> CellRunOutcome:
            time.sleep(0.02)
            raise BudgetExhaustedError("mid-cell limit reached")

    root_b = tmp_path / "budget-dur"
    res_b = run_campaign(
        root_b,
        schedule=sched,
        policy=policy,
        runner=_SlowBudgetExhaustedRunner(),
        max_attempts=1,
    )
    assert res_b.stop_reason == "budget_guard"
    b_attempts = AttemptStore.read_attempts_readonly(root_b / "dispatch.sqlite", sched)
    assert len(b_attempts) == 1
    assert b_attempts[0].duration_sec > 0.0


def test_carry_failure_leaves_zero_carried_attempts_in_dest(tmp_path: Path) -> None:
    """If ledger carry fails closed, destination dispatch.sqlite must have 0 carried attempts."""
    big_policy = BudgetPolicy(
        limit_micro=50_000_000, budget_guard_micro=5_000_000, request_limit=100
    )
    s1 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=19, code_version="v1"
    )
    src = tmp_path / "src"
    run_campaign(src, schedule=s1, policy=big_policy, runner=DeterministicFixtureRunner())

    s2 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=19, code_version="v2"
    )
    tiny_policy = BudgetPolicy(limit_micro=100, budget_guard_micro=0, request_limit=100)
    dst = tmp_path / "dst"
    with pytest.raises(BudgetExhaustedError):
        carry_campaign(source_root=src, dest_root=dst, dest_schedule=s2, policy=tiny_policy)

    assert AttemptStore.read_attempts_readonly(dst / "dispatch.sqlite", s2) == []
    assert BudgetLedger(dst / "budget.sqlite", tiny_policy).snapshot().request_count == 0


def test_single_writer_lock_blocks_concurrent_run_on_same_root(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()

    class _BlockingRunner:
        def run_cell(
            self,
            *,
            cell: CellSpec,
            attempt: int,
            cell_id: str,
            ledger: BudgetLedger,
        ) -> CellRunOutcome:
            entered.set()
            release.wait(timeout=5.0)
            return CellRunOutcome(status="scored", reward=1.0, duration_sec=0.1, reason="completed")

    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=50)
    sched = build_sealed_schedule(
        tasks=["t1"], harnesses=["h1"], repetitions=1, seed=21, code_version="v1"
    )
    root = tmp_path / "locked-root"
    res_box: list[object] = []

    def _first() -> None:
        res_box.append(run_campaign(root, schedule=sched, policy=policy, runner=_BlockingRunner()))

    t = threading.Thread(target=_first)
    t.start()
    assert entered.wait(timeout=5.0)
    try:
        with pytest.raises(CampaignLockError):
            run_campaign(root, schedule=sched, policy=policy, runner=DeterministicFixtureRunner())
    finally:
        release.set()
        t.join(timeout=5.0)

    assert len(res_box) == 1
    assert (
        AttemptStore.read_attempts_readonly(root / "dispatch.sqlite", sched)[0].status == "scored"
    )


def test_runner_exception_fences_open_reservation_and_sets_incomplete(tmp_path: Path) -> None:
    class _ReserveThenCrashRunner:
        def run_cell(
            self,
            *,
            cell: CellSpec,
            attempt: int,
            cell_id: str,
            ledger: BudgetLedger,
        ) -> CellRunOutcome:
            ledger.reserve(request_id=f"{cell_id}-r0", cell_id=cell_id, wire_sha256="w0")
            raise RuntimeError("mid-call crash")

    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=50)
    sched = build_sealed_schedule(
        tasks=["t1"], harnesses=["h1"], repetitions=1, seed=23, code_version="v1"
    )
    root = tmp_path / "reserve-crash"
    res = run_campaign(
        root,
        schedule=sched,
        policy=policy,
        runner=_ReserveThenCrashRunner(),
        max_attempts=1,
        infra_streak_limit=10,
    )
    assert res.stop_reason == "incomplete"
    snap = BudgetLedger(root / "budget.sqlite", policy).snapshot()
    assert snap.reserved_count == 0
    assert snap.fenced_count == 1


def test_readonly_0555_archived_root_collects_cleanly(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=50)
    sched = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=29, code_version="v1"
    )
    archived = tmp_path / "archived"
    run_campaign(archived, schedule=sched, policy=policy, runner=DeterministicFixtureRunner())

    # Protect archived directory and files as strictly read-only (0555 / 0444).
    all_paths = [archived, *sorted(archived.rglob("*"))]
    try:
        for p in reversed(all_paths):
            os.chmod(p, 0o444 if p.is_file() else 0o555)
        records = collect_failure_inclusive_records(
            study_id="ro-0555", roots=[archived], policy=policy
        )
        assert len(records) == 2
        assert all(r.is_final_scored for r in records)
    finally:
        for p in all_paths:
            os.chmod(p, 0o644 if p.is_file() else 0o755)


def test_carry_rejects_active_source_writer_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import subprocess
    import sys

    from harness_bench.cli.main import main as cli_main
    from harness_bench.dispatch import CampaignLockError

    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=50)
    sched_v1 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=31, code_version="v1"
    )
    sched_v2 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=31, code_version="v2"
    )
    src = tmp_path / "src-active"
    dst = tmp_path / "dst-carry"
    seal_v2_path = tmp_path / "seal_v2.json"
    sched_v2.save(seal_v2_path)
    run_campaign(src, schedule=sched_v1, policy=policy, runner=DeterministicFixtureRunner())

    # Hold an exclusive flock on source/.lock from a separate process to simulate an active writer.
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import fcntl, sys; "
                "f = open(sys.argv[1], 'a+'); "
                "fcntl.flock(f.fileno(), fcntl.LOCK_EX); "
                "print('LOCKED', flush=True); "
                "sys.stdin.readline()"
            ),
            str(src / ".lock"),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "LOCKED"

        with pytest.raises(CampaignLockError, match="Source campaign root"):
            carry_campaign(
                source_root=src,
                dest_root=dst,
                dest_schedule=sched_v2,
                policy=policy,
            )
        assert not (dst / "dispatch.sqlite").exists()

        # CLI must return clean exit code 2 (no raw traceback) when lock is held.
        rc = cli_main(
            [
                "carry",
                "--source-root",
                str(src),
                "--dest-root",
                str(dst),
                "--dest-seal",
                str(seal_v2_path),
            ]
        )
        assert rc == 2
        err = capsys.readouterr().err
        assert "currently locked" in err
    finally:
        if holder.stdin is not None:
            holder.stdin.write("\n")
            holder.stdin.flush()
        holder.wait(timeout=5)


def test_carry_succeeds_from_readonly_0555_archived_source(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=50)
    sched_v1 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=37, code_version="v1"
    )
    sched_v2 = build_sealed_schedule(
        tasks=["t1", "t2"], harnesses=["h1"], repetitions=1, seed=37, code_version="v2"
    )
    src = tmp_path / "src-ro"
    dst = tmp_path / "dst-ro"
    run_campaign(src, schedule=sched_v1, policy=policy, runner=DeterministicFixtureRunner())

    all_paths = [src, *sorted(src.rglob("*"))]
    try:
        for p in reversed(all_paths):
            os.chmod(p, 0o444 if p.is_file() else 0o555)
        rep = carry_campaign(
            source_root=src,
            dest_root=dst,
            dest_schedule=sched_v2,
            policy=policy,
        )
        assert rep.carried_scored == 2
    finally:
        for p in all_paths:
            os.chmod(p, 0o644 if p.is_file() else 0o755)


def test_collect_orders_same_basename_roots_by_chronological_position(tmp_path: Path) -> None:
    """Roots sharing a basename under different parents must keep their given order."""
    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=50)
    sched_v1 = build_sealed_schedule(
        tasks=["t1"], harnesses=["h1"], repetitions=2, seed=7, code_version="v1"
    )
    sched_v4 = build_sealed_schedule(
        tasks=["t1"], harnesses=["h1"], repetitions=2, seed=7, code_version="v4"
    )
    # Precondition: the later root's cell_ids sort lexicographically first, so a
    # basename-keyed root order (which collapses both roots) would misorder records.
    assert sched_v4.seal_sha256[:8] < sched_v1.seal_sha256[:8]

    first = tmp_path / "archive-2026-11" / "campaign"
    second = tmp_path / "archive-2026-12" / "campaign"
    res1 = run_campaign(
        first,
        schedule=sched_v1,
        policy=policy,
        runner=DeterministicFixtureRunner(reject_repetition_gt=1),
        infra_streak_limit=10,
        max_attempts=1,
    )
    assert res1.infra_invalid_count == 1
    carry_campaign(source_root=first, dest_root=second, dest_schedule=sched_v4, policy=policy)
    res2 = run_campaign(
        second, schedule=sched_v4, policy=policy, runner=DeterministicFixtureRunner()
    )
    assert res2.stop_reason == "completed"

    records = collect_failure_inclusive_records(
        study_id="same-basename", roots=[first, second], policy=policy
    )
    assert {r.root for r in records} == {"campaign"}
    invalid_idx = next(r.schedule_index for r in records if r.status == "infra_invalid")
    same_cell = [r for r in records if r.schedule_index == invalid_idx]
    assert [r.status for r in same_cell] == ["infra_invalid", "scored"]
    assert same_cell[0].cell_id.startswith(sched_v1.seal_sha256[:8])
    assert same_cell[1].cell_id.startswith(sched_v4.seal_sha256[:8])
