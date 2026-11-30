"""Unit, thread-concurrency, and multiprocess tests for the SQLite budget ledger."""

from __future__ import annotations

import concurrent.futures
import multiprocessing
import sqlite3
from pathlib import Path

import pytest

from harness_bench.domain import BudgetPolicy, PricingTier, TokenUsage
from harness_bench.ledger import (
    BudgetExhaustedError,
    BudgetLedger,
    DuplicateRequestError,
    InvalidStateTransitionError,
    LedgerConflictError,
    MalformedUsageFencedError,
    PolicyMismatchError,
)


def _mp_reserve_worker(args: tuple[str, int, int, int]) -> bool:
    db_str, idx, limit_micro, guard_micro = args
    policy = BudgetPolicy(
        limit_micro=limit_micro,
        budget_guard_micro=guard_micro,
        request_limit=100,
    )
    ledger = BudgetLedger(Path(db_str), policy)
    try:
        ledger.reserve(
            request_id=f"mp-req-{idx}",
            cell_id=f"mp-cell-{idx % 4}",
            wire_sha256=f"mp-sha-{idx}",
            reservation_micro=1_000_000,
            allow_under_reservation=True,
        )
        return True
    except BudgetExhaustedError:
        return False


def test_pricing_worst_case_reservation_and_long_context() -> None:
    pricing = PricingTier()
    assert pricing.worst_case_reservation_micro() == 3_585_000

    standard_usage = TokenUsage(
        input_uncached=10_000,
        cache_read=90_000,
        cache_write=5_000,
        output=2_000,
    )
    assert pricing.compute_cost_micro(standard_usage) == 30_750

    long_usage = TokenUsage(
        input_uncached=100_000,
        cache_read=200_000,
        cache_write=0,
        output=1_000,
    )
    assert pricing.compute_cost_micro(long_usage) == 227_500


def test_reserve_settle_reconcile_and_budget_guard(tmp_path: Path) -> None:
    policy = BudgetPolicy(
        limit_micro=10_000_000,
        budget_guard_micro=2_000_000,
        request_limit=10,
    )
    ledger = BudgetLedger(tmp_path / "budget.sqlite", policy)

    r1 = ledger.reserve(request_id="req-1", cell_id="cell-a", wire_sha256="aaa")
    assert r1.state == "reserved"
    assert r1.reserved_micro == 3_585_000

    ledger.reserve(request_id="req-2", cell_id="cell-a", wire_sha256="bbb")

    with pytest.raises(BudgetExhaustedError):
        ledger.reserve(request_id="req-3", cell_id="cell-a", wire_sha256="ccc")

    settled = ledger.settle(
        request_id="req-1",
        raw_usage={
            "input_tokens": 105_000,
            "output_tokens": 2_000,
            "total_tokens": 107_000,
            "input_tokens_details": {"cached_tokens": 90_000, "cache_write_tokens": 5_000},
            "output_tokens_details": {"reasoning_tokens": 500},
        },
    )
    assert settled.state == "settled"
    assert settled.cost_micro == 30_750

    with pytest.raises(InvalidStateTransitionError):
        ledger.settle(
            request_id="req-1",
            raw_usage={"input_tokens": 10, "output_tokens": 1},
        )

    ledger.reserve(request_id="req-3", cell_id="cell-a", wire_sha256="ccc")
    fenced = ledger.fence(request_id="req-2", reason="truncated_stream")
    assert fenced.state == "fenced"
    assert fenced.fence_reason == "truncated_stream"

    assert ledger.fence_all_reserved(reason="crash_recovery") == 1

    snap = ledger.snapshot()
    assert snap.settled_count == 1
    assert snap.fenced_count == 2
    assert snap.reserved_count == 0
    assert snap.settled_micro == 30_750
    assert snap.fenced_micro == 7_170_000
    assert snap.committed_micro == 7_200_750
    assert snap.committed_micro <= snap.admissible_limit_micro

    matches, mismatches = ledger.reconcile_all()
    assert (matches, mismatches) == (1, 0)


