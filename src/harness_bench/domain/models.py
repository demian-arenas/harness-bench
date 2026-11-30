"""Frozen Pydantic v2 domain models for harness-bench."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from decimal import ROUND_CEILING, Decimal, localcontext
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .hashing import sha256_canonical

RequestState = Literal["reserved", "settled", "fenced"]
ReconciliationVerdict = Literal["match", "mismatch"]
AttemptStatus = Literal["started", "scored", "infra_invalid"]


def _require_nonneg_int(name: str, value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"Invalid non-negative integer for {name}: {value!r}")
    return value


class PricingTier(BaseModel):
    """Explicit API-equivalent per-token rate card in micro-USD per token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = "gpt-6.1-terra-api-equivalent-2026-11"
    input_micro_per_token: Decimal = Field(default=Decimal("1"), ge=Decimal("0"))
    cache_read_micro_per_token: Decimal = Field(default=Decimal("0.05"), ge=Decimal("0"))
    cache_write_micro_per_token: Decimal = Field(default=Decimal("1.25"), ge=Decimal("0"))
    output_micro_per_token: Decimal = Field(default=Decimal("5"), ge=Decimal("0"))
    long_context_threshold: int = Field(default=272_000, ge=0)
    long_context_input_multiplier: Decimal = Field(default=Decimal("2"), ge=Decimal("1"))
    long_context_output_multiplier: Decimal = Field(default=Decimal("1.5"), ge=Decimal("1"))
    max_input_tokens: int = Field(default=1_050_000, gt=0)
    max_output_tokens: int = Field(default=128_000, gt=0)

    @classmethod
    def from_toml(cls, path: Path) -> PricingTier:
        """Load a validated PricingTier directly from a rate-card TOML file."""
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        rates = raw["rates_micro_per_token"]
        long_ctx = raw["long_context"]
        bounds = raw["bounds"]
        tier = cls(
            name=str(raw["rate_card"]["name"]),
            input_micro_per_token=Decimal(str(rates["input"])),
            cache_read_micro_per_token=Decimal(str(rates["cache_read"])),
            cache_write_micro_per_token=Decimal(str(rates["cache_write"])),
            output_micro_per_token=Decimal(str(rates["output"])),
            long_context_threshold=int(long_ctx["input_tokens_over"]),
            long_context_input_multiplier=Decimal(str(long_ctx["input_multiplier"])),
            long_context_output_multiplier=Decimal(str(long_ctx["output_multiplier"])),
            max_input_tokens=int(bounds["max_input_tokens"]),
            max_output_tokens=int(bounds["max_output_tokens"]),
        )
        expected_worst = bounds.get("worst_case_reservation_micro")
        if expected_worst is not None and tier.worst_case_reservation_micro() != int(
            expected_worst
        ):
            raise ValueError(
                f"TOML worst_case_reservation_micro ({expected_worst}) != "
                f"computed ({tier.worst_case_reservation_micro()})"
            )
        return tier

    def worst_case_reservation_micro(self) -> int:
        """Conservative worst-case micro-USD cost for one request at max bounds."""
        worst_input_rate = max(
            self.input_micro_per_token,
            self.cache_read_micro_per_token,
            self.cache_write_micro_per_token,
        )
        with localcontext() as ctx:
            ctx.prec = 64
            total = (
                Decimal(self.max_input_tokens)
                * worst_input_rate
                * self.long_context_input_multiplier
                + Decimal(self.max_output_tokens)
                * self.output_micro_per_token
                * self.long_context_output_multiplier
            )
            return int(total.to_integral_value(rounding=ROUND_CEILING))

    def compute_cost_micro(self, usage: TokenUsage) -> int:
        """Compute exact ceiling micro-USD cost from validated token counts."""
        if usage.input_total > self.max_input_tokens:
            raise ValueError(
                f"input_total ({usage.input_total}) exceeds max_input_tokens ({self.max_input_tokens})"
            )
        if usage.output > self.max_output_tokens:
            raise ValueError(
                f"output ({usage.output}) exceeds max_output_tokens ({self.max_output_tokens})"
            )
        is_long = usage.input_total > self.long_context_threshold
        with localcontext() as ctx:
            ctx.prec = 64
            input_cost = (
                Decimal(usage.input_uncached) * self.input_micro_per_token
                + Decimal(usage.cache_read) * self.cache_read_micro_per_token
                + Decimal(usage.cache_write) * self.cache_write_micro_per_token
            )
            if is_long:
                input_cost *= self.long_context_input_multiplier
            output_cost = Decimal(usage.output) * self.output_micro_per_token
            if is_long:
                output_cost *= self.long_context_output_multiplier
            return int((input_cost + output_cost).to_integral_value(rounding=ROUND_CEILING))


