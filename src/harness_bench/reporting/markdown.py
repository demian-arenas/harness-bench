"""Deterministic JSON, Markdown report, and README block generation."""

from __future__ import annotations

import json
from pathlib import Path

from harness_bench.stats import StudySummary, analyze_study, load_cells_csv


def _fmt_p(p: float | None) -> str:
    if p is None:
        return "p=—"
    if p < 0.001:
        return "p<0.001"
    if p < 0.01:
        return f"p={p:.3f}"
    return f"p={p:.2f}"


def _fmt_signed(val: float, decimals: int) -> str:
    sign = "+" if val >= 0 else "-"
    return f"{sign}{abs(val):.{decimals}f}"


def render_summary_json(summary: StudySummary) -> str:
    """Serialize a StudySummary to deterministic indented JSON."""
    payload = summary.model_dump(mode="json")
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def render_harness_table_md(summary: StudySummary) -> str:
    """Render the failure-inclusive per-harness outcome table in Markdown."""
    lines = [
        "| Harness | Passed | Att | USD | $/att | $/pass | Hours | Med min | Cache | Mtok |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for h in summary.harnesses:
        usd_pass = f"{h.usd_per_pass:.2f}" if h.usd_per_pass is not None else "—"
        lines.append(
            f"| `{h.harness}` | {h.passed_cells}/{h.scored_cells} ({100.0 * h.pass_rate:.1f}%) "
            f"| {h.total_attempts} | {h.settled_usd:.2f} | {h.usd_per_attempt:.3f} | {usd_pass} "
            f"| {h.cell_hours:.1f} | {h.median_minutes:.1f} | {h.cache_read_pct:.1f}% | {h.input_mtok:.1f} |"
        )
    all_usd_pass = f"{summary.usd_per_pass:.2f}" if summary.usd_per_pass is not None else "—"
    lines.append(
        f"| **All** | **{summary.passed_cells}/{summary.scored_cells} ({100.0 * summary.pass_rate:.1f}%)** "
        f"| **{summary.total_attempts}** | **{summary.settled_usd:.2f}** | **{summary.usd_per_attempt:.3f}** "
        f"| **{all_usd_pass}** | **{summary.cell_hours:.1f}** | **{summary.median_minutes:.1f}** "
        f"| **{summary.cache_read_pct:.1f}%** | **{summary.input_mtok:.1f}** |"
    )
    return "\n".join(lines)


def render_pairwise_table_md(summary: StudySummary) -> str:
    """Render the Holm-corrected paired per-task comparison table in Markdown."""
    lines = [
        "| Comparison (`A - B`) | Pass rate (pp, 95% CI, Holm p) | USD/attempt (95% CI, Holm p) | Min/attempt (95% CI, Holm p) | Cache read (pp, Holm p) | MDE (80%) |",
        "|---|---|---|---|---|---:|",
    ]
    for pw in summary.pairwise:
        pr = pw.pass_rate_pp
        us = pw.usd_per_attempt
        mn = pw.minutes_per_attempt
        cr = pw.cache_read_pp
        lines.append(
            f"| `{pw.label}` "
            f"| {_fmt_signed(pr.mean_diff, 1)} [{pr.ci_low:.1f}, {pr.ci_high:.1f}], {_fmt_p(pr.p_holm)} "
            f"| {_fmt_signed(us.mean_diff, 3)} [{us.ci_low:.3f}, {us.ci_high:.3f}], {_fmt_p(us.p_holm)} "
            f"| {_fmt_signed(mn.mean_diff, 2)} [{mn.ci_low:.2f}, {mn.ci_high:.2f}], {_fmt_p(mn.p_holm)} "
            f"| {_fmt_signed(cr.mean_diff, 1)}, {_fmt_p(cr.p_holm)} "
            f"| {pw.pass_rate_mde_pp_80pct:.1f} pp |"
        )
    return "\n".join(lines)


def render_study_report_md(summary: StudySummary, *, title: str) -> str:
    """Render a complete deterministic Markdown study report."""
    lines = [
        f"# {title}",
        "",
        f"- **Study ID:** `{summary.study_id}`",
        f"- **Tasks:** {summary.n_tasks} public tasks ({summary.n_tasks_varying_pass} with varying pass rate, {summary.n_tasks_always_fail} always-0%, {summary.n_tasks_always_pass} always-100%) | **Harnesses:** {summary.n_harnesses}",
        f"- **Final scored cells:** {summary.scored_cells} ({summary.passed_cells} passed, {100.0 * summary.pass_rate:.1f}%)",
        f"- **Failure-inclusive attempts:** {summary.total_attempts} ({summary.infra_invalid_attempts} `infra_invalid`, {summary.rerun_superseded_attempts} superseded reruns)",
        f"- **Ledger accounting:** ${summary.settled_usd:.2f} settled across {summary.requests_settled:,} requests ({summary.reconciled_match:,} rate-card replay `match`, {summary.reconciled_mismatch} `mismatch`); {summary.requests_fenced} fenced requests held at ${summary.fenced_reserved_usd:.2f} worst-case reservations.",
        "",
        "## Failure-Inclusive Outcomes by Harness",
        "",
        render_harness_table_md(summary),
        "",
    ]
    if summary.pairwise:
        lines.extend(
            [
                "## Paired Per-Task Inference (Sign-Flip Permutation + Holm + 95% Bootstrap CI)",
                "",
                render_pairwise_table_md(summary),
                "",
                "*Note:* Aggregate `Cache` above is token-weighted; paired `Cache read (pp)` averages per-attempt cache-read ratios within each task so small-token and large-token tasks carry equal weight in paired inference. `MDE (80%)` is the two-sided Student-$t$ minimum detectable pass-rate difference at 80% power (`df = n_tasks - 1`, family-adjusted alpha).",
                "",
            ]
        )
    return "\n".join(lines)


STUDY_CONFIGS: dict[str, tuple[str, list[tuple[str, str]] | None]] = {
    "study_a_10rep_confirmation": (
        "Study A — 10-Repetition Paired Confirmation (1,011 Scored Cells)",
        [
            ("droid-factory-config", "droid"),
            ("t3-droid", "droid"),
            ("t3-droid", "droid-factory-config"),
        ],
    ),
    "study_b_7harness_sweep": (
        "Study B — 7-Harness Exploratory Sweep (714 Scored Cells)",
        [
            ("omp-practical", "droid"),
            ("droid-factory-config", "droid"),
            ("t3-droid", "droid"),
            ("t3-codex", "droid"),
            ("t3-claude", "droid"),
            ("claude-ng-sdlc", "droid"),
        ],
    ),
}


def analyze_committed_study(studies_dir: Path, study_name: str) -> StudySummary:
    """Load and deterministically analyze one committed study directory."""
    csv_path = studies_dir / study_name / "cells.csv"
    records = load_cells_csv(csv_path)
    _, pairs = STUDY_CONFIGS.get(study_name, (study_name, None))
    return analyze_study(records, study_id=study_name, pairs=pairs)


def render_readme_blocks(studies_dir: Path) -> dict[str, str]:
    """Generate deterministic Markdown snippets embedded into README.md."""
    blocks: dict[str, str] = {}
    a_csv = studies_dir / "study_a_10rep_confirmation" / "cells.csv"
    if a_csv.exists():
        summary_a = analyze_committed_study(studies_dir, "study_a_10rep_confirmation")
        blocks["study_a_outcomes"] = render_harness_table_md(summary_a)
        blocks["study_a_pairwise"] = render_pairwise_table_md(summary_a)
    b_csv = studies_dir / "study_b_7harness_sweep" / "cells.csv"
    if b_csv.exists():
        summary_b = analyze_committed_study(studies_dir, "study_b_7harness_sweep")
        blocks["study_b_outcomes"] = render_harness_table_md(summary_b)
    return blocks