def test_malformed_and_overrun_usage_fence_without_undercounting(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=10_000_000, budget_guard_micro=1_000_000, request_limit=10)
    ledger = BudgetLedger(tmp_path / "budget.sqlite", policy)
    ledger.reserve(request_id="req-bad", cell_id="cell-1", wire_sha256="abc")

    with pytest.raises(MalformedUsageFencedError):
        ledger.settle(
            request_id="req-bad",
            raw_usage={"input_tokens": 100, "output_tokens": 50, "total_tokens": 999},
        )

    row = ledger.get_request("req-bad")
    assert row is not None and row.state == "fenced"

    # Undersized custom reservation is rejected by default unless explicitly opted in.
    with pytest.raises(ValueError, match="worst_case_reservation_micro"):
        ledger.reserve(
            request_id="req-under-blocked",
            cell_id="cell-2",
            wire_sha256="def",
            reservation_micro=100,
        )

    # Explicit opt-in overrun: must fence at actual cost_micro, never undercount, and preserve tokens.
    ledger.reserve(
        request_id="req-overrun",
        cell_id="cell-2",
        wire_sha256="def",
        reservation_micro=100,
        allow_under_reservation=True,
    )
    with pytest.raises(MalformedUsageFencedError):
        ledger.settle(
            request_id="req-overrun",
            raw_usage={"input_tokens": 10_000, "output_tokens": 100},
        )
    over_row = ledger.get_request("req-overrun")
    assert over_row is not None
    assert over_row.state == "fenced"
    assert over_row.reserved_micro == 10_500
    assert over_row.cost_micro == 10_500
    totals = ledger.cell_totals("cell-2")
    assert totals["input_uncached_tokens"] == 10_000
    assert totals["output_tokens"] == 100


def test_policy_mismatch_duplicate_and_carry_conflict(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    p1 = BudgetPolicy(limit_micro=10_000_000, budget_guard_micro=1_000_000, request_limit=10)
    p2 = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=1_000_000, request_limit=10)
    l1 = BudgetLedger(db, p1)
    l1.reserve(request_id="dup", cell_id="c1", wire_sha256="x")
    l1.settle(request_id="dup", raw_usage={"input_tokens": 100, "output_tokens": 10})

    with pytest.raises(DuplicateRequestError):
        l1.reserve(request_id="dup", cell_id="c1", wire_sha256="x")

    with pytest.raises(PolicyMismatchError):
        BudgetLedger(db, p2)

    # Destination with conflicting payload for same request_id must fail closed on carry.
    l2 = BudgetLedger(tmp_path / "dest.sqlite", p1)
    l2.reserve(request_id="dup", cell_id="c1", wire_sha256="DIFFERENT")
    l2.settle(request_id="dup", raw_usage={"input_tokens": 200, "output_tokens": 10})
    with pytest.raises(LedgerConflictError):
        l2.carry_spend_from(l1)


def test_reconciliation_detects_tampered_cost(tmp_path: Path) -> None:
    db = tmp_path / "budget.sqlite"
    policy = BudgetPolicy(limit_micro=10_000_000, budget_guard_micro=1_000_000, request_limit=10)
    ledger = BudgetLedger(db, policy)
    ledger.reserve(request_id="r1", cell_id="c1", wire_sha256="x")
    ledger.settle(request_id="r1", raw_usage={"input_tokens": 1000, "output_tokens": 100})

    con = sqlite3.connect(str(db))
    con.execute("UPDATE requests SET cost_micro = 1 WHERE id = 'r1'")
    con.commit()
    con.close()

    matches, mismatches = ledger.reconcile_all()
    assert (matches, mismatches) == (0, 1)


