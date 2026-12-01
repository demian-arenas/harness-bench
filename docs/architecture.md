# Architecture — `harness-bench`

## System Overview

`harness-bench` separates evaluation control-plane accounting and scheduling from agent execution so campaigns remain deterministic, budget-bounded, recoverable across mid-campaign fixes, and statistically auditable offline.

```mermaid
flowchart LR
    P["pricing_table.toml\nBudgetPolicy"] --> L["ledger/\nSQLite Micro-USD Ledger\n(Reserve / Settle / Fence)"]
    S["schedule/\nSeeded Task-Blocked\nSHA-256 Sealed Manifest"] --> D["dispatch/\nSQLite Attempt Store\n(Workers, Retries, Carry)"]
    D --> R["runners/ & fixtures/\nCellRunner Seam\n(HTTP / Offline Simulator)"]
    R --> L
    D --> ST["stats/\nPaired Sign-Flip Permutation\nHolm + Bootstrap CI + MDE"]
    L --> ST
    ST --> REP["reporting/\nDeterministic JSON, Markdown\n& Self-Contained SVG/HTML"]
```

## Layer Boundaries (AST-Enforced)

`tools/check_boundaries.py` parses every module under `src/harness_bench/` and enforces an acyclic import graph:

| Layer | Responsibility | Allowed Internal Imports |
|---|---|---|
| `domain/` | Frozen Pydantic v2 models, `PricingTier.from_toml`, `Decimal` micro-USD math, canonical SHA-256 | None (stdlib + `pydantic`) |
| `schedule/` | Deterministic task-blocked schedule generation and SHA-256 sealing | `domain` |
| `ledger/` | SQLite WAL micro-USD reservation, settlement, fencing, global spend carry, rate-card replay | `domain` |
| `dispatch/` | SQLite attempt state machine, bounded `ThreadPoolExecutor`, `infra_streak` guard, campaign carry | `domain`, `schedule`, `ledger` |
| `runners/` | Live `CellRunner` adapters (OpenAI-compatible stdlib HTTP client reading `.env` settings) | `domain`, `ledger`, `dispatch` |
| `stats/` | Paired per-task aggregation, sign-flip permutation, Holm-Bonferroni, bootstrap CI, Student-$t$ MDE | `domain` |
| `reporting/` | Deterministic `summary.json`, `report.md`, README generated blocks, dynamic SVG/HTML charts | `domain`, `stats` |
| `fixtures/` | Deterministic offline harness simulator with injectable bugs and stream fencing | `domain`, `schedule`, `ledger`, `dispatch` |
| `cli/` | `harness-bench` CLI (`schedule`, `run`, `carry`, `collect`, `analyze`, `verify-studies`, `report`, `demo`) | All layers |

## Key Invariants

1. **Global campaign spend conservation (`ledger/`):**
   Every outgoing request reserves at least worst-case micro-USD under `BEGIN IMMEDIATE` (with `PRAGMA busy_timeout` set before `WAL`, and bounded retry on concurrent first-time initialization) before forwarding; custom reservations below `worst_case_reservation_micro()` require explicit `allow_under_reservation=True`. Admission rejects when `settled + fenced + active_reserved + reservation + budget_guard > limit_micro` or `request_count >= request_limit`. Any transport error (including `http.client.IncompleteRead` and `UnicodeDecodeError`), malformed payload, or runner exception fences open reservations for that `cell_id`. During `carry_campaign`, **ledger carry executes first** (reading archived roots strictly read-only, including `chmod 0555` checkpointed archives, and converting any crashed `'reserved'` rows into `'fenced'` in destination only); only after ledger carry commits are carried `scored` attempts inserted into destination `dispatch.sqlite` in one transaction. Because spend and attempts live in two separate SQLite databases, carry is **fail-safe ordered and idempotent** rather than atomic across both: a failure before the attempt insert leaves zero carried attempts (spend is never under-counted), and re-running the same carry is a no-op for identical rows and rejects conflicting ones, so failed carries never leak budget headroom.
2. **Deterministic sealing, single-writer root locking & verified carry (`schedule/`, `dispatch/`):**
   `schedule_sha256` hashes only the ordered `(index, task_id, harness, repetition)` list, while `seal_sha256` binds `code_version`. `run_campaign` and `carry_campaign` acquire an exclusive non-blocking POSIX lock (`fcntl.flock` on `root/.lock`) before crash recovery or writes, raising `CampaignLockError` if another writer holds the root. Runs that exhaust `max_attempts` on any cell without triggering `budget_guard` or `infra_streak` terminate with `stop_reason="incomplete"` rather than `"completed"`. Resealing at the same seed preserves `schedule_sha256`; `carry_campaign` rejects schedule mismatches, identical `seal_sha256` reuse, and conflicting duplicate request/reconciliation payloads.
3. **Failure-inclusive multi-root accounting (`dispatch/`, `stats/`):**
   `collect_failure_inclusive_records` opens every chronological campaign root strictly read-only (`?mode=ro`), validates a common `schedule_sha256`, and unions attempts deduplicating by originating `cell_id`, so every physical attempt (passing, failing, `infra_invalid`, and superseded reruns) contributes to reported USD/attempt, USD/pass, cell hours, median minutes, and cache rates without mutating archived databases.
4. **Zero-drift artifacts (`reporting/`, `tools/`):**
   `harness-bench verify-studies` verifies `summary.json`, `report.md`, `docs/assets/*.svg`, and `docs/assets/report.html` byte-for-byte, and `tools/check_readme_drift.py` checks every generated table in `README.md`.
