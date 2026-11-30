"""Failure-inclusive study aggregation and paired harness comparisons."""

from __future__ import annotations

import csv
import statistics
import tomllib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from harness_bench.domain import MICRO_USD_PER_USD, CellAttemptRecord

from .inference import (
    PairedTestResult,
    bootstrap_mean_ci,
    holm_bonferroni,
    minimum_detectable_effect,
    paired_sign_flip_permutation,
    paired_student_t_ci,
)


class HarnessSummary(BaseModel):
    """Failure-inclusive empirical summary for one harness configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    harness: str
    scored_cells: int
    passed_cells: int
    pass_rate: float
    total_attempts: int
    infra_invalid_attempts: int
    rerun_superseded_attempts: int
    settled_usd: float
    pass_only_settled_usd: float
    fenced_reserved_usd: float
    usd_per_attempt: float
    usd_per_scored_cell: float
    usd_per_pass: float | None
    pass_only_usd_per_pass: float | None
    cell_hours: float
    median_minutes: float
    input_mtok: float
    output_mtok: float
    cache_read_pct: float
    requests_settled: int
    requests_fenced: int
    reconciled_match: int
    reconciled_mismatch: int


class StratifiedGroupSummary(BaseModel):
    """Stratified pass-rate breakdown for one grader subset (e.g., verifier vs. llm-judged)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    group: str
    n_tasks: int
    scored_cells: int
    passed_cells: int
    pass_rate: float
    harnesses: tuple[HarnessSummary, ...]


class PairwiseComparison(BaseModel):
    """Paired task-blocked comparison between harness_a and harness_b (a - b)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    harness_a: str
    harness_b: str
    label: str
    pass_rate_pp: PairedTestResult
    usd_per_attempt: PairedTestResult
    minutes_per_attempt: PairedTestResult
    cache_read_pp: PairedTestResult
    pass_rate_mde_pp_80pct: float


class StudySummary(BaseModel):
    """Complete deterministic analysis output for one empirical study."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    study_id: str
    n_tasks: int
    n_tasks_varying_pass: int
    n_tasks_always_fail: int
    n_tasks_always_pass: int
    n_harnesses: int
    scored_cells: int
    passed_cells: int
    pass_rate: float
    total_attempts: int
    infra_invalid_attempts: int
    rerun_superseded_attempts: int
    settled_usd: float
    fenced_reserved_usd: float
    usd_per_attempt: float
    usd_per_scored_cell: float
    usd_per_pass: float | None
    cell_hours: float
    median_minutes: float
    input_mtok: float
    output_mtok: float
    cache_read_pct: float
    requests_settled: int
    requests_fenced: int
    reconciled_match: int
    reconciled_mismatch: int
    harnesses: tuple[HarnessSummary, ...]
    pairwise: tuple[PairwiseComparison, ...]
    stratified_by_grader: tuple[StratifiedGroupSummary, ...] = ()


