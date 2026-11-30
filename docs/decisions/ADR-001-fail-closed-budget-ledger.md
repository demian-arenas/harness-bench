# ADR-001: Transactional Micro-USD Budget Ledger with Fencing

## Status
Accepted

## Context
Multi-hour coding-agent evaluations issue tens of thousands of LLM requests across concurrent workers. Post-hoc log parsing breaks down in two ways:
1. **Concurrent overspend:** Parallel workers can dispatch requests simultaneously before prior responses settle, exceeding hard spend caps.
2. **Unreceipted or malformed streams:** Truncated responses, worker crashes, or contradictory usage payloads silently vanish if only successful receipts are summed.

## Decision
Implement a SQLite WAL budget ledger (`src/harness_bench/ledger/store.py`) using integer micro-USD (`1 USD = 1,000,000 micro-USD`) with `PRAGMA busy_timeout` configured before `WAL` and `BEGIN IMMEDIATE` serialization:
1. **Pre-request reservation:** Before forwarding, reserve `pricing.worst_case_reservation_micro()` (`$3.585` for the default GPT-6.1 Terra rate card) and reject admission if `settled + fenced + active_reserved + reservation + budget_guard > limit_micro` or `request_count >= request_limit`.
2. **Authoritative settlement & overrun protection:** Settle valid payloads with 64-digit `Decimal` ceiling arithmetic across `input_uncached`, `cache_read`, `cache_write`, and `output` tokens (plus long-context tiers). If an undersized custom reservation is ever exceeded by actual cost, record `max(reserved_micro, cost_micro)` on fence so spend is never undercounted.
3. **Fencing on missing/malformed evidence:** Truncated streams, HTTP failures, crash recovery (`fence_all_reserved`), and malformed payloads transition `reserved -> fenced`, retaining their reservation as committed exposure.
4. **Global spend carry:** `carry_spend_from()` carries **all** terminal rows (`settled` and `fenced`, including `infra_invalid` and invalidated cells) into a resealed campaign's ledger and fails on conflicting request payloads.
5. **Rate-card replay check:** `reconcile_all()` replays an explicit `PricingTier` over stored token counts to detect ledger tampering or rate-card drift (note: this is an internal integrity check, not an external billing API query).

## Consequences
- **Positive:** Spend caps hold under both multithreaded and multiprocess contention and across campaign reseals (verified via Hypothesis `RuleBasedStateMachine` and `multiprocessing` tests).
- **Trade-off:** Worst-case reservations are ~660× typical per-request spend. In Study A, 33 fenced requests held `$118.31` alongside `$156.34` settled spend and tripped `budget_guard` 9 cells early (`1,011/1,020`); in Study B, 91 fenced requests held `$326.24` alongside `$180.57` settled spend. A future optimization is dynamic payload-bounded reservation based on actual prompt length and `max_output_tokens`.
