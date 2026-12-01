"""Command-line interface (`harness-bench`) for harness-bench."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path

from harness_bench.dispatch import (
    CampaignLockError,
    CellRunner,
    carry_campaign,
    collect_failure_inclusive_records,
    run_campaign,
)
from harness_bench.domain import BudgetPolicy, PricingTier
from harness_bench.fixtures import DeterministicFixtureRunner
from harness_bench.reporting import (
    STUDY_CONFIGS,
    analyze_committed_study,
    render_html_report,
    render_readme_blocks,
    render_study_report_md,
    render_summary_json,
)
from harness_bench.runners import OpenAIHttpConfig, OpenAIHttpRunner
from harness_bench.schedule import SealedSchedule, build_sealed_schedule
from harness_bench.stats import analyze_study, load_cells_csv, load_task_graders, write_cells_csv

MARKER_RE = re.compile(
    r"(<!-- BEGIN:GENERATED:(?P<name>[a-z0-9_-]+) -->\n)(?P<body>.*?)(<!-- END:GENERATED:(?P=name) -->)",
    re.DOTALL,
)


def _load_default_pricing(studies_dir: Path, pricing_toml: Path | None = None) -> PricingTier:
    if pricing_toml is not None:
        return PricingTier.from_toml(pricing_toml)
    toml_path = studies_dir / "pricing_table.toml"
    if toml_path.exists():
        return PricingTier.from_toml(toml_path)
    return PricingTier()


def _usd_arg(text: str) -> Decimal:
    """Parse a non-negative, finite USD amount exactly (no binary float rounding)."""
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"invalid USD amount: {text!r}") from exc
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError(f"USD amount must be finite and >= 0: {text!r}")
    return value


def _usd_to_micro(value: Decimal) -> int:
    return int((value * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))


def _policy_from_args(args: argparse.Namespace) -> BudgetPolicy:
    pricing = _load_default_pricing(Path("studies"), getattr(args, "pricing_toml", None))
    return BudgetPolicy(
        limit_micro=_usd_to_micro(args.limit_usd),
        budget_guard_micro=_usd_to_micro(args.guard_usd),
        request_limit=int(args.request_limit),
        pricing=pricing,
    )


def _update_readme_blocks(readme_path: Path, studies_dir: Path) -> int:
    blocks = render_readme_blocks(studies_dir)
    text = readme_path.read_text(encoding="utf-8")
    replaced = 0

    def _repl(match: re.Match[str]) -> str:
        nonlocal replaced
        name = match.group("name")
        if name not in blocks:
            return match.group(0)
        replaced += 1
        return f"{match.group(1)}{blocks[name]}\n{match.group(4)}"

    updated = MARKER_RE.sub(_repl, text)
    readme_path.write_text(updated, encoding="utf-8")
    return replaced


def _cmd_schedule(args: argparse.Namespace) -> int:
    tasks = [t.strip() for t in args.tasks.split(",") if t.strip()]
    harnesses = [h.strip() for h in args.harnesses.split(",") if h.strip()]
    sealed = build_sealed_schedule(
        tasks=tasks,
        harnesses=harnesses,
        repetitions=args.repetitions,
        seed=args.seed,
        code_version=args.code_version,
    )
    sealed.save(args.output)
    print(
        f"Sealed {len(sealed.cells)} cells ({len(sealed.tasks)} tasks x "
        f"{len(sealed.harnesses)} harnesses x {sealed.repetitions} reps) -> {args.output}"
    )
    print(f"schedule_sha256={sealed.schedule_sha256}")
    print(f"seal_sha256={sealed.seal_sha256}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    schedule = SealedSchedule.load(args.seal)
    policy = _policy_from_args(args)
    runner: CellRunner
    if args.runner == "fixture":
        runner = DeterministicFixtureRunner()
    elif args.runner == "openai-http":
        cfg = OpenAIHttpConfig.from_env(dotenv_path=args.dotenv)
        pass_marker: str | None = args.pass_marker
        runner = OpenAIHttpRunner(
            cfg,
            grader=(
                (lambda _cell, text: 1.0 if pass_marker in text else 0.0)
                if pass_marker is not None
                else (lambda _cell, text: 1.0 if text.strip() else 0.0)
            ),
        )
    else:
        raise ValueError(f"Unsupported runner: {args.runner!r}")

    result = run_campaign(
        args.root,
        schedule=schedule,
        policy=policy,
        runner=runner,
        infra_streak_limit=args.infra_streak_limit,
        max_attempts=args.max_attempts,
        max_workers=args.max_workers,
    )
    print(
        f"Campaign {args.root} finished with stop_reason={result.stop_reason}: "
        f"{result.scored_cells}/{result.total_cells} scored, "
        f"{result.attempts_executed} attempts executed, "
        f"{result.infra_invalid_count} infra_invalid, "
        f"{result.reconciled_match} match / {result.reconciled_mismatch} mismatch."
    )
    return 0


def _cmd_carry(args: argparse.Namespace) -> int:
    dest_schedule = SealedSchedule.load(args.dest_seal)
    policy = _policy_from_args(args)
    report = carry_campaign(
        source_root=args.source_root,
        dest_root=args.dest_root,
        dest_schedule=dest_schedule,
        policy=policy,
    )
    print(
        f"Carried {report.carried_scored} scored cells and {report.copied_ledger_rows} ledger rows "
        f"from {report.source_root} -> {report.dest_root} "
        f"({report.requeued_unscored} unscored, {report.requeued_invalidated} invalidated requeued)."
    )
    return 0


def _cmd_collect(args: argparse.Namespace) -> int:
    roots = [Path(p.strip()) for p in args.roots.split(",") if p.strip()]
    pricing = _load_default_pricing(Path("studies"), args.pricing_toml)
    policy = BudgetPolicy(
        limit_micro=10**12,
        budget_guard_micro=0,
        request_limit=10**9,
        pricing=pricing,
    )
    records = collect_failure_inclusive_records(
        study_id=args.study_id,
        roots=roots,
        policy=policy,
    )
    write_cells_csv(args.output, records)
    scored = sum(1 for r in records if r.is_final_scored)
    print(
        f"Collected {len(records)} attempt records ({scored} final scored) "
        f"across {len(roots)} root(s) -> {args.output}"
    )
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    records = load_cells_csv(args.cells)
    tasks_toml: Path | None = args.tasks_toml
    if tasks_toml is None:
        sibling = args.cells.resolve().parent.parent / "tasks.toml"
        if sibling.exists():
            tasks_toml = sibling
    task_graders = load_task_graders(tasks_toml) if tasks_toml is not None else None
    try:
        summary = analyze_study(
            records,
            study_id=args.study_id,
            baseline=args.baseline,
            task_graders=task_graders,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out_dir: Path = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(render_summary_json(summary), encoding="utf-8")
    (out_dir / "report.md").write_text(
        render_study_report_md(summary, title=f"Study Report — {summary.study_id}"),
        encoding="utf-8",
    )
    render_html_report(
        study_a=summary,
        study_b=None,
        output_dir=out_dir,
        title=f"Study Report — {summary.study_id}",
    )
    print(
        f"Analyzed {summary.scored_cells} scored cells ({summary.total_attempts} attempts) -> {out_dir}"
    )
    return 0


def _cmd_verify_studies(args: argparse.Namespace) -> int:
    studies_dir: Path = args.studies_dir
    if not studies_dir.exists():
        print("No studies directory found; skipping verify-studies.")
        return 0

    study_dirs = [name for name in STUDY_CONFIGS if (studies_dir / name / "cells.csv").exists()]
    if not study_dirs:
        print("No committed study CSVs found; skipping verify-studies.")
        return 0

    # Validate pricing_table.toml parses and matches bounds
    _load_default_pricing(studies_dir)

    mismatches: list[str] = []
    summaries = {}
    for name in study_dirs:
        title, _ = STUDY_CONFIGS[name]
        summary = analyze_committed_study(studies_dir, name)
        summaries[name] = summary
        expected_json = render_summary_json(summary)
        expected_md = render_study_report_md(summary, title=title)

        json_path = studies_dir / name / "summary.json"
        md_path = studies_dir / name / "report.md"

        if args.write:
            json_path.write_text(expected_json, encoding="utf-8")
            md_path.write_text(expected_md, encoding="utf-8")
            print(
                f"Generated {name}: {summary.scored_cells} scored / {summary.total_attempts} attempts, "
                f"${summary.settled_usd:.2f} settled, ${summary.fenced_reserved_usd:.2f} fenced."
            )
        else:
            if not json_path.exists() or json_path.read_text(encoding="utf-8") != expected_json:
                mismatches.append(f"{json_path} drifted from deterministic CLI output")
            if not md_path.exists() or md_path.read_text(encoding="utf-8") != expected_md:
                mismatches.append(f"{md_path} drifted from deterministic CLI output")

    # Also verify docs/assets SVG & HTML byte-for-byte if present
    assets_dir = studies_dir.parent / "docs" / "assets"
    if "study_a_10rep_confirmation" in summaries and (args.write or assets_dir.exists()):
        summary_a = summaries["study_a_10rep_confirmation"]
        summary_b = summaries.get("study_b_7harness_sweep")
        if args.write:
            render_html_report(study_a=summary_a, study_b=summary_b, output_dir=assets_dir)
            print(f"Generated SVG/HTML assets in {assets_dir}.")
        elif assets_dir.exists():
            with tempfile.TemporaryDirectory() as tmp:
                tmp_dir = Path(tmp)
                render_html_report(study_a=summary_a, study_b=summary_b, output_dir=tmp_dir)
                for fname in (
                    "report.html",
                    "study_a_paired_ci.svg",
                    "study_a_cost_decomposition.svg",
                    "study_b_frontier.svg",
                ):
                    expected_f = tmp_dir / fname
                    actual_f = assets_dir / fname
                    if expected_f.exists() and (
                        not actual_f.exists()
                        or actual_f.read_text(encoding="utf-8")
                        != expected_f.read_text(encoding="utf-8")
                    ):
                        mismatches.append(f"{actual_f} drifted from deterministic chart output")

    if args.write_readme:
        readme_path = studies_dir.parent / "README.md"
        count = _update_readme_blocks(readme_path, studies_dir)
        print(f"Updated {count} generated README block(s) in {readme_path}.")

    if mismatches:
        for err in mismatches:
            print(f"[DRIFT] {err}")
        print("Run `uv run harness-bench verify-studies --write --write-readme` to regenerate.")
        return 1

    if not args.write:
        print(f"Verified {len(study_dirs)} studies and SVG/HTML assets byte-for-byte with 0 drift.")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    studies_dir: Path = args.studies_dir
    out_dir: Path = args.output_dir
    summary_a = analyze_committed_study(studies_dir, "study_a_10rep_confirmation")
    summary_b_path = studies_dir / "study_b_7harness_sweep" / "cells.csv"
    summary_b = (
        analyze_committed_study(studies_dir, "study_b_7harness_sweep")
        if summary_b_path.exists()
        else None
    )
    report_path = render_html_report(
        study_a=summary_a,
        study_b=summary_b,
        output_dir=out_dir,
    )
    print(f"Generated self-contained HTML + SVG report -> {report_path}")
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    out_dir: Path = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    studies_dir = Path("studies")

    tasks = [f"demo-task-{i:02d}" for i in range(1, 13)]
    harnesses = ["stock", "config-v2", "wrapper-acp"]
    repetitions = 5
    seed = 20261115
    policy = BudgetPolicy(
        limit_micro=200_000_000,
        budget_guard_micro=5_000_000,
        request_limit=10_000,
        pricing=_load_default_pricing(studies_dir),
    )

    sched_v1 = build_sealed_schedule(
        tasks=tasks,
        harnesses=harnesses,
        repetitions=repetitions,
        seed=seed,
        code_version="demo-v1-buggy",
    )
    root_a1 = out_dir / "fixture-campaign-attempt1"
    root_final = out_dir / "fixture-campaign"
    shutil.rmtree(root_a1, ignore_errors=True)
    shutil.rmtree(root_final, ignore_errors=True)
    res1 = run_campaign(
        root_a1,
        schedule=sched_v1,
        policy=policy,
        runner=DeterministicFixtureRunner(
            reject_repetition_gt=3,
            fence_on_cell=("demo-task-03", 2),
        ),
        infra_streak_limit=3,
    )

    sched_v2 = build_sealed_schedule(
        tasks=tasks,
        harnesses=harnesses,
        repetitions=repetitions,
        seed=seed,
        code_version="demo-v2-fixed",
    )
    carry_rep = carry_campaign(
        source_root=root_a1,
        dest_root=root_final,
        dest_schedule=sched_v2,
        policy=policy,
    )

    res2 = run_campaign(
        root_final,
        schedule=sched_v2,
        policy=policy,
        runner=DeterministicFixtureRunner(reject_repetition_gt=None),
        infra_streak_limit=3,
        max_workers=4,
    )

    records = collect_failure_inclusive_records(
        study_id="offline-fixture-demo",
        roots=[root_a1, root_final],
        policy=policy,
    )
    write_cells_csv(out_dir / "fixture_cells.csv", records)
    demo_summary = analyze_study(
        records,
        study_id="offline-fixture-demo",
        pairs=[
            ("config-v2", "stock"),
            ("wrapper-acp", "stock"),
            ("wrapper-acp", "config-v2"),
        ],
    )
    (out_dir / "fixture_summary.json").write_text(
        render_summary_json(demo_summary), encoding="utf-8"
    )
    (out_dir / "fixture_report.md").write_text(
        render_study_report_md(demo_summary, title="Offline Fixture Campaign Demo"),
        encoding="utf-8",
    )
    fixture_html = render_html_report(
        study_a=demo_summary,
        study_b=None,
        output_dir=out_dir / "fixture-html",
        title="Offline Fixture Campaign Demo",
    )

    print("=== Offline Fixture Campaign Demo ($0, 0 API keys) ===")
    print(
        f"  Attempt 1 halted cleanly on '{res1.stop_reason}': "
        f"{res1.scored_cells}/{res1.total_cells} scored, {res1.infra_invalid_count} infra_invalid"
    )
    print(
        f"  Resealed schedule_sha256={sched_v2.schedule_sha256[:12]}... -> "
        f"carried {carry_rep.carried_scored} cells & {carry_rep.copied_ledger_rows} ledger rows"
    )
    print(
        f"  Final run '{res2.stop_reason}' (4 workers): {res2.scored_cells}/{res2.total_cells} scored, "
        f"{res2.reconciled_match} rate-card match / {res2.reconciled_mismatch} mismatch"
    )
    print(
        f"  Failure-inclusive totals: {demo_summary.total_attempts} attempts, "
        f"${demo_summary.settled_usd:.2f} settled, ${demo_summary.fenced_reserved_usd:.2f} fenced"
    )
    print(f"  Fixture HTML/SVG report: {fixture_html}")

    if (studies_dir / "study_a_10rep_confirmation" / "cells.csv").exists():
        summary_a = analyze_committed_study(studies_dir, "study_a_10rep_confirmation")
        summary_b = (
            analyze_committed_study(studies_dir, "study_b_7harness_sweep")
            if (studies_dir / "study_b_7harness_sweep" / "cells.csv").exists()
            else None
        )
        studies_html = render_html_report(
            study_a=summary_a,
            study_b=summary_b,
            output_dir=out_dir / "studies-html",
            title="harness-bench — Empirical Studies (1,725 Scored Cells)",
        )
        print(
            f"  Re-analyzed Study A ({summary_a.scored_cells} scored) & "
            f"Study B ({summary_b.scored_cells if summary_b else 0} scored) -> {studies_html}"
        )
    return 0


def _add_budget_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--limit-usd", type=_usd_arg, default=Decimal("50"), help="Campaign USD budget limit."
    )
    parser.add_argument(
        "--guard-usd", type=_usd_arg, default=Decimal("5"), help="Pre-dispatch safety margin."
    )
    parser.add_argument("--request-limit", type=int, default=10_000, help="Max API requests.")
    parser.add_argument(
        "--pricing-toml",
        type=Path,
        default=None,
        help="Optional pricing_table.toml path (defaults to studies/pricing_table.toml).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harness-bench",
        description="Evaluation accounting, scheduling, and paired-statistics kernel for coding-agent benchmarks.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sched = sub.add_parser("schedule", help="Generate a SHA-256 sealed task-blocked schedule.")
    p_sched.add_argument("--tasks", required=True, help="Comma-separated public task IDs.")
    p_sched.add_argument("--harnesses", required=True, help="Comma-separated harness labels.")
    p_sched.add_argument("--repetitions", type=int, default=3)
    p_sched.add_argument("--seed", type=int, default=20261115)
    p_sched.add_argument("--code-version", default="v1")
    p_sched.add_argument("--output", type=Path, required=True)

    p_run = sub.add_parser("run", help="Execute a sealed schedule into a campaign root.")
    p_run.add_argument("--seal", type=Path, required=True, help="Path to frozen seal.json.")
    p_run.add_argument("--root", type=Path, required=True, help="Campaign root directory.")
    p_run.add_argument(
        "--runner",
        choices=("fixture", "openai-http"),
        default="fixture",
        help="Execution adapter ('fixture' offline or 'openai-http' live API).",
    )
    p_run.add_argument(
        "--dotenv",
        type=Path,
        default=Path(".env"),
        help="Optional .env file loaded for openai-http configuration.",
    )
    p_run.add_argument(
        "--pass-marker",
        default=None,
        help="Optional substring graded as reward=1.0 for openai-http (default: non-empty response).",
    )
    p_run.add_argument("--max-workers", type=int, default=1)
    p_run.add_argument("--max-attempts", type=int, default=2)
    p_run.add_argument("--infra-streak-limit", type=int, default=3)
    _add_budget_args(p_run)

    p_carry = sub.add_parser(
        "carry",
        help="Carry scored cells and all archived ledger spend into a resealed campaign root.",
    )
    p_carry.add_argument("--source-root", type=Path, required=True)
    p_carry.add_argument("--dest-root", type=Path, required=True)
    p_carry.add_argument("--dest-seal", type=Path, required=True)
    _add_budget_args(p_carry)

    p_collect = sub.add_parser(
        "collect",
        help="Export failure-inclusive cells.csv across chronological campaign roots (read-only).",
    )
    p_collect.add_argument("--study-id", required=True)
    p_collect.add_argument(
        "--roots",
        required=True,
        help="Comma-separated chronological campaign root paths.",
    )
    p_collect.add_argument("--output", type=Path, required=True)
    p_collect.add_argument("--pricing-toml", type=Path, default=None)

    p_analyze = sub.add_parser("analyze", help="Analyze a cell-level CSV and emit reports/charts.")
    p_analyze.add_argument("--cells", type=Path, required=True)
    p_analyze.add_argument("--study-id", default=None)
    p_analyze.add_argument(
        "--baseline",
        default=None,
        help="Baseline harness label (required when analyzing > 4 harnesses).",
    )
    p_analyze.add_argument(
        "--tasks-toml",
        type=Path,
        default=None,
        help="Optional tasks.toml manifest for verifier vs. llm-judged stratification (auto-detected if sibling exists).",
    )
    p_analyze.add_argument("--output-dir", type=Path, required=True)

    p_verify = sub.add_parser(
        "verify-studies",
        help="Re-analyze committed sanitized studies and verify zero drift.",
    )
    p_verify.add_argument("--studies-dir", type=Path, default=Path("studies"))
    p_verify.add_argument(
        "--write",
        action="store_true",
        help="Regenerate committed summary.json, report.md, and docs/assets charts.",
    )
    p_verify.add_argument(
        "--write-readme",
        action="store_true",
        help="Also update generated blocks inside README.md.",
    )

    p_report = sub.add_parser(
        "report",
        help="Generate self-contained HTML + SVG charts from committed studies.",
    )
    p_report.add_argument("--studies-dir", type=Path, default=Path("studies"))
    p_report.add_argument("--output-dir", type=Path, default=Path(".runs/report"))

    p_demo = sub.add_parser(
        "demo",
        help="Run the offline zero-cost fixture campaign and re-analyze committed studies.",
    )
    p_demo.add_argument("--output-dir", type=Path, default=Path(".runs/demo"))
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "schedule":
            return _cmd_schedule(args)
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "carry":
            return _cmd_carry(args)
        if args.command == "collect":
            return _cmd_collect(args)
        if args.command == "analyze":
            return _cmd_analyze(args)
        if args.command == "verify-studies":
            return _cmd_verify_studies(args)
        if args.command == "report":
            return _cmd_report(args)
        if args.command == "demo":
            return _cmd_demo(args)
    except CampaignLockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