def load_task_graders(path: Path) -> dict[str, str]:
    """Load ``task_id -> grader`` mapping from a ``tasks.toml`` manifest."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for entry in raw.get("tasks", []):
        out[str(entry["id"])] = str(entry["grader"])
    return out


def load_cells_csv(path: Path) -> list[CellAttemptRecord]:
    """Load sanitized cell-level attempt records from CSV."""
    records: list[CellAttemptRecord] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            reward_raw = row["reward"].strip()
            records.append(
                CellAttemptRecord(
                    study_id=row["study_id"],
                    root=row["root"],
                    cell_id=row["cell_id"],
                    schedule_index=int(row["schedule_index"]),
                    task_id=row["task_id"],
                    harness=row["harness"],
                    repetition=int(row["repetition"]),
                    attempt=int(row["attempt"]),
                    status=row["status"],  # type: ignore[arg-type]
                    is_final_scored=row["is_final_scored"].strip().lower() == "true",
                    reward=float(reward_raw) if reward_raw != "" else None,
                    duration_sec=float(row["duration_sec"]),
                    requests_settled=int(row["requests_settled"]),
                    requests_fenced=int(row["requests_fenced"]),
                    reconciled_match=int(row["reconciled_match"]),
                    reconciled_mismatch=int(row["reconciled_mismatch"]),
                    input_uncached_tokens=int(row["input_uncached_tokens"]),
                    cache_read_tokens=int(row["cache_read_tokens"]),
                    cache_write_tokens=int(row["cache_write_tokens"]),
                    output_tokens=int(row["output_tokens"]),
                    settled_cost_micro=int(row["settled_cost_micro"]),
                    fenced_reserved_micro=int(row["fenced_reserved_micro"]),
                    reason=row.get("reason", ""),
                )
            )
    return records


def write_cells_csv(path: Path, records: Sequence[CellAttemptRecord]) -> None:
    """Write sanitized cell-level attempt records deterministically to CSV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "study_id",
        "root",
        "cell_id",
        "schedule_index",
        "task_id",
        "harness",
        "repetition",
        "attempt",
        "status",
        "is_final_scored",
        "reward",
        "duration_sec",
        "requests_settled",
        "requests_fenced",
        "reconciled_match",
        "reconciled_mismatch",
        "input_uncached_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "output_tokens",
        "settled_cost_micro",
        "fenced_reserved_micro",
        "reason",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            writer.writerow(
                {
                    "study_id": r.study_id,
                    "root": r.root,
                    "cell_id": r.cell_id,
                    "schedule_index": r.schedule_index,
                    "task_id": r.task_id,
                    "harness": r.harness,
                    "repetition": r.repetition,
                    "attempt": r.attempt,
                    "status": r.status,
                    "is_final_scored": "true" if r.is_final_scored else "false",
                    "reward": "" if r.reward is None else f"{r.reward:.6g}",
                    "duration_sec": f"{r.duration_sec:.3f}",
                    "requests_settled": r.requests_settled,
                    "requests_fenced": r.requests_fenced,
                    "reconciled_match": r.reconciled_match,
                    "reconciled_mismatch": r.reconciled_mismatch,
                    "input_uncached_tokens": r.input_uncached_tokens,
                    "cache_read_tokens": r.cache_read_tokens,
                    "cache_write_tokens": r.cache_write_tokens,
                    "output_tokens": r.output_tokens,
                    "settled_cost_micro": r.settled_cost_micro,
                    "fenced_reserved_micro": r.fenced_reserved_micro,
                    "reason": r.reason,
                }
            )


def _summarize_group(label: str, records: Sequence[CellAttemptRecord]) -> HarnessSummary:
    final_scored = [r for r in records if r.is_final_scored]
    passed = [r for r in final_scored if (r.reward or 0.0) >= 0.5]
    infra_invalid = sum(1 for r in records if r.status == "infra_invalid")
    rerun_superseded = sum(1 for r in records if r.status == "scored" and not r.is_final_scored)
    total_attempts = len(records)

    settled_micro = sum(r.settled_cost_micro for r in records)
    pass_only_micro = sum(r.settled_cost_micro for r in passed)
    fenced_micro = sum(r.fenced_reserved_micro for r in records)

    settled_usd = settled_micro / MICRO_USD_PER_USD
    pass_only_usd = pass_only_micro / MICRO_USD_PER_USD
    fenced_usd = fenced_micro / MICRO_USD_PER_USD

    scored_n = len(final_scored)
    passed_n = len(passed)
    pass_rate = passed_n / scored_n if scored_n > 0 else 0.0

    durations_min = [r.duration_sec / 60.0 for r in records]
    cell_hours = sum(r.duration_sec for r in records) / 3600.0
    median_min = statistics.median(durations_min) if durations_min else 0.0

    input_total = sum(r.input_total_tokens for r in records)
    cache_read = sum(r.cache_read_tokens for r in records)
    output_total = sum(r.output_tokens for r in records)

    return HarnessSummary(
        harness=label,
        scored_cells=scored_n,
        passed_cells=passed_n,
        pass_rate=pass_rate,
        total_attempts=total_attempts,
        infra_invalid_attempts=infra_invalid,
        rerun_superseded_attempts=rerun_superseded,
        settled_usd=settled_usd,
        pass_only_settled_usd=pass_only_usd,
        fenced_reserved_usd=fenced_usd,
        usd_per_attempt=settled_usd / total_attempts if total_attempts > 0 else 0.0,
        usd_per_scored_cell=settled_usd / scored_n if scored_n > 0 else 0.0,
        usd_per_pass=settled_usd / passed_n if passed_n > 0 else None,
        pass_only_usd_per_pass=pass_only_usd / passed_n if passed_n > 0 else None,
        cell_hours=cell_hours,
        median_minutes=median_min,
        input_mtok=input_total / 1_000_000.0,
        output_mtok=output_total / 1_000_000.0,
        cache_read_pct=(100.0 * cache_read / input_total) if input_total > 0 else 0.0,
        requests_settled=sum(r.requests_settled for r in records),
        requests_fenced=sum(r.requests_fenced for r in records),
        reconciled_match=sum(r.reconciled_match for r in records),
        reconciled_mismatch=sum(r.reconciled_mismatch for r in records),
    )


