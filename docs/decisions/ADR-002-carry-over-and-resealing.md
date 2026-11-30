# ADR-002: Deterministic Schedule Resealing & Campaign Carry

## Status
Accepted

## Context
Multi-day evaluation campaigns hit mid-campaign bugs—such as a runner rejecting `repetition > 3` after 306 scored cells in Study A, or judge/OOM reruns in Study B. Restarting from scratch wastes compute and budget; mutating code in place inside an active root destroys provenance.

## Decision
Separate schedule identity from code identity (`src/harness_bench/schedule/planner.py`, `src/harness_bench/dispatch/engine.py`):
1. **Two-level SHA-256 sealing:** `schedule_sha256` hashes only the ordered `(index, task_id, harness, repetition)` schedule; `seal_sha256` binds both the schedule and `code_version`.
2. **Archive → Fix → Reseal → Carry:** Archive the stopped root untouched (checkpointed via `PRAGMA wal_checkpoint(TRUNCATE)` so even `chmod 0555` archives stay readable), reseal a fresh root at the same seed/schedule (`schedule_sha256` unchanged, distinct `seal_sha256` by bumping `code_version`), and run `carry_campaign`. Under an exclusive destination root lock (`dest_root/.lock`), `carry_campaign` first carries **all** archived ledger spend strictly read-only—fencing any orphaned `'reserved'` rows as `crash_recovery_on_carry` in destination only—and only after ledger carry succeeds atomically inserts valid `scored` attempts in a single transaction, rejecting schedule mismatches, identical `seal_sha256` reuse, or conflicting request/reconciliation payloads.
3. **Multi-root failure-inclusive export:** `collect_failure_inclusive_records` reads chronological roots strictly read-only, validates a shared `schedule_sha256`, and unions attempts deduplicating by originating `cell_id`, ensuring carried cells are never double-counted while archived failures and superseded reruns remain in cost and latency totals.

## Consequences
- **Positive:** Preserves valid scored work, maintains strict provenance and global budget conservation across reseals, and stays idempotent on repeated execution.
- **Trade-off:** Archived roots must stay readable until final CSV export.
