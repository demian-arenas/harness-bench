"""Hypothesis stateful machine proving fail-closed budget ledger conservation."""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from harness_bench.domain import BudgetPolicy
from harness_bench.ledger import (
    BudgetExhaustedError,
    BudgetLedger,
    MalformedUsageFencedError,
)


class LedgerStateMachine(RuleBasedStateMachine):
    """Stateful model checking spend conservation and monotonic terminal states."""

    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory()
        self._policy = BudgetPolicy(
            limit_micro=30_000_000,
            budget_guard_micro=3_000_000,
            request_limit=20,
        )
        self._ledger = BudgetLedger(Path(self._tmp.name) / "budget.sqlite", self._policy)
        self._reserved: list[str] = []
        self._terminal: dict[str, tuple[str, int]] = {}
        self._seq = 0

    def teardown(self) -> None:
        self._tmp.cleanup()

    @rule(cell_idx=st.integers(min_value=0, max_value=5))
    def reserve(self, cell_idx: int) -> None:
        req_id = f"r-{self._seq}"
        self._seq += 1
        try:
            self._ledger.reserve(request_id=req_id, cell_id=f"c-{cell_idx}", wire_sha256=req_id)
        except BudgetExhaustedError:
            pass
        else:
            self._reserved.append(req_id)

    @precondition(lambda self: len(self._reserved) > 0)
    @rule(
        pick=st.integers(min_value=0, max_value=100),
        inp=st.integers(min_value=0, max_value=300_000),
        cached_frac=st.floats(min_value=0.0, max_value=1.0),
        out=st.integers(min_value=0, max_value=20_000),
    )
    def settle_valid(self, pick: int, inp: int, cached_frac: float, out: int) -> None:
        target = self._reserved.pop(pick % len(self._reserved))
        cached = int(inp * cached_frac)
        req = self._ledger.settle(
            request_id=target,
            raw_usage={
                "input_tokens": inp,
                "output_tokens": out,
                "input_tokens_details": {"cached_tokens": cached},
            },
        )
        assert req.state == "settled"
        assert req.cost_micro is not None
        self._terminal[target] = ("settled", req.cost_micro)

    @precondition(lambda self: len(self._reserved) > 0)
    @rule(pick=st.integers(min_value=0, max_value=100))
    def settle_malformed(self, pick: int) -> None:
        target = self._reserved.pop(pick % len(self._reserved))
        try:
            self._ledger.settle(
                request_id=target, raw_usage={"input_tokens": -5, "output_tokens": 1}
            )
        except MalformedUsageFencedError:
            row = self._ledger.get_request(target)
            assert row is not None and row.state == "fenced"
            self._terminal[target] = ("fenced", row.reserved_micro)
        else:
            raise AssertionError("Malformed usage must raise MalformedUsageFencedError")

    @precondition(lambda self: len(self._reserved) > 0)
    @rule(pick=st.integers(min_value=0, max_value=100))
    def fence_active(self, pick: int) -> None:
        target = self._reserved.pop(pick % len(self._reserved))
        row = self._ledger.fence(request_id=target, reason="truncated")
        self._terminal[target] = ("fenced", row.reserved_micro)

    @rule()
    def reconcile(self) -> None:
        matches, mismatches = self._ledger.reconcile_all()
        assert mismatches == 0
        assert matches == self._ledger.snapshot().settled_count

    @invariant()
    def check_conservation_and_immutability(self) -> None:
        snap = self._ledger.snapshot()
        assert snap.committed_micro <= snap.admissible_limit_micro
        assert snap.committed_micro <= snap.limit_micro
        assert snap.request_count <= snap.request_limit
        assert snap.settled_count + snap.fenced_count + snap.reserved_count == snap.request_count
        assert snap.reserved_count == len(self._reserved)

        for req_id, (state, micro) in self._terminal.items():
            row = self._ledger.get_request(req_id)
            assert row is not None and row.state == state
            assert (row.cost_micro if state == "settled" else row.reserved_micro) == micro


TestLedgerStateMachine = LedgerStateMachine.TestCase
TestLedgerStateMachine.settings = settings(max_examples=25, stateful_step_count=20, deadline=None)