def _per_task_metrics(
    records: Sequence[CellAttemptRecord],
) -> dict[str, dict[str, float | None]]:
    """Compute failure-inclusive per-task means for one harness.

    Note on cache_read_pp: computed as the unweighted mean across attempts with
    input tokens per task, so small-token tasks carry equal weight to
    compile-heavy tasks in paired inference (whereas the aggregate summary table
    reports token-weighted cache read percentage). Tasks with zero input tokens
    across all attempts return ``None`` and are excluded from paired cache
    differences rather than coerced to ``0.0``.
    """
    by_task: dict[str, list[CellAttemptRecord]] = defaultdict(list)
    for r in records:
        by_task[r.task_id].append(r)

    out: dict[str, dict[str, float | None]] = {}
    for task_id, task_rows in by_task.items():
        final_rows = [r for r in task_rows if r.is_final_scored]
        if not final_rows:
            continue
        pass_pct = (
            100.0 * sum(1.0 for r in final_rows if (r.reward or 0.0) >= 0.5) / len(final_rows)
        )
        usd_per_att = (
            sum(r.settled_cost_micro for r in task_rows) / MICRO_USD_PER_USD / len(task_rows)
        )
        min_per_att = sum(r.duration_sec for r in task_rows) / 60.0 / len(task_rows)
        attempt_cache_pcts = [
            100.0 * r.cache_read_tokens / r.input_total_tokens
            for r in task_rows
            if r.input_total_tokens > 0
        ]
        cache_pct: float | None = (
            sum(attempt_cache_pcts) / len(attempt_cache_pcts) if attempt_cache_pcts else None
        )
        out[task_id] = {
            "pass_pp": pass_pct,
            "usd_per_attempt": usd_per_att,
            "min_per_attempt": min_per_att,
            "cache_read_pp": cache_pct,
        }
    return out