class TokenUsage(BaseModel):
    """Provider-authoritative token accounting separated by billing category."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_uncached: int = Field(ge=0)
    cache_read: int = Field(ge=0)
    cache_write: int = Field(ge=0)
    output: int = Field(ge=0)
    reasoning: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_reasoning_bound(self) -> TokenUsage:
        if self.reasoning > self.output:
            raise ValueError(f"reasoning ({self.reasoning}) cannot exceed output ({self.output})")
        return self

    @property
    def input_total(self) -> int:
        return self.input_uncached + self.cache_read + self.cache_write

    @property
    def total_tokens(self) -> int:
        return self.input_total + self.output

    @property
    def cache_read_ratio(self) -> float:
        if self.input_total == 0:
            return 0.0
        return self.cache_read / self.input_total

    @classmethod
    def from_provider_payload(
        cls,
        raw: Mapping[str, object],
        pricing: PricingTier,
    ) -> TokenUsage:
        """Validate a provider terminal usage payload (Responses or Chat Completions)."""
        if not isinstance(raw, Mapping):
            raise ValueError("Provider usage payload must be a mapping")

        input_raw = raw.get("input_tokens")
        if input_raw is None and "prompt_tokens" in raw:
            input_raw = raw.get("prompt_tokens")
        output_raw = raw.get("output_tokens")
        if output_raw is None and "completion_tokens" in raw:
            output_raw = raw.get("completion_tokens")

        input_details = raw.get("input_tokens_details") or raw.get("prompt_tokens_details") or {}
        output_details = (
            raw.get("output_tokens_details") or raw.get("completion_tokens_details") or {}
        )
        if not isinstance(input_details, Mapping) or not isinstance(output_details, Mapping):
            raise ValueError("Token detail fields must be mappings")

        input_tokens = _require_nonneg_int("input_tokens", input_raw)
        output_tokens = _require_nonneg_int("output_tokens", output_raw)
        cached = _require_nonneg_int("cached_tokens", input_details.get("cached_tokens", 0))
        cache_write = _require_nonneg_int(
            "cache_write_tokens", input_details.get("cache_write_tokens", 0)
        )
        reasoning = _require_nonneg_int(
            "reasoning_tokens", output_details.get("reasoning_tokens", 0)
        )

        if cached + cache_write > input_tokens:
            raise ValueError("cached_tokens + cache_write_tokens exceeds input_tokens")
        if reasoning > output_tokens:
            raise ValueError("reasoning_tokens exceeds output_tokens")
        if input_tokens > pricing.max_input_tokens:
            raise ValueError("input_tokens exceeds pricing.max_input_tokens")
        if output_tokens > pricing.max_output_tokens:
            raise ValueError("output_tokens exceeds pricing.max_output_tokens")

        total_tokens = raw.get("total_tokens")
        if total_tokens is not None and (
            type(total_tokens) is not int or total_tokens != input_tokens + output_tokens
        ):
            raise ValueError("Contradictory total_tokens in provider payload")

        return cls(
            input_uncached=input_tokens - cached - cache_write,
            cache_read=cached,
            cache_write=cache_write,
            output=output_tokens,
            reasoning=reasoning,
        )


class BudgetPolicy(BaseModel):
    """Spend policy bound by SHA-256 into the SQLite ledger."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    limit_micro: int = Field(gt=0)
    budget_guard_micro: int = Field(ge=0)
    request_limit: int = Field(gt=0)
    pricing: PricingTier = Field(default_factory=PricingTier)

    @model_validator(mode="after")
    def _validate_guard_within_limit(self) -> BudgetPolicy:
        if self.budget_guard_micro >= self.limit_micro:
            raise ValueError("budget_guard_micro must be strictly less than limit_micro")
        return self

    def policy_sha256(self) -> str:
        return sha256_canonical(self.model_dump(mode="json"))


class LedgerRequest(BaseModel):
    """Immutable view of a single budget-ledger request row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str
    cell_id: str
    wire_sha256: str
    reserved_micro: int = Field(ge=0)
    state: RequestState
    cost_micro: int | None = None
    usage: TokenUsage | None = None
    fence_reason: str | None = None
    created_at: float
    updated_at: float


class LedgerSnapshot(BaseModel):
    """Point-in-time transactional accounting summary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    limit_micro: int
    budget_guard_micro: int
    request_limit: int
    settled_micro: int
    fenced_micro: int
    active_reserved_micro: int
    request_count: int
    settled_count: int
    fenced_count: int
    reserved_count: int

    @property
    def committed_micro(self) -> int:
        return self.settled_micro + self.fenced_micro + self.active_reserved_micro

    @property
    def admissible_limit_micro(self) -> int:
        return self.limit_micro - self.budget_guard_micro

    @property
    def remaining_admissible_micro(self) -> int:
        return max(0, self.admissible_limit_micro - self.committed_micro)


class CellSpec(BaseModel):
    """One scheduled (task, harness, repetition) cell in a sealed campaign."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=0)
    task_id: str = Field(min_length=1)
    harness: str = Field(min_length=1)
    repetition: int = Field(ge=1)


class CellAttemptRecord(BaseModel):
    """Sanitized, cell-level empirical attempt record (failure-inclusive)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    study_id: str
    root: str
    cell_id: str
    schedule_index: int = Field(ge=0)
    task_id: str
    harness: str
    repetition: int = Field(ge=1)
    attempt: int = Field(ge=1)
    status: AttemptStatus
    is_final_scored: bool
    reward: float | None = Field(default=None, ge=0.0, le=1.0)
    duration_sec: float = Field(ge=0.0)
    requests_settled: int = Field(ge=0)
    requests_fenced: int = Field(ge=0)
    reconciled_match: int = Field(ge=0)
    reconciled_mismatch: int = Field(ge=0)
    input_uncached_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(ge=0)
    cache_write_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    settled_cost_micro: int = Field(ge=0)
    fenced_reserved_micro: int = Field(ge=0)
    reason: str = ""

    @property
    def input_total_tokens(self) -> int:
        return self.input_uncached_tokens + self.cache_read_tokens + self.cache_write_tokens