def test_thread_concurrent_reservations_respect_limit(tmp_path: Path) -> None:
    db = tmp_path / "concurrent.sqlite"
    policy = BudgetPolicy(limit_micro=10_000_000, budget_guard_micro=1_000_000, request_limit=100)
    ledger = BudgetLedger(db, policy)

    def attempt_reserve(idx: int) -> bool:
        try:
            ledger.reserve(
                request_id=f"req-{idx}",
                cell_id=f"cell-{idx % 4}",
                wire_sha256=f"sha-{idx}",
                reservation_micro=1_000_000,
                allow_under_reservation=True,
            )
            return True
        except BudgetExhaustedError:
            return False

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(attempt_reserve, range(24)))

    assert sum(results) == 9
    snap = ledger.snapshot()
    assert snap.reserved_count == 9
    assert snap.committed_micro == 9_000_000


def test_multiprocess_concurrent_reservations_respect_limit(tmp_path: Path) -> None:
    db = tmp_path / "mp_concurrent.sqlite"
    limit_micro = 7_000_000
    guard_micro = 1_000_000  # 6_000_000 admissible -> at most 6 reservations of 1_000_000
    policy = BudgetPolicy(
        limit_micro=limit_micro, budget_guard_micro=guard_micro, request_limit=100
    )
    ledger = BudgetLedger(db, policy)

    ctx = multiprocessing.get_context("spawn")
    work = [(str(db), i, limit_micro, guard_micro) for i in range(12)]
    with ctx.Pool(processes=4) as pool:
        results = pool.map(_mp_reserve_worker, work)

    assert sum(results) == 6
    snap = ledger.snapshot()
    assert snap.reserved_count == 6
    assert snap.committed_micro == 6_000_000
    assert snap.committed_micro <= snap.admissible_limit_micro


def test_carry_spend_fences_orphaned_reserved_without_mutating_source(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=1_000_000, request_limit=20)
    src = BudgetLedger(tmp_path / "src.sqlite", policy)
    src.reserve(request_id="orphaned-1", cell_id="c1", wire_sha256="w1")
    src_before = src.snapshot()
    assert src_before.reserved_count == 1
    assert src_before.committed_micro == 3_585_000

    dst = BudgetLedger(tmp_path / "dst.sqlite", policy)
    copied = dst.carry_spend_from(src)
    assert copied == 1

    dst_snap = dst.snapshot()
    assert dst_snap.fenced_count == 1
    assert dst_snap.committed_micro == 3_585_000
    carried_row = dst.get_request("orphaned-1")
    assert carried_row is not None
    assert carried_row.state == "fenced"
    assert carried_row.fence_reason == "crash_recovery_on_carry"

    # Archived source database must stay untouched.
    src_row = src.get_request("orphaned-1")
    assert src_row is not None
    assert src_row.state == "reserved"


def test_carry_spend_rejects_conflicting_reconciliation_verdict(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=1_000_000, request_limit=20)
    src = BudgetLedger(tmp_path / "src.sqlite", policy)
    src.reserve(request_id="r1", cell_id="c1", wire_sha256="w1")
    src.settle(request_id="r1", raw_usage={"input_tokens": 1000, "output_tokens": 100})
    src.reconcile_all()

    dst = BudgetLedger(tmp_path / "dst.sqlite", policy)
    dst.carry_spend_from(src)

    # Tamper reconciliation verdict in destination, then re-carry -> must fail closed.
    con = sqlite3.connect(str(dst.db_path))
    con.execute("UPDATE reconciliations SET verdict = 'mismatch' WHERE request_id = 'r1'")
    con.commit()
    con.close()

    with pytest.raises(LedgerConflictError):
        dst.carry_spend_from(src)


def test_concurrent_first_time_ledger_initialization(tmp_path: Path) -> None:
    policy = BudgetPolicy(limit_micro=20_000_000, budget_guard_micro=1_000_000, request_limit=20)
    for round_idx in range(5):
        db = tmp_path / f"fresh-{round_idx}.sqlite"

        def _open(_i: int, target: Path = db) -> int:
            return BudgetLedger(target, policy).snapshot().request_count

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            counts = list(pool.map(_open, range(6)))
        assert counts == [0] * 6