def analyze_study(
    records: Sequence[CellAttemptRecord],
    *,
    study_id: str | None = None,
    pairs: Sequence[tuple[str, str]] | None = None,
    baseline: str | None = None,
    task_graders: Mapping[str, str] | None = None,
    seed: int = 20261115,
    n_permutations: int = 20_000,
    n_bootstrap: int = 10_000,
) -> StudySummary:
    """Run failure-inclusive aggregation and Holm-corrected paired inference."""
    if not records:
        raise ValueError("records must be non-empty")

    resolved_study_id = study_id or records[0].study_id
    by_harness: dict[str, list[CellAttemptRecord]] = defaultdict(list)
    for r in records:
        by_harness[r.harness].append(r)

    harness_summaries = [_summarize_group(h, rows) for h, rows in by_harness.items()]
    harness_summaries.sort(key=lambda s: (-s.pass_rate, s.usd_per_attempt, s.harness))

    overall = _summarize_group("All", records)
    tasks = sorted({r.task_id for r in records})

    # Task difficulty stratification (floor/ceiling vs varying pass rate)
    rewards_by_task: dict[str, list[float]] = defaultdict(list)
    for r in records:
        if r.is_final_scored:
            rewards_by_task[r.task_id].append(1.0 if (r.reward or 0.0) >= 0.5 else 0.0)
    always_fail = sum(1 for rs in rewards_by_task.values() if rs and all(x == 0.0 for x in rs))
    always_pass = sum(1 for rs in rewards_by_task.values() if rs and all(x == 1.0 for x in rs))
    varying_pass = len(rewards_by_task) - always_fail - always_pass

    # Deterministic pair selection (never silently guesses an alphabetical baseline for >4 harnesses)
    if pairs is not None:
        pairs_list = list(pairs)
    else:
        sorted_names = sorted(by_harness)
        if baseline is not None:
            if baseline not in by_harness:
                raise ValueError(f"Unknown baseline harness: {baseline!r}")
            pairs_list = [(h, baseline) for h in sorted_names if h != baseline]
        elif len(sorted_names) <= 4:
            pairs_list = [
                (sorted_names[j], sorted_names[i])
                for i in range(len(sorted_names))
                for j in range(i + 1, len(sorted_names))
            ]
        else:
            raise ValueError(
                f"Ambiguous pairwise baseline for {len(sorted_names)} harnesses "
                f"({', '.join(sorted_names)}); pass explicit --baseline or pairs."
            )

    task_metrics = {h: _per_task_metrics(rows) for h, rows in by_harness.items()}

    raw_results: list[
        tuple[
            str,
            str,
            PairedTestResult,
            PairedTestResult,
            PairedTestResult,
            PairedTestResult,
            float,
        ]
    ] = []

    for pair_idx, (ha, hb) in enumerate(pairs_list):
        if ha not in task_metrics or hb not in task_metrics:
            continue
        shared_tasks = sorted(set(task_metrics[ha]) & set(task_metrics[hb]))
        if not shared_tasks:
            continue

        metric_results: dict[str, PairedTestResult] = {}
        pass_diffs: list[float] = []
        for metric_idx, metric_key in enumerate(
            ("pass_pp", "usd_per_attempt", "min_per_attempt", "cache_read_pp")
        ):
            diffs: list[float] = []
            for t in shared_tasks:
                va = task_metrics[ha][t][metric_key]
                vb = task_metrics[hb][t][metric_key]
                if va is None or vb is None:
                    continue
                diffs.append(va - vb)
            if metric_key == "pass_pp":
                pass_diffs = diffs
            pair_seed = seed + pair_idx * 97 + metric_idx * 13
            if not diffs:
                metric_results[metric_key] = PairedTestResult(
                    n_tasks=0,
                    mean_diff=0.0,
                    ci_low=0.0,
                    ci_high=0.0,
                    p_value=1.0,
                    p_holm=None,
                    exact=True,
                )
                continue
            p_val, is_exact = paired_sign_flip_permutation(
                diffs, n_resamples=n_permutations, seed=pair_seed
            )
            ci_lo, ci_hi = bootstrap_mean_ci(
                diffs, confidence=0.95, n_resamples=n_bootstrap, seed=pair_seed + 1
            )
            t_lo, t_hi = paired_student_t_ci(diffs, confidence=0.95, n_comparisons=1)
            bonf_lo, bonf_hi = paired_student_t_ci(
                diffs, confidence=0.95, n_comparisons=max(1, len(pairs_list))
            )
            metric_results[metric_key] = PairedTestResult(
                n_tasks=len(diffs),
                mean_diff=sum(diffs) / len(diffs),
                ci_low=ci_lo,
                ci_high=ci_hi,
                t_ci_low=t_lo,
                t_ci_high=t_hi,
                bonferroni_ci_low=bonf_lo,
                bonferroni_ci_high=bonf_hi,
                p_value=p_val,
                p_holm=None,
                exact=is_exact,
            )

        std_pass = statistics.stdev(pass_diffs) if len(pass_diffs) > 1 else 0.0
        mde_pp = (
            minimum_detectable_effect(
                paired_std=std_pass,
                n_tasks=len(shared_tasks),
                alpha=0.05,
                power=0.80,
                n_comparisons=max(1, len(pairs_list)),
            )
            if len(shared_tasks) > 1
            else 0.0
        )
        raw_results.append(
            (
                ha,
                hb,
                metric_results["pass_pp"],
                metric_results["usd_per_attempt"],
                metric_results["min_per_attempt"],
                metric_results["cache_read_pp"],
                mde_pp,
            )
        )

    pass_holm = holm_bonferroni([r[2].p_value for r in raw_results])
    usd_holm = holm_bonferroni([r[3].p_value for r in raw_results])
    min_holm = holm_bonferroni([r[4].p_value for r in raw_results])
    cache_holm = holm_bonferroni([r[5].p_value for r in raw_results])

    pairwise_out = tuple(
        PairwiseComparison(
            harness_a=ha,
            harness_b=hb,
            label=f"{ha} - {hb}",
            pass_rate_pp=p_res.model_copy(update={"p_holm": pass_holm[i]}),
            usd_per_attempt=u_res.model_copy(update={"p_holm": usd_holm[i]}),
            minutes_per_attempt=m_res.model_copy(update={"p_holm": min_holm[i]}),
            cache_read_pp=c_res.model_copy(update={"p_holm": cache_holm[i]}),
            pass_rate_mde_pp_80pct=mde_pp,
        )
        for i, (ha, hb, p_res, u_res, m_res, c_res, mde_pp) in enumerate(raw_results)
    )

    stratified_groups: list[StratifiedGroupSummary] = []
    if task_graders:
        harness_order = [hs.harness for hs in harness_summaries]
        records_by_grader: dict[str, list[CellAttemptRecord]] = defaultdict(list)
        for r in records:
            grader = task_graders.get(r.task_id)
            if grader is not None:
                records_by_grader[grader].append(r)
        preferred_order = ["verifier", "llm-judged"]
        ordered_graders = [g for g in preferred_order if g in records_by_grader] + sorted(
            g for g in records_by_grader if g not in preferred_order
        )
        for grader in ordered_graders:
            g_records = records_by_grader[grader]
            g_overall = _summarize_group(grader, g_records)
            g_by_harness: dict[str, list[CellAttemptRecord]] = defaultdict(list)
            for r in g_records:
                g_by_harness[r.harness].append(r)
            g_harnesses = tuple(
                _summarize_group(h, g_by_harness[h]) for h in harness_order if h in g_by_harness
            )
            stratified_groups.append(
                StratifiedGroupSummary(
                    group=grader,
                    n_tasks=len({r.task_id for r in g_records}),
                    scored_cells=g_overall.scored_cells,
                    passed_cells=g_overall.passed_cells,
                    pass_rate=g_overall.pass_rate,
                    harnesses=g_harnesses,
                )
            )

    return StudySummary(
        study_id=resolved_study_id,
        n_tasks=len(tasks),
        n_tasks_varying_pass=varying_pass,
        n_tasks_always_fail=always_fail,
        n_tasks_always_pass=always_pass,
        n_harnesses=len(harness_summaries),
        scored_cells=overall.scored_cells,
        passed_cells=overall.passed_cells,
        pass_rate=overall.pass_rate,
        total_attempts=overall.total_attempts,
        infra_invalid_attempts=overall.infra_invalid_attempts,
        rerun_superseded_attempts=overall.rerun_superseded_attempts,
        settled_usd=overall.settled_usd,
        fenced_reserved_usd=overall.fenced_reserved_usd,
        usd_per_attempt=overall.usd_per_attempt,
        usd_per_scored_cell=overall.usd_per_scored_cell,
        usd_per_pass=overall.usd_per_pass,
        cell_hours=overall.cell_hours,
        median_minutes=overall.median_minutes,
        input_mtok=overall.input_mtok,
        output_mtok=overall.output_mtok,
        cache_read_pct=overall.cache_read_pct,
        requests_settled=overall.requests_settled,
        requests_fenced=overall.requests_fenced,
        reconciled_match=overall.reconciled_match,
        reconciled_mismatch=overall.reconciled_mismatch,
        harnesses=tuple(harness_summaries),
        pairwise=pairwise_out,
        stratified_by_grader=tuple(stratified_groups),
    )
