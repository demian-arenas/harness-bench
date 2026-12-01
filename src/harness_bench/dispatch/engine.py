"""SQLite attempt dispatcher, bounded worker pool, retry guards, and campaign carry."""

from __future__ import annotations

import concurrent.futures
import fcntl
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast

from harness_bench.domain import (
    AttemptStatus,
    BudgetPolicy,
    CellAttemptRecord,
    CellSpec,
)
from harness_bench.ledger import BudgetExhaustedError, BudgetLedger
from harness_bench.schedule import SealedSchedule

StopReason = Literal["completed", "incomplete", "infra_streak", "budget_guard", "running"]

DISPATCH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (
    idx INTEGER NOT NULL,
    attempt INTEGER NOT NULL CHECK(attempt >= 1),
    cell_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK(status IN ('started', 'scored', 'infra_invalid')),
    reason TEXT NOT NULL,
    reward REAL CHECK(reward IS NULL OR (reward >= 0.0 AND reward <= 1.0)),
    started_at REAL NOT NULL,
    finished_at REAL,
    duration_sec REAL NOT NULL CHECK(duration_sec >= 0.0),
    carried_from TEXT,
    PRIMARY KEY (idx, attempt)
);
"""


class DispatchError(Exception):
    """Base error for dispatcher state or carry violations."""


class ScheduleMismatchError(DispatchError):
    """Raised when opening or carrying across incompatible schedules."""


class CampaignLockError(DispatchError):
    """Raised when another active writer already holds a campaign root lock."""


@contextmanager
def _campaign_root_lock(root: Path) -> Iterator[None]:
    """Acquire an exclusive non-blocking single-writer flock on ``root/.lock``."""
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise CampaignLockError(
                f"Campaign root {root} is already locked by another active writer"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@contextmanager
def _campaign_source_read_lock(root: Path) -> Iterator[None]:
    """Acquire a non-blocking shared flock on ``root/.lock`` to reject active writers.

    Works on read-only (``0555``/``0444``) archived roots where ``.lock`` already
    exists or cannot be created, while still conflicting with any active writer
    holding ``LOCK_EX`` via :func:`_campaign_root_lock`.
    """
    lock_path = root / ".lock"
    if lock_path.exists():
        with lock_path.open("r", encoding="utf-8") as lock_file:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError as exc:
                raise CampaignLockError(
                    f"Source campaign root {root} is currently locked by an active writer"
                ) from exc
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        return

    try:
        lock_file = lock_path.open("a+", encoding="utf-8")
    except PermissionError:
        # Read-only archived directory with no lock file: no writer can acquire a lock here.
        yield
        return

    with lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as exc:
            raise CampaignLockError(
                f"Source campaign root {root} is currently locked by an active writer"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@dataclass(frozen=True, slots=True)
class AttemptRow:
    idx: int
    attempt: int
    cell_id: str
    status: AttemptStatus
    reason: str
    reward: float | None
    started_at: float
    finished_at: float | None
    duration_sec: float
    carried_from: str | None


@dataclass(frozen=True, slots=True)
class CellRunOutcome:
    status: Literal["scored", "infra_invalid"]
    reward: float | None
    duration_sec: float
    reason: str


@dataclass(frozen=True, slots=True)
class DispatchResult:
    stop_reason: StopReason
    scored_cells: int
    total_cells: int
    attempts_executed: int
    infra_invalid_count: int
    reconciled_match: int
    reconciled_mismatch: int


@dataclass(frozen=True, slots=True)
class CarryReport:
    source_root: str
    dest_root: str
    schedule_sha256: str
    source_seal_sha256: str
    dest_seal_sha256: str
    carried_scored: int
    requeued_invalidated: int
    requeued_unscored: int
    copied_ledger_rows: int


class CellRunner(Protocol):
    """Execution seam implemented by offline fixtures or HTTP/container runners."""

    def run_cell(
        self,
        *,
        cell: CellSpec,
        attempt: int,
        cell_id: str,
        ledger: BudgetLedger,
    ) -> CellRunOutcome: ...


class AttemptStore:
    """SQLite state machine for campaign attempts."""

    def __init__(self, db_path: Path, schedule: SealedSchedule) -> None:
        self._db_path = db_path
        self._schedule = schedule
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self._db_path), timeout=30.0, isolation_level=None)
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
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
        self._schedule.verify()
        last_err: sqlite3.OperationalError | None = None
        for attempt in range(25):
            con: sqlite3.Connection | None = None
            try:
                con = self._connect()
                con.executescript(DISPATCH_SCHEMA_SQL)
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

        with self._immediate_tx() as tx:
            row = tx.execute("SELECT value FROM meta WHERE key = 'schedule_sha256'").fetchone()
            if row is None:
                tx.executemany(
                    "INSERT INTO meta (key, value) VALUES (?, ?)",
                    [
                        ("schedule_sha256", self._schedule.schedule_sha256),
                        ("seal_sha256", self._schedule.seal_sha256),
                        ("code_version", self._schedule.code_version),
                        ("stop_reason", "running"),
                    ],
                )
            elif str(row[0]) != self._schedule.schedule_sha256:
                raise ScheduleMismatchError(
                    f"Existing dispatch.sqlite schedule_sha256={row[0]} != {self._schedule.schedule_sha256}"
                )

    def checkpoint(self) -> None:
        """Truncate WAL into the main SQLite file so archived roots are readable under chmod 0555."""
        con = self._connect()
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()

    def set_stop_reason(self, reason: StopReason) -> None:
        with self._immediate_tx() as con:
            con.execute(
                "INSERT INTO meta (key, value) VALUES ('stop_reason', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (reason,),
            )

    def get_stop_reason(self) -> StopReason:
        con = self._connect()
        try:
            row = con.execute("SELECT value FROM meta WHERE key = 'stop_reason'").fetchone()
            return cast(StopReason, str(row[0])) if row is not None else "running"
        finally:
            con.close()

    def mark_started(self, *, idx: int, attempt: int, cell_id: str) -> None:
        now = time.time()
        with self._immediate_tx() as con:
            con.execute(
                """
                INSERT INTO attempts (
                    idx, attempt, cell_id, status, reason, reward,
                    started_at, finished_at, duration_sec, carried_from
                ) VALUES (?, ?, ?, 'started', 'in_progress', NULL, ?, NULL, 0.0, NULL)
                """,
                (idx, attempt, cell_id, now),
            )

    def mark_finished(
        self,
        *,
        idx: int,
        attempt: int,
        outcome: CellRunOutcome,
    ) -> None:
        now = time.time()
        with self._immediate_tx() as con:
            con.execute(
                """
                UPDATE attempts
                SET status = ?, reason = ?, reward = ?, finished_at = ?, duration_sec = ?
                WHERE idx = ? AND attempt = ? AND status = 'started'
                """,
                (
                    outcome.status,
                    outcome.reason,
                    outcome.reward,
                    now,
                    outcome.duration_sec,
                    idx,
                    attempt,
                ),
            )

    def fail_orphaned_started(self, *, reason: str = "crash_interrupted") -> int:
        """Convert any in-flight 'started' rows left by a crash into 'infra_invalid'."""
        now = time.time()
        with self._immediate_tx() as con:
            cur = con.execute(
                """
                UPDATE attempts
                SET status = 'infra_invalid', reason = ?, finished_at = ?
                WHERE status = 'started'
                """,
                (reason, now),
            )
            return int(cur.rowcount)

    @classmethod
    def _connect_readonly(cls, db_path: Path) -> sqlite3.Connection:
        resolved = db_path.resolve()
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, timeout=30.0)
            con.execute("PRAGMA busy_timeout=30000")
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return con
        except sqlite3.OperationalError:
            if con is not None:
                con.close()
            wal_path = Path(f"{resolved}-wal")
            if wal_path.exists() and wal_path.stat().st_size > 0:
                raise
            return sqlite3.connect(
                f"{resolved.as_uri()}?mode=ro&immutable=1",
                uri=True,
                timeout=30.0,
            )

    @classmethod
    def read_attempts_readonly(cls, db_path: Path, schedule: SealedSchedule) -> list[AttemptRow]:
        """Read all attempt rows from an archived dispatch.sqlite without mutating it."""
        schedule.verify()
        con = cls._connect_readonly(db_path)
        try:
            meta_row = con.execute(
                "SELECT value FROM meta WHERE key = 'schedule_sha256'"
            ).fetchone()
            if meta_row is None or str(meta_row[0]) != schedule.schedule_sha256:
                found = str(meta_row[0]) if meta_row is not None else "<missing>"
                raise ScheduleMismatchError(
                    f"Existing dispatch.sqlite schedule_sha256={found} != {schedule.schedule_sha256}"
                )
            rows = con.execute(
                """
                SELECT idx, attempt, cell_id, status, reason, reward,
                       started_at, finished_at, duration_sec, carried_from
                FROM attempts
                ORDER BY idx, attempt
                """
            ).fetchall()
            return [
                AttemptRow(
                    idx=int(r[0]),
                    attempt=int(r[1]),
                    cell_id=str(r[2]),
                    status=cast(AttemptStatus, str(r[3])),
                    reason=str(r[4]),
                    reward=float(r[5]) if r[5] is not None else None,
                    started_at=float(r[6]),
                    finished_at=float(r[7]) if r[7] is not None else None,
                    duration_sec=float(r[8]),
                    carried_from=str(r[9]) if r[9] is not None else None,
                )
                for r in rows
            ]
        finally:
            con.close()

    def list_attempts(self) -> list[AttemptRow]:
        con = self._connect()
        try:
            rows = con.execute(
                """
                SELECT idx, attempt, cell_id, status, reason, reward,
                       started_at, finished_at, duration_sec, carried_from
                FROM attempts
                ORDER BY idx, attempt
                """
            ).fetchall()
            return [
                AttemptRow(
                    idx=int(r[0]),
                    attempt=int(r[1]),
                    cell_id=str(r[2]),
                    status=cast(AttemptStatus, str(r[3])),
                    reason=str(r[4]),
                    reward=float(r[5]) if r[5] is not None else None,
                    started_at=float(r[6]),
                    finished_at=float(r[7]) if r[7] is not None else None,
                    duration_sec=float(r[8]),
                    carried_from=str(r[9]) if r[9] is not None else None,
                )
                for r in rows
            ]
        finally:
            con.close()

    def insert_carried_attempts_batch(
        self,
        rows: list[AttemptRow],
        *,
        source_label: str,
    ) -> int:
        """Atomically insert carried attempts in one SQLite transaction, failing on conflicts.

        Identical rows already present at the same ``(idx, attempt)`` are skipped so
        retries stay idempotent. Any other conflict (different content at the same
        key, an existing ``scored`` row for the same cell under another attempt, or
        a ``cell_id`` collision) raises :class:`DispatchError` and rolls back.
        """
        inserted = 0
        with self._immediate_tx() as con:
            for row in rows:
                existing = con.execute(
                    """
                    SELECT cell_id, status, reason, reward, duration_sec
                    FROM attempts
                    WHERE idx = ? AND attempt = ?
                    """,
                    (row.idx, row.attempt),
                ).fetchone()
                if existing is not None:
                    expected = (row.cell_id, row.status, row.reason, row.reward, row.duration_sec)
                    if tuple(existing) != expected:
                        raise DispatchError(
                            f"Conflicting carried attempt for idx={row.idx}, attempt={row.attempt}: "
                            f"existing={existing!r} != incoming={expected!r}"
                        )
                    continue

                if row.status == "scored":
                    already_scored = con.execute(
                        "SELECT attempt FROM attempts WHERE idx = ? AND status = 'scored'",
                        (row.idx,),
                    ).fetchone()
                    if already_scored is not None:
                        raise DispatchError(
                            f"Destination already has a scored attempt for idx={row.idx} "
                            f"(attempt={already_scored[0]}); refusing to carry attempt={row.attempt}"
                        )

                try:
                    con.execute(
                        """
                        INSERT INTO attempts (
                            idx, attempt, cell_id, status, reason, reward,
                            started_at, finished_at, duration_sec, carried_from
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row.idx,
                            row.attempt,
                            row.cell_id,
                            row.status,
                            row.reason,
                            row.reward,
                            row.started_at,
                            row.finished_at,
                            row.duration_sec,
                            row.carried_from or source_label,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise DispatchError(
                        f"Cannot carry attempt idx={row.idx}, attempt={row.attempt}, "
                        f"cell_id={row.cell_id!r}: {exc}"
                    ) from exc
                inserted += 1
        return inserted

    def insert_carried_attempt(self, row: AttemptRow, *, source_label: str) -> bool:
        """Insert a carried attempt idempotently, failing on conflicting content."""
        return self.insert_carried_attempts_batch([row], source_label=source_label) == 1


def init_campaign_root(
    root: Path,
    *,
    schedule: SealedSchedule,
    policy: BudgetPolicy,
) -> tuple[AttemptStore, BudgetLedger]:
    """Create or reopen a sealed campaign root directory."""
    seal_path = root / "frozen" / "seal.json"
    if seal_path.exists():
        existing = SealedSchedule.load(seal_path)
        if existing.seal_sha256 != schedule.seal_sha256:
            raise ScheduleMismatchError(
                f"Root {root} already sealed with {existing.seal_sha256}, expected {schedule.seal_sha256}"
            )
    else:
        schedule.save(seal_path)

    store = AttemptStore(root / "dispatch.sqlite", schedule)
    ledger = BudgetLedger(root / "budget.sqlite", policy)
    return store, ledger


def run_campaign(
    root: Path,
    *,
    schedule: SealedSchedule,
    policy: BudgetPolicy,
    runner: CellRunner,
    infra_streak_limit: int = 3,
    max_attempts: int = 2,
    max_workers: int = 1,
) -> DispatchResult:
    """Execute pending cells with bounded concurrency and budget/infra stop guards."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    if max_workers < 1:
        raise ValueError("max_workers must be >= 1")

    with _campaign_root_lock(root):
        store, ledger = init_campaign_root(root, schedule=schedule, policy=policy)

        # Crash recovery: fence any orphaned in-flight ledger reservations and attempts.
        # Safe because _campaign_root_lock guarantees single-writer ownership of root.
        ledger.fence_all_reserved(reason="crash_recovery")
        store.fail_orphaned_started(reason="crash_recovery")

        existing_by_idx: dict[int, list[AttemptRow]] = {}
        for row in store.list_attempts():
            existing_by_idx.setdefault(row.idx, []).append(row)

        worst_case = policy.pricing.worst_case_reservation_micro()
        lock = threading.Lock()
        stop_event = threading.Event()
        stop_reason_box: list[StopReason] = ["completed"]
        infra_streak_box = [0]
        executed_box = [0]

        def _set_stop(reason: StopReason) -> None:
            with lock:
                if stop_reason_box[0] == "completed":
                    stop_reason_box[0] = reason
                stop_event.set()

        def _run_one_cell(cell: CellSpec) -> None:
            prior = existing_by_idx.get(cell.index, [])
            if any(a.status == "scored" for a in prior):
                return
            next_attempt = len(prior) + 1
            while next_attempt <= max_attempts and not stop_event.is_set():
                snap = ledger.snapshot()
                if (
                    snap.committed_micro + worst_case + policy.budget_guard_micro
                    > policy.limit_micro
                    or snap.request_count >= policy.request_limit
                ):
                    _set_stop("budget_guard")
                    return

                cell_id = (
                    f"{schedule.seal_sha256[:8]}-idx{cell.index:04d}-"
                    f"{cell.harness}-r{cell.repetition}-a{next_attempt}"
                )
                store.mark_started(idx=cell.index, attempt=next_attempt, cell_id=cell_id)
                cell_started = time.monotonic()
                with lock:
                    executed_box[0] += 1

                try:
                    outcome = runner.run_cell(
                        cell=cell,
                        attempt=next_attempt,
                        cell_id=cell_id,
                        ledger=ledger,
                    )
                except BudgetExhaustedError:
                    ledger.fence_cell_reserved(cell_id, reason="budget_guard")
                    store.mark_finished(
                        idx=cell.index,
                        attempt=next_attempt,
                        outcome=CellRunOutcome(
                            status="infra_invalid",
                            reward=None,
                            duration_sec=round(time.monotonic() - cell_started, 3),
                            reason="budget_guard",
                        ),
                    )
                    _set_stop("budget_guard")
                    return
                except Exception as exc:
                    ledger.fence_cell_reserved(
                        cell_id, reason=f"runner_exception:{type(exc).__name__}"
                    )
                    outcome = CellRunOutcome(
                        status="infra_invalid",
                        reward=None,
                        duration_sec=round(time.monotonic() - cell_started, 3),
                        reason=f"runner_exception:{type(exc).__name__}",
                    )
                else:
                    # A runner may return normally while leaving a reservation open; fence it
                    # so worst-case exposure never leaks into active_reserved_micro.
                    ledger.fence_cell_reserved(cell_id, reason="runner_returned_unsettled")

                store.mark_finished(idx=cell.index, attempt=next_attempt, outcome=outcome)
                with lock:
                    if outcome.status == "scored":
                        infra_streak_box[0] = 0
                        return
                    infra_streak_box[0] += 1
                    if infra_streak_box[0] >= infra_streak_limit:
                        if stop_reason_box[0] == "completed":
                            stop_reason_box[0] = "infra_streak"
                        stop_event.set()
                        return
                next_attempt += 1

        if max_workers == 1:
            for cell in schedule.cells:
                if stop_event.is_set():
                    break
                _run_one_cell(cell)
        else:
            pending_cells = [
                cell
                for cell in schedule.cells
                if not any(a.status == "scored" for a in existing_by_idx.get(cell.index, []))
            ]
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                active: set[concurrent.futures.Future[None]] = set()
                cell_iter = iter(pending_cells)
                while True:
                    while len(active) < max_workers and not stop_event.is_set():
                        try:
                            nxt = next(cell_iter)
                        except StopIteration:
                            break
                        active.add(pool.submit(_run_one_cell, nxt))
                    if not active:
                        break
                    done, active = concurrent.futures.wait(
                        active, return_when=concurrent.futures.FIRST_COMPLETED
                    )
                    for fut in done:
                        fut.result()

        matches, mismatches = ledger.reconcile_all()
        all_rows = store.list_attempts()
        scored_cells = len({r.idx for r in all_rows if r.status == "scored"})
        infra_invalid = sum(1 for r in all_rows if r.status == "infra_invalid")
        stop_reason = stop_reason_box[0]
        if stop_reason == "completed" and scored_cells < len(schedule.cells):
            stop_reason = "incomplete"
        store.set_stop_reason(stop_reason)
        store.checkpoint()
        ledger.checkpoint()
        return DispatchResult(
            stop_reason=stop_reason,
            scored_cells=scored_cells,
            total_cells=len(schedule.cells),
            attempts_executed=executed_box[0],
            infra_invalid_count=infra_invalid,
            reconciled_match=matches,
            reconciled_mismatch=mismatches,
        )


def carry_campaign(
    *,
    source_root: Path,
    dest_root: Path,
    dest_schedule: SealedSchedule,
    policy: BudgetPolicy,
    invalidate_predicate: Callable[[CellSpec, AttemptRow], bool] | None = None,
) -> CarryReport:
    """Carry valid scored cells and ALL archived ledger spend across a resealed root.

    Global campaign budget conservation: carries settled/fenced spend from ALL
    source attempts (including infra_invalid and invalidated cells) into the
    destination ledger so reseals cannot reset or leak budget headroom.
    """
    if source_root.resolve() == dest_root.resolve():
        raise ScheduleMismatchError(f"Cannot carry a campaign root into itself ({source_root})")

    with _campaign_source_read_lock(source_root), _campaign_root_lock(dest_root):
        source_schedule = SealedSchedule.load(source_root / "frozen" / "seal.json")
        dest_schedule.verify()
        if source_schedule.schedule_sha256 != dest_schedule.schedule_sha256:
            raise ScheduleMismatchError(
                "Cannot carry across schedules with different schedule_sha256: "
                f"{source_schedule.schedule_sha256} != {dest_schedule.schedule_sha256}"
            )
        if source_schedule.seal_sha256 == dest_schedule.seal_sha256:
            raise ScheduleMismatchError(
                "Cannot carry into a root with identical seal_sha256 "
                f"({dest_schedule.seal_sha256[:12]}...); bump code_version when resealing to avoid cell_id collisions"
            )

        src_attempts = AttemptStore.read_attempts_readonly(
            source_root / "dispatch.sqlite", source_schedule
        )

        cell_by_idx = {c.index: c for c in dest_schedule.cells}
        attempts_by_idx: dict[int, list[AttemptRow]] = {}
        for row in src_attempts:
            attempts_by_idx.setdefault(row.idx, []).append(row)

        winners: list[AttemptRow] = []
        requeued_invalidated = 0
        requeued_unscored = 0

        for cell in dest_schedule.cells:
            rows = attempts_by_idx.get(cell.index, [])
            scored_rows = [r for r in rows if r.status == "scored"]
            if not scored_rows:
                requeued_unscored += 1
                continue
            winner = scored_rows[-1]
            if invalidate_predicate is not None and invalidate_predicate(
                cell_by_idx[cell.index], winner
            ):
                requeued_invalidated += 1
                continue
            winners.append(winner)

        dst_store, dst_ledger = init_campaign_root(dest_root, schedule=dest_schedule, policy=policy)

        # Fail-closed ordering: carry ALL ledger spend FIRST. If budget or policy checks
        # reject the carry, destination dispatch.sqlite stays untouched with zero carried
        # scored cells so subsequent runs can never leak budget headroom.
        copied_ledger_rows = dst_ledger.carry_spend_from_path(source_root / "budget.sqlite")

        # Insert carried scored attempts in one dispatch.sqlite transaction. Ledger and
        # dispatch live in separate SQLite files, so the pair is fail-safe ordered
        # (ledger first) and idempotent on retry rather than one atomic transaction.
        dst_store.insert_carried_attempts_batch(winners, source_label=source_root.name)
        carried_scored = len(winners)
        dst_store.checkpoint()
        dst_ledger.checkpoint()

        report = CarryReport(
            source_root=source_root.name,
            dest_root=dest_root.name,
            schedule_sha256=dest_schedule.schedule_sha256,
            source_seal_sha256=source_schedule.seal_sha256,
            dest_seal_sha256=dest_schedule.seal_sha256,
            carried_scored=carried_scored,
            requeued_invalidated=requeued_invalidated,
            requeued_unscored=requeued_unscored,
            copied_ledger_rows=copied_ledger_rows,
        )
        # Write the marker while still holding the destination flock so no concurrent
        # writer can observe or mutate the root between carry commit and marker write.
        (dest_root / "carried.json").write_text(
            json.dumps(
                {
                    "source_root": report.source_root,
                    "dest_root": report.dest_root,
                    "schedule_sha256": report.schedule_sha256,
                    "source_seal_sha256": report.source_seal_sha256,
                    "dest_seal_sha256": report.dest_seal_sha256,
                    "carried_scored": report.carried_scored,
                    "requeued_invalidated": report.requeued_invalidated,
                    "requeued_unscored": report.requeued_unscored,
                    "copied_ledger_rows": report.copied_ledger_rows,
                },
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return report


def collect_failure_inclusive_records(
    *,
    study_id: str,
    roots: list[Path],
    policy: BudgetPolicy,
) -> list[CellAttemptRecord]:
    """Collect every physical attempt across chronological roots strictly read-only.

    Validates that all roots share the same ``schedule_sha256`` and never mutates
    archived SQLite databases.
    """
    if not roots:
        raise ValueError("roots must be non-empty")

    final_root = roots[-1]
    final_schedule = SealedSchedule.load(final_root / "frozen" / "seal.json")
    final_attempts = AttemptStore.read_attempts_readonly(
        final_root / "dispatch.sqlite", final_schedule
    )
    final_scored_cell_ids = {r.cell_id for r in final_attempts if r.status == "scored"}

    seen_cell_ids: set[str] = set()
    # Pair each record with its root's chronological position so roots that share a
    # basename (e.g. two ``campaign`` dirs under different parents) never collide.
    keyed: list[tuple[int, CellAttemptRecord]] = []

    for root_pos, root in enumerate(roots):
        schedule = SealedSchedule.load(root / "frozen" / "seal.json")
        if schedule.schedule_sha256 != final_schedule.schedule_sha256:
            raise ScheduleMismatchError(
                f"Root {root} schedule_sha256={schedule.schedule_sha256} != "
                f"final root {final_root} schedule_sha256={final_schedule.schedule_sha256}"
            )
        cell_by_idx = {c.index: c for c in schedule.cells}
        attempts = AttemptStore.read_attempts_readonly(root / "dispatch.sqlite", schedule)
        budget_db = root / "budget.sqlite"

        for row in attempts:
            if row.cell_id in seen_cell_ids:
                continue
            seen_cell_ids.add(row.cell_id)
            cell = cell_by_idx[row.idx]
            totals = BudgetLedger.read_cell_totals(budget_db, row.cell_id, policy=policy)
            exported_status: AttemptStatus = (
                "infra_invalid" if row.status == "started" else row.status
            )
            exported_reason = (
                "crash_interrupted"
                if row.status == "started" and row.reason == "in_progress"
                else row.reason
            )
            keyed.append(
                (
                    root_pos,
                    CellAttemptRecord(
                        study_id=study_id,
                        root=root.name,
                        cell_id=row.cell_id,
                        schedule_index=cell.index,
                        task_id=cell.task_id,
                        harness=cell.harness,
                        repetition=cell.repetition,
                        attempt=row.attempt,
                        status=exported_status,
                        is_final_scored=row.cell_id in final_scored_cell_ids,
                        reward=row.reward,
                        duration_sec=row.duration_sec,
                        requests_settled=totals["requests_settled"],
                        requests_fenced=totals["requests_fenced"],
                        reconciled_match=totals["reconciled_match"],
                        reconciled_mismatch=totals["reconciled_mismatch"],
                        input_uncached_tokens=totals["input_uncached_tokens"],
                        cache_read_tokens=totals["cache_read_tokens"],
                        cache_write_tokens=totals["cache_write_tokens"],
                        output_tokens=totals["output_tokens"],
                        settled_cost_micro=totals["settled_cost_micro"],
                        fenced_reserved_micro=totals["fenced_reserved_micro"],
                        reason=exported_reason,
                    ),
                )
            )

    keyed.sort(key=lambda kr: (kr[1].schedule_index, kr[0], kr[1].attempt, kr[1].cell_id))
    return [record for _, record in keyed]
