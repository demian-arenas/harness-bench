"""Crash-safe SQLite attempt dispatcher, retry guards, and lossless carry."""

from .engine import (
    AttemptRow,
    AttemptStore,
    CarryReport,
    CellRunner,
    CellRunOutcome,
    DispatchError,
    DispatchResult,
    ScheduleMismatchError,
    StopReason,
    carry_campaign,
    collect_failure_inclusive_records,
    init_campaign_root,
    run_campaign,
)

__all__ = [
    "AttemptRow",
    "AttemptStore",
    "CarryReport",
    "CellRunOutcome",
    "CellRunner",
    "DispatchError",
    "DispatchResult",
    "ScheduleMismatchError",
    "StopReason",
    "carry_campaign",
    "collect_failure_inclusive_records",
    "init_campaign_root",
    "run_campaign",
]
