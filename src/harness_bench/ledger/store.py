"""Transactional SQLite micro-USD budget ledger with fencing and global carry."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from harness_bench.domain import (
    BudgetPolicy,
    LedgerRequest,
    LedgerSnapshot,
    PricingTier,
    RequestState,
    TokenUsage,
    canonical_json,
)

_REQUEST_COLS = """
    id, cell_id, wire_sha256, reserved_micro, state, cost_micro,
    input_uncached, cache_read, cache_write, output_tokens,
    reasoning_tokens, fence_reason, created_at, updated_at
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS policy (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    policy_sha256 TEXT NOT NULL,
    policy_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    cell_id TEXT NOT NULL,
    wire_sha256 TEXT NOT NULL,
    reserved_micro INTEGER NOT NULL CHECK(reserved_micro >= 0),
    state TEXT NOT NULL CHECK(state IN ('reserved', 'settled', 'fenced')),
    cost_micro INTEGER CHECK(cost_micro IS NULL OR cost_micro >= 0),
    input_uncached INTEGER CHECK(input_uncached IS NULL OR input_uncached >= 0),
    cache_read INTEGER CHECK(cache_read IS NULL OR cache_read >= 0),
    cache_write INTEGER CHECK(cache_write IS NULL OR cache_write >= 0),
    output_tokens INTEGER CHECK(output_tokens IS NULL OR output_tokens >= 0),
    reasoning_tokens INTEGER CHECK(reasoning_tokens IS NULL OR reasoning_tokens >= 0),
    fence_reason TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_requests_cell_id ON requests(cell_id);
CREATE INDEX IF NOT EXISTS idx_requests_state ON requests(state);

CREATE TABLE IF NOT EXISTS reconciliations (
    request_id TEXT PRIMARY KEY REFERENCES requests(id),
    verdict TEXT NOT NULL CHECK(verdict IN ('match', 'mismatch')),
    expected_cost_micro INTEGER NOT NULL,
    recorded_cost_micro INTEGER NOT NULL,
    checked_at REAL NOT NULL
);
"""


class LedgerError(Exception):
    """Base error for budget ledger invariant violations."""


class PolicyMismatchError(LedgerError):
    """Raised when opening or carrying between incompatible ledger policies."""


class BudgetExhaustedError(LedgerError):
    """Raised when admitting a reservation would exceed budget or request limits."""


class DuplicateRequestError(LedgerError):
    """Raised when reserving a request_id that already exists."""


class UnknownRequestError(LedgerError):
    """Raised when referencing a request_id not present in the ledger."""


class InvalidStateTransitionError(LedgerError):
    """Raised on illegal state transitions (e.g., double settlement)."""


class MalformedUsageFencedError(LedgerError):
    """Raised when malformed or overrun usage transitions a request to fenced."""


class LedgerConflictError(LedgerError):
    """Raised when carry detects an existing request_id with conflicting content."""


class BudgetLedger:
    """Transactional SQLite micro-USD budget ledger."""

    def __init__(self, db_path: Path, policy: BudgetPolicy, *, timeout_sec: float = 30.0) -> None:
        self._db_path = db_path
        self._policy = policy
        self._timeout_sec = timeout_sec
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def policy(self) -> BudgetPolicy:
        return self._policy

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(
            str(self._db_path),
            timeout=self._timeout_sec,
            isolation_level=None,
        )
        # Set busy_timeout BEFORE WAL/foreign_keys to prevent lock errors under contention.
        con.execute(f"PRAGMA busy_timeout={int(self._timeout_sec * 1000)}")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA foreign_keys=ON")
        return con

    @contextmanager
    def _immediate_tx(self) -> Iterator[sqlite3.Connection]:
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def _initialize(self) -> None:
        # Retry boundedly on SQLite BUSY/LOCKED during concurrent first-time WAL/schema setup.
        last_err: sqlite3.OperationalError | None = None
        for attempt in range(25):
            con: sqlite3.Connection | None = None
            try:
                con = self._connect()
                con.executescript(SCHEMA_SQL)
                last_err = None
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                last_err = exc
                time.sleep(0.01 * (attempt + 1))
            finally:
                if con is not None:
                    con.close()
        if last_err is not None:
            raise last_err

        expected_sha = self._policy.policy_sha256()
        policy_json = canonical_json(self._policy.model_dump(mode="json"))
        with self._immediate_tx() as tx:
            row = tx.execute("SELECT policy_sha256 FROM policy WHERE id = 1").fetchone()
            if row is None:
                tx.execute(
                    "INSERT INTO policy (id, policy_sha256, policy_json) VALUES (1, ?, ?)",
                    (expected_sha, policy_json),
                )
            elif str(row[0]) != expected_sha:
                raise PolicyMismatchError(
                    f"Existing ledger policy_sha256={row[0]} does not match {expected_sha}"
                )

    def checkpoint(self) -> None:
        """Truncate WAL into the main SQLite file so archived roots are readable under chmod 0555."""
        con = self._connect()
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()

    def _snapshot_in_tx(self, con: sqlite3.Connection) -> LedgerSnapshot:
        row = con.execute(
            """
            SELECT
                COUNT(*),
                COALESCE(SUM(CASE WHEN state = 'settled' THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN state = 'fenced' THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN state = 'reserved' THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN state = 'settled' THEN cost_micro ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN state = 'fenced' THEN reserved_micro ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN state = 'reserved' THEN reserved_micro ELSE 0 END), 0)
            FROM requests
            """
        ).fetchone()
        assert row is not None
        return LedgerSnapshot(
            limit_micro=self._policy.limit_micro,
            budget_guard_micro=self._policy.budget_guard_micro,
            request_limit=self._policy.request_limit,
            request_count=int(row[0]),
            settled_count=int(row[1]),
            fenced_count=int(row[2]),
            reserved_count=int(row[3]),
            settled_micro=int(row[4]),
            fenced_micro=int(row[5]),
            active_reserved_micro=int(row[6]),
        )

    def _row_to_request(self, row: tuple[object, ...]) -> LedgerRequest:
        state = cast(RequestState, row[4])
        usage: TokenUsage | None = None
        if row[6] is not None:
            usage = TokenUsage(
                input_uncached=int(cast(int, row[6])),
                cache_read=int(cast(int, row[7])),
                cache_write=int(cast(int, row[8])),
                output=int(cast(int, row[9])),
                reasoning=int(cast(int, row[10])),
            )
        return LedgerRequest(
            request_id=str(row[0]),
            cell_id=str(row[1]),
            wire_sha256=str(row[2]),
            reserved_micro=int(cast(int, row[3])),
            state=state,
            cost_micro=int(cast(int, row[5])) if row[5] is not None else None,
            usage=usage,
            fence_reason=str(row[11]) if row[11] is not None else None,
            created_at=float(cast(float, row[12])),
            updated_at=float(cast(float, row[13])),
        )

    def snapshot(self) -> LedgerSnapshot:
        """Read a consistent transactional snapshot of spend and request counts."""
        con = self._connect()
        try:
            con.execute("BEGIN DEFERRED")
            snap = self._snapshot_in_tx(con)
            con.execute("COMMIT")
            return snap
        finally:
            con.close()

    def get_request(self, request_id: str) -> LedgerRequest | None:
        con = self._connect()
        try:
            row = con.execute(
                f"SELECT {_REQUEST_COLS} FROM requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            return self._row_to_request(row) if row is not None else None
        finally:
            con.close()

    def reserve(
        self,
        *,
        request_id: str,
        cell_id: str,
        wire_sha256: str,
        reservation_micro: int | None = None,
        allow_under_reservation: bool = False,
    ) -> LedgerRequest:
        """Reserve worst-case micro-USD before forwarding, or reject admission.

        Custom ``reservation_micro`` values below ``worst_case_reservation_micro()``
        are rejected unless ``allow_under_reservation=True`` is explicitly passed.
        """
        worst_case = self._policy.pricing.worst_case_reservation_micro()
        reserve_amount = worst_case if reservation_micro is None else reservation_micro
        if reserve_amount <= 0:
            raise ValueError("reservation_micro must be strictly positive")
        if not allow_under_reservation and reserve_amount < worst_case:
            raise ValueError(
                f"reservation_micro ({reserve_amount}) is below worst_case_reservation_micro "
                f"({worst_case}); pass allow_under_reservation=True to opt in to tighter caps"
            )

        now = time.time()
        with self._immediate_tx() as con:
            existing = con.execute("SELECT 1 FROM requests WHERE id = ?", (request_id,)).fetchone()
            if existing is not None:
                raise DuplicateRequestError(f"Request {request_id!r} already exists")

            snap = self._snapshot_in_tx(con)
            if snap.request_count + 1 > self._policy.request_limit:
                raise BudgetExhaustedError(
                    f"Request limit reached ({snap.request_count}/{self._policy.request_limit})"
                )
            projected = snap.committed_micro + reserve_amount
            if projected + self._policy.budget_guard_micro > self._policy.limit_micro:
                raise BudgetExhaustedError(
                    f"Budget guard triggered: committed={snap.committed_micro}, "
                    f"reserve={reserve_amount}, guard={self._policy.budget_guard_micro}, "
                    f"limit={self._policy.limit_micro}"
                )

            con.execute(
                """
                INSERT INTO requests (
                    id, cell_id, wire_sha256, reserved_micro, state,
                    cost_micro, input_uncached, cache_read, cache_write,
                    output_tokens, reasoning_tokens, fence_reason,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'reserved', NULL, NULL, NULL, NULL, NULL, NULL, NULL, ?, ?)
                """,
                (request_id, cell_id, wire_sha256, reserve_amount, now, now),
            )
            row = con.execute(
                f"SELECT {_REQUEST_COLS} FROM requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_request(row)

    def settle(self, *, request_id: str, raw_usage: Mapping[str, object]) -> LedgerRequest:
        """Settle a reserved request from provider usage; malformed or overrun evidence fences."""
        now = time.time()
        fence_err: str | None = None

        with self._immediate_tx() as con:
            row = con.execute(
                "SELECT state, reserved_micro FROM requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise UnknownRequestError(f"Unknown request_id: {request_id!r}")
            state, reserved_micro = str(row[0]), int(row[1])
            if state != "reserved":
                raise InvalidStateTransitionError(
                    f"Cannot settle request {request_id!r} in state {state!r}"
                )

            try:
                usage = TokenUsage.from_provider_payload(raw_usage, self._policy.pricing)
                cost_micro = self._policy.pricing.compute_cost_micro(usage)
            except (ValueError, TypeError) as exc:
                fence_err = f"malformed_evidence: {exc}"
                con.execute(
                    """
                    UPDATE requests
                    SET state = 'fenced', fence_reason = ?, updated_at = ?
                    WHERE id = ? AND state = 'reserved'
                    """,
                    (fence_err, now, request_id),
                )
            else:
                if cost_micro > reserved_micro:
                    # Never undercount actual spend if a custom reservation was undersized.
                    fence_err = f"reservation_overrun: actual cost ({cost_micro}) > reserved ({reserved_micro})"
                    con.execute(
                        """
                        UPDATE requests
                        SET state = 'fenced',
                            reserved_micro = ?,
                            cost_micro = ?,
                            input_uncached = ?,
                            cache_read = ?,
                            cache_write = ?,
                            output_tokens = ?,
                            reasoning_tokens = ?,
                            fence_reason = ?,
                            updated_at = ?
                        WHERE id = ? AND state = 'reserved'
                        """,
                        (
                            cost_micro,
                            cost_micro,
                            usage.input_uncached,
                            usage.cache_read,
                            usage.cache_write,
                            usage.output,
                            usage.reasoning,
                            fence_err,
                            now,
                            request_id,
                        ),
                    )
                else:
                    con.execute(
                        """
                        UPDATE requests
                        SET state = 'settled',
                            cost_micro = ?,
                            input_uncached = ?,
                            cache_read = ?,
                            cache_write = ?,
                            output_tokens = ?,
                            reasoning_tokens = ?,
                            fence_reason = NULL,
                            updated_at = ?
                        WHERE id = ? AND state = 'reserved'
                        """,
                        (
                            cost_micro,
                            usage.input_uncached,
                            usage.cache_read,
                            usage.cache_write,
                            usage.output,
                            usage.reasoning,
                            now,
                            request_id,
                        ),
                    )
                    settled_row = con.execute(
                        f"SELECT {_REQUEST_COLS} FROM requests WHERE id = ?",
                        (request_id,),
                    ).fetchone()
                    assert settled_row is not None
                    result = self._row_to_request(settled_row)

        if fence_err is not None:
            raise MalformedUsageFencedError(f"Request {request_id!r} fenced due to {fence_err}")
        return result

    def fence(self, *, request_id: str, reason: str) -> LedgerRequest:
        """Fence an unreceipted/truncated reserved request at reserved_micro."""
        now = time.time()
        with self._immediate_tx() as con:
            row = con.execute("SELECT state FROM requests WHERE id = ?", (request_id,)).fetchone()
            if row is None:
                raise UnknownRequestError(f"Unknown request_id: {request_id!r}")
            state = str(row[0])
            if state != "reserved":
                raise InvalidStateTransitionError(
                    f"Cannot fence request {request_id!r} in state {state!r}"
                )
            con.execute(
                """
                UPDATE requests
                SET state = 'fenced', fence_reason = ?, updated_at = ?
                WHERE id = ? AND state = 'reserved'
                """,
                (reason, now, request_id),
            )
            fenced_row = con.execute(
                f"SELECT {_REQUEST_COLS} FROM requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            assert fenced_row is not None
            return self._row_to_request(fenced_row)

    def fence_cell_reserved(self, cell_id: str, *, reason: str) -> int:
        """Fence any open in-flight reservations belonging to one cell_id."""
        now = time.time()
        with self._immediate_tx() as con:
            cur = con.execute(
                """
                UPDATE requests
                SET state = 'fenced', fence_reason = ?, updated_at = ?
                WHERE cell_id = ? AND state = 'reserved'
                """,
                (reason, now, cell_id),
            )
            return int(cur.rowcount)

    def fence_all_reserved(self, *, reason: str = "crash_recovery") -> int:
        """Fence all orphaned in-flight reservations after a crash or unclean stop."""
        now = time.time()
        with self._immediate_tx() as con:
            cur = con.execute(
                """
                UPDATE requests
                SET state = 'fenced', fence_reason = ?, updated_at = ?
                WHERE state = 'reserved'
                """,
                (reason, now),
            )
            return int(cur.rowcount)

    def reconcile_all(self, *, pricing_override: PricingTier | None = None) -> tuple[int, int]:
        """Replay rate-card pricing over every settled row and persist verdicts.

        This is an internal ledger integrity and rate-card replay check (it
        verifies stored cost_micro against token counts and an explicit rate
        card, and detects drift or DB tampering; it does not query an external
        billing API).
        """
        pricing = pricing_override or self._policy.pricing
        now = time.time()
        matches = 0
        mismatches = 0
        with self._immediate_tx() as con:
            rows = con.execute(
                """
                SELECT id, cost_micro, input_uncached, cache_read, cache_write,
                       output_tokens, reasoning_tokens
                FROM requests
                WHERE state = 'settled'
                """
            ).fetchall()
            for row in rows:
                req_id = str(row[0])
                recorded_cost = int(row[1])
                usage = TokenUsage(
                    input_uncached=int(row[2]),
                    cache_read=int(row[3]),
                    cache_write=int(row[4]),
                    output=int(row[5]),
                    reasoning=int(row[6]),
                )
                expected_cost = pricing.compute_cost_micro(usage)
                verdict = "match" if expected_cost == recorded_cost else "mismatch"
                if verdict == "match":
                    matches += 1
                else:
                    mismatches += 1
                con.execute(
                    """
                    INSERT INTO reconciliations (
                        request_id, verdict, expected_cost_micro, recorded_cost_micro, checked_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(request_id) DO UPDATE SET
                        verdict = excluded.verdict,
                        expected_cost_micro = excluded.expected_cost_micro,
                        recorded_cost_micro = excluded.recorded_cost_micro,
                        checked_at = excluded.checked_at
                    """,
                    (req_id, verdict, expected_cost, recorded_cost, now),
                )
        return matches, mismatches

    @staticmethod
    def _connect_readonly(db_path: Path, timeout_sec: float = 30.0) -> sqlite3.Connection:
        resolved = db_path.resolve()
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(
                f"{resolved.as_uri()}?mode=ro",
                uri=True,
                timeout=timeout_sec,
            )
            con.execute(f"PRAGMA busy_timeout={int(timeout_sec * 1000)}")
            # Probe a schema read so WAL-on-0555 OperationalError surfaces here.
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return con
        except sqlite3.OperationalError:
            if con is not None:
                con.close()
            wal_path = Path(f"{resolved}-wal")
            if wal_path.exists() and wal_path.stat().st_size > 0:
                raise
            # Safe immutable fallback only when no non-empty WAL exists (e.g. chmod 0555 archive).
            return sqlite3.connect(
                f"{resolved.as_uri()}?mode=ro&immutable=1",
                uri=True,
                timeout=timeout_sec,
            )

    @classmethod
    def read_cell_totals(
        cls,
        db_path: Path,
        cell_id: str,
        *,
        policy: BudgetPolicy | None = None,
        timeout_sec: float = 30.0,
    ) -> dict[str, int]:
        """Read request counts, token counts, and micro-USD costs for one cell strictly read-only.

        Orphaned ``reserved`` rows in an archived crashed ledger are accounted as
        fenced worst-case exposure without mutating the source database. If
        ``policy`` is provided and a settled row has no persisted reconciliation
        verdict yet, rate-card replay is evaluated in memory.
        """
        con = cls._connect_readonly(db_path, timeout_sec=timeout_sec)
        try:
            rows = con.execute(
                """
                SELECT
                    r.state,
                    r.reserved_micro,
                    r.cost_micro,
                    r.input_uncached,
                    r.cache_read,
                    r.cache_write,
                    r.output_tokens,
                    r.reasoning_tokens,
                    rec.verdict
                FROM requests r
                LEFT JOIN reconciliations rec ON rec.request_id = r.id
                WHERE r.cell_id = ?
                """,
                (cell_id,),
            ).fetchall()
        finally:
            con.close()

        requests_settled = 0
        requests_fenced = 0
        reconciled_match = 0
        reconciled_mismatch = 0
        input_uncached_tokens = 0
        cache_read_tokens = 0
        cache_write_tokens = 0
        output_tokens = 0
        settled_cost_micro = 0
        fenced_reserved_micro = 0

        for row in rows:
            state = str(row[0])
            reserved_micro = int(row[1])
            cost_micro = int(row[2]) if row[2] is not None else 0
            in_unc = int(row[3]) if row[3] is not None else 0
            c_read = int(row[4]) if row[4] is not None else 0
            c_write = int(row[5]) if row[5] is not None else 0
            out_tok = int(row[6]) if row[6] is not None else 0
            reas_tok = int(row[7]) if row[7] is not None else 0
            verdict = str(row[8]) if row[8] is not None else None

            if state == "settled":
                requests_settled += 1
                input_uncached_tokens += in_unc
                cache_read_tokens += c_read
                cache_write_tokens += c_write
                output_tokens += out_tok
                settled_cost_micro += cost_micro
                if verdict == "match":
                    reconciled_match += 1
                elif verdict == "mismatch":
                    reconciled_mismatch += 1
                elif policy is not None:
                    usage = TokenUsage(
                        input_uncached=in_unc,
                        cache_read=c_read,
                        cache_write=c_write,
                        output=out_tok,
                        reasoning=reas_tok,
                    )
                    expected = policy.pricing.compute_cost_micro(usage)
                    if expected == cost_micro:
                        reconciled_match += 1
                    else:
                        reconciled_mismatch += 1
            elif state in ("fenced", "reserved"):
                requests_fenced += 1
                fenced_reserved_micro += reserved_micro
                # Preserve token counters recorded on overrun-fenced rows if present.
                input_uncached_tokens += in_unc
                cache_read_tokens += c_read
                cache_write_tokens += c_write
                output_tokens += out_tok

        return {
            "requests_settled": requests_settled,
            "requests_fenced": requests_fenced,
            "reconciled_match": reconciled_match,
            "reconciled_mismatch": reconciled_mismatch,
            "input_uncached_tokens": input_uncached_tokens,
            "cache_read_tokens": cache_read_tokens,
            "cache_write_tokens": cache_write_tokens,
            "output_tokens": output_tokens,
            "settled_cost_micro": settled_cost_micro,
            "fenced_reserved_micro": fenced_reserved_micro,
        }

    def cell_totals(self, cell_id: str) -> dict[str, int]:
        """Aggregate request counts, token counts, and micro-USD costs for one cell (read-only)."""
        return self.read_cell_totals(
            self._db_path,
            cell_id,
            policy=self._policy,
            timeout_sec=self._timeout_sec,
        )

    def carry_spend_from_path(self, source_db: Path) -> int:
        """Carry ALL spend and active reservations from a source SQLite ledger strictly read-only.

        Any orphaned ``reserved`` rows in the archived source ledger are inserted into
        the destination ledger as ``fenced`` (``fence_reason="crash_recovery_on_carry"``)
        without mutating the source database. Preserves campaign-wide budget conservation
        across reseals. Idempotent for identical rows; raises ``LedgerConflictError`` on
        conflicting request or reconciliation payloads.
        """
        src_con = self._connect_readonly(source_db, timeout_sec=self._timeout_sec)
        try:
            policy_row = src_con.execute("SELECT policy_json FROM policy WHERE id = 1").fetchone()
            if policy_row is None:
                raise PolicyMismatchError(f"Source ledger {source_db} has no policy metadata")
            src_policy = BudgetPolicy.model_validate_json(str(policy_row[0]))
            if src_policy.pricing != self._policy.pricing:
                raise PolicyMismatchError(
                    "Cannot carry spend across ledgers with different PricingTier"
                )

            raw_req_rows = src_con.execute(
                f"""
                SELECT {_REQUEST_COLS}
                FROM requests
                WHERE state IN ('settled', 'fenced', 'reserved')
                ORDER BY created_at, id
                """
            ).fetchall()
            rec_rows = src_con.execute(
                """
                SELECT rec.request_id, rec.verdict, rec.expected_cost_micro,
                       rec.recorded_cost_micro, rec.checked_at
                FROM reconciliations rec
                JOIN requests r ON r.id = rec.request_id
                WHERE r.state IN ('settled', 'fenced', 'reserved')
                """
            ).fetchall()
        finally:
            src_con.close()

        now = time.time()
        req_rows: list[tuple[object, ...]] = []
        for row in raw_req_rows:
            if str(row[4]) == "reserved":
                normalized = (
                    row[0],
                    row[1],
                    row[2],
                    row[3],
                    "fenced",
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    "crash_recovery_on_carry",
                    row[12],
                    now,
                )
                req_rows.append(normalized)
            else:
                req_rows.append(tuple(row))

        copied = 0
        with self._immediate_tx() as dst_con:
            for row in req_rows:
                existing = dst_con.execute(
                    f"SELECT {_REQUEST_COLS} FROM requests WHERE id = ?",
                    (row[0],),
                ).fetchone()
                if existing is not None:
                    # Compare semantic fields (excluding timestamps)
                    if tuple(existing[:12]) != row[:12]:
                        raise LedgerConflictError(
                            f"Conflicting carried request_id {row[0]!r} in destination ledger"
                        )
                    continue
                dst_con.execute(
                    f"INSERT INTO requests ({_REQUEST_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
                copied += 1

            for rec in rec_rows:
                existing_rec = dst_con.execute(
                    """
                    SELECT verdict, expected_cost_micro, recorded_cost_micro
                    FROM reconciliations
                    WHERE request_id = ?
                    """,
                    (rec[0],),
                ).fetchone()
                if existing_rec is not None:
                    incoming_rec = (str(rec[1]), int(rec[2]), int(rec[3]))
                    if (
                        str(existing_rec[0]),
                        int(existing_rec[1]),
                        int(existing_rec[2]),
                    ) != incoming_rec:
                        raise LedgerConflictError(
                            f"Conflicting carried reconciliation for request_id {rec[0]!r}"
                        )
                    continue
                dst_con.execute(
                    """
                    INSERT INTO reconciliations (
                        request_id, verdict, expected_cost_micro, recorded_cost_micro, checked_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    rec,
                )

            snap = self._snapshot_in_tx(dst_con)
            if snap.committed_micro > self._policy.limit_micro:
                raise BudgetExhaustedError(
                    f"Carried spend ({snap.committed_micro}) exceeds destination limit ({self._policy.limit_micro})"
                )
            if snap.request_count > self._policy.request_limit:
                raise BudgetExhaustedError(
                    f"Carried requests ({snap.request_count}) exceed request_limit ({self._policy.request_limit})"
                )
        return copied

    def carry_spend_from(self, source: BudgetLedger) -> int:
        """Carry ALL spend and active reservations from another BudgetLedger instance."""
        if source.policy.pricing != self._policy.pricing:
            raise PolicyMismatchError(
                "Cannot carry spend across ledgers with different PricingTier"
            )
        return self.carry_spend_from_path(source.db_path)
