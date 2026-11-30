"""Offline deterministic fixture runner for CI tests and zero-cost demos."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass

from harness_bench.dispatch import CellRunOutcome
from harness_bench.domain import CellSpec
from harness_bench.ledger import BudgetLedger


@dataclass(frozen=True, slots=True)
class HarnessProfile:
    """Synthetic harness behavioral parameters for offline fixture runs."""

    pass_prob_delta: float = 0.0
    turns_min: int = 4
    turns_max: int = 8
    input_tokens_per_turn: int = 38_000
    cache_read_fraction: float = 0.96
    output_tokens_per_turn: int = 450
    duration_multiplier: float = 1.0


DEFAULT_HARNESS_PROFILES: dict[str, HarnessProfile] = {
    "stock": HarnessProfile(
        pass_prob_delta=0.0,
        turns_min=4,
        turns_max=7,
        input_tokens_per_turn=36_000,
        cache_read_fraction=0.960,
        output_tokens_per_turn=420,
        duration_multiplier=1.00,
    ),
    "config-v2": HarnessProfile(
        pass_prob_delta=-0.02,
        turns_min=5,
        turns_max=8,
        input_tokens_per_turn=41_000,
        cache_read_fraction=0.964,
        output_tokens_per_turn=460,
        duration_multiplier=1.09,
    ),
    "wrapper-acp": HarnessProfile(
        pass_prob_delta=-0.03,
        turns_min=6,
        turns_max=9,
        input_tokens_per_turn=48_000,
        cache_read_fraction=0.969,
        output_tokens_per_turn=510,
        duration_multiplier=1.13,
    ),
}


class DeterministicFixtureRunner:
    """Offline zero-cost harness simulator supporting bug injection and stream fencing."""

    def __init__(
        self,
        *,
        profiles: dict[str, HarnessProfile] | None = None,
        reject_repetition_gt: int | None = None,
        fence_on_cell: tuple[str, int] | None = None,
        seed_salt: int = 1337,
    ) -> None:
        self._profiles = profiles or DEFAULT_HARNESS_PROFILES
        self._reject_repetition_gt = reject_repetition_gt
        self._fence_on_cell = fence_on_cell
        self._seed_salt = seed_salt

    def run_cell(
        self,
        *,
        cell: CellSpec,
        attempt: int,
        cell_id: str,
        ledger: BudgetLedger,
    ) -> CellRunOutcome:
        if self._reject_repetition_gt is not None and cell.repetition > self._reject_repetition_gt:
            return CellRunOutcome(
                status="infra_invalid",
                reward=None,
                duration_sec=1.5,
                reason="no_trial_result",
            )

        profile = self._profiles.get(cell.harness, HarnessProfile())
        digest = hashlib.sha256(
            f"{self._seed_salt}:{cell.task_id}:{cell.harness}:{cell.repetition}:{attempt}".encode()
        ).hexdigest()
        rng = random.Random(int(digest[:16], 16))

        task_digest = hashlib.sha256(f"{self._seed_salt}:{cell.task_id}".encode()).hexdigest()
        task_base_prob = 0.25 + 0.55 * (int(task_digest[:8], 16) / 0xFFFFFFFF)
        task_base_duration = 180.0 + 360.0 * (int(task_digest[8:16], 16) / 0xFFFFFFFF)

        turns = rng.randint(profile.turns_min, profile.turns_max)
        for turn_idx in range(turns):
            req_id = f"{cell_id}-t{turn_idx:02d}"
            wire_sha = hashlib.sha256(req_id.encode()).hexdigest()
            ledger.reserve(request_id=req_id, cell_id=cell_id, wire_sha256=wire_sha)

            if (
                self._fence_on_cell is not None
                and (cell.task_id, cell.repetition) == self._fence_on_cell
                and turn_idx == turns - 1
            ):
                ledger.fence(request_id=req_id, reason="settlement_unavailable")
                continue

            inp = int(profile.input_tokens_per_turn * rng.uniform(0.85, 1.15))
            cached = int(
                inp * min(0.99, max(0.0, profile.cache_read_fraction + rng.uniform(-0.01, 0.01)))
            )
            cache_write = min(inp - cached, int(inp * 0.01))
            out = int(profile.output_tokens_per_turn * rng.uniform(0.8, 1.25))
            ledger.settle(
                request_id=req_id,
                raw_usage={
                    "input_tokens": inp,
                    "output_tokens": out,
                    "total_tokens": inp + out,
                    "input_tokens_details": {
                        "cached_tokens": cached,
                        "cache_write_tokens": cache_write,
                    },
                    "output_tokens_details": {"reasoning_tokens": out // 2},
                },
            )

        p_pass = min(0.95, max(0.05, task_base_prob + profile.pass_prob_delta))
        reward = 1.0 if rng.random() < p_pass else 0.0
        duration = round(
            task_base_duration * profile.duration_multiplier * rng.uniform(0.85, 1.15), 2
        )
        return CellRunOutcome(
            status="scored",
            reward=reward,
            duration_sec=duration,
            reason="completed",
        )
