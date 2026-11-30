"""End-to-end verification of committed sanitized studies, charts, and offline CLI commands."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from harness_bench.cli.main import main as cli_main
from harness_bench.domain import CellAttemptRecord, PricingTier
from harness_bench.reporting import analyze_committed_study, render_cost_decomposition_svg
from harness_bench.stats import analyze_study, load_task_graders

ROOT = Path(__file__).resolve().parents[2]
STUDIES_DIR = ROOT / "studies"


def test_pricing_table_loads_and_matches_domain_defaults() -> None:
    tier = PricingTier.from_toml(STUDIES_DIR / "pricing_table.toml")
    assert tier.worst_case_reservation_micro() == 3_585_000
    assert tier.worst_case_reservation_micro() == PricingTier().worst_case_reservation_micro()


def test_study_a_reproduces_primary_findings() -> None:
    s = analyze_committed_study(STUDIES_DIR, "study_a_10rep_confirmation")
    assert s.n_tasks == 34
    assert s.n_tasks_varying_pass == 20
    assert s.n_tasks_always_fail == 8
    assert s.n_tasks_always_pass == 6
    assert s.n_harnesses == 3
    assert s.scored_cells == 1011
    assert s.passed_cells == 460
    assert s.total_attempts == 1014
    assert s.infra_invalid_attempts == 3
    assert abs(s.settled_usd - 156.34) < 0.01
    assert abs(s.fenced_reserved_usd - 118.31) < 0.01
    assert s.requests_settled == 28_985
    assert s.reconciled_match == 28_985
    assert s.reconciled_mismatch == 0
    assert s.requests_fenced == 33

    by_label = {pw.label: pw for pw in s.pairwise}
    for pw in by_label.values():
        assert pw.pass_rate_pp.p_holm is not None and pw.pass_rate_pp.p_holm >= 0.15
        assert pw.usd_per_attempt.p_holm is not None and pw.usd_per_attempt.p_holm <= 0.03
        assert pw.usd_per_attempt.mean_diff > 0.0
        assert 7.0 < pw.pass_rate_mde_pp_80pct < 9.5

    # Verify grader stratification from studies/tasks.toml (20 verifier, 14 llm-judged)
    graders = load_task_graders(STUDIES_DIR / "tasks.toml")
    assert len(graders) == 34
    by_group = {g.group: g for g in s.stratified_by_grader}
    assert by_group["verifier"].n_tasks == 20
    assert by_group["llm-judged"].n_tasks == 14
    v_rates = {h.harness: h.pass_rate for h in by_group["verifier"].harnesses}
    assert v_rates["droid"] > v_rates["droid-factory-config"] > v_rates["t3-droid"]
    assert s.usd_per_scored_cell > 0.0

    # Verify Student-t and Bonferroni (m=3) CIs are computed deterministically in stats/
    dfc_pr = by_label["droid-factory-config - droid"].pass_rate_pp
    t3_pr = by_label["t3-droid - droid"].pass_rate_pp
    assert dfc_pr.bonferroni_ci_low is not None and dfc_pr.bonferroni_ci_high is not None
    assert abs(dfc_pr.bonferroni_ci_low - (-8.728)) < 0.02
    assert abs(dfc_pr.bonferroni_ci_high - 2.845) < 0.02
    assert t3_pr.bonferroni_ci_low is not None and t3_pr.bonferroni_ci_high is not None
    assert abs(t3_pr.bonferroni_ci_low - (-10.561)) < 0.02
    assert abs(t3_pr.bonferroni_ci_high - 1.150) < 0.02


def test_study_b_reproduces_primary_findings() -> None:
    s = analyze_committed_study(STUDIES_DIR, "study_b_7harness_sweep")
    assert s.n_tasks == 34
    assert s.n_harnesses == 7
    assert s.scored_cells == 714
    assert s.passed_cells == 304
    assert s.total_attempts == 846
    assert s.infra_invalid_attempts == 31
    assert s.rerun_superseded_attempts == 101
    assert abs(s.settled_usd - 180.57) < 0.01
    assert s.requests_fenced == 91
    assert s.reconciled_mismatch == 0


def test_cli_verify_studies_report_and_demo_offline(tmp_path: Path) -> None:
    assert cli_main(["verify-studies", "--studies-dir", str(STUDIES_DIR)]) == 0

    report_dir = tmp_path / "report"
    assert (
        cli_main(["report", "--studies-dir", str(STUDIES_DIR), "--output-dir", str(report_dir)])
        == 0
    )
    assert (report_dir / "report.html").exists()
    for svg_name in (
        "study_a_paired_ci.svg",
        "study_a_cost_decomposition.svg",
        "study_b_frontier.svg",
    ):
        svg_path = report_dir / svg_name
        assert svg_path.exists()
        root_el = ET.fromstring(svg_path.read_text(encoding="utf-8"))
        assert root_el.tag.endswith("svg")

        committed_svg = ROOT / "docs" / "assets" / svg_name
        assert committed_svg.exists()
        assert committed_svg.read_text(encoding="utf-8") == svg_path.read_text(encoding="utf-8")

    demo_dir = tmp_path / "demo"
    assert cli_main(["demo", "--output-dir", str(demo_dir)]) == 0
    assert (demo_dir / "fixture_cells.csv").exists()
    assert (demo_dir / "fixture_summary.json").exists()
    demo_html = (demo_dir / "fixture-html" / "report.html").read_text(encoding="utf-8")
    # Ensure dynamic chart labels reflect the demo fixture, never hardcoded Study A copy
    assert "Offline Fixture Demo" in demo_html
    assert "Study A (N=10" not in demo_html


def test_cli_schedule_run_carry_collect_analyze_lifecycle(tmp_path: Path) -> None:
    seal_v1 = tmp_path / "seal-v1.json"
    seal_v2 = tmp_path / "seal-v2.json"
    root1 = tmp_path / "root1"
    root2 = tmp_path / "root2"
    csv_out = tmp_path / "cells.csv"
    analysis_out = tmp_path / "analysis"

    assert (
        cli_main(
            [
                "schedule",
                "--tasks",
                "t1,t2,t3",
                "--harnesses",
                "stock,config-v2",
                "--repetitions",
                "2",
                "--seed",
                "42",
                "--code-version",
                "v1",
                "--output",
                str(seal_v1),
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "run",
                "--seal",
                str(seal_v1),
                "--root",
                str(root1),
                "--runner",
                "fixture",
                "--max-workers",
                "2",
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "schedule",
                "--tasks",
                "t1,t2,t3",
                "--harnesses",
                "stock,config-v2",
                "--repetitions",
                "2",
                "--seed",
                "42",
                "--code-version",
                "v2",
                "--output",
                str(seal_v2),
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "carry",
                "--source-root",
                str(root1),
                "--dest-root",
                str(root2),
                "--dest-seal",
                str(seal_v2),
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "collect",
                "--study-id",
                "cli-lifecycle",
                "--roots",
                f"{root1},{root2}",
                "--output",
                str(csv_out),
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "analyze",
                "--cells",
                str(csv_out),
                "--output-dir",
                str(analysis_out),
            ]
        )
        == 0
    )
    assert (analysis_out / "summary.json").exists()
    assert (analysis_out / "report.html").exists()


def test_zero_settled_cost_svg_and_cache_zero_token_exclusion() -> None:
    def _rec(task: str, harness: str, in_tok: int, cache_tok: int) -> CellAttemptRecord:
        return CellAttemptRecord(
            study_id="edge",
            root="r1",
            cell_id=f"{task}-{harness}",
            schedule_index=0,
            task_id=task,
            harness=harness,
            repetition=1,
            attempt=1,
            status="scored",
            is_final_scored=True,
            reward=1.0,
            duration_sec=10.0,
            requests_settled=0,
            requests_fenced=0,
            reconciled_match=0,
            reconciled_mismatch=0,
            input_uncached_tokens=in_tok - cache_tok,
            cache_read_tokens=cache_tok,
            cache_write_tokens=0,
            output_tokens=0,
            settled_cost_micro=0,
            fenced_reserved_micro=0,
            reason="completed",
        )

    records = [
        _rec("t1", "a", 1000, 900),
        _rec("t1", "b", 1000, 800),
        _rec("t2", "a", 0, 0),  # zero-token task must be excluded from paired cache_read_pp
        _rec("t2", "b", 1000, 800),
    ]
    summary = analyze_study(records)
    assert len(summary.pairwise) == 1
    assert summary.pairwise[0].cache_read_pp.n_tasks == 1
    assert abs(summary.pairwise[0].cache_read_pp.mean_diff - (-10.0)) < 1e-9

    svg = render_cost_decomposition_svg(summary, title="Zero Cost Edge")
    root_el = ET.fromstring(svg)
    assert root_el.tag.endswith("svg")

    # > 4 harnesses without explicit baseline/pairs must raise ValueError, and CLI returns exit 2 cleanly.
    many = [_rec("t1", f"h{i}", 100, 50) for i in range(5)]
    with pytest.raises(ValueError, match="explicit --baseline or pairs"):
        analyze_study(many)


def test_cli_analyze_auto_loads_tasks_toml_and_handles_missing_baseline_cleanly(
    tmp_path: Path,
) -> None:
    out_a = tmp_path / "study_a_cli"
    assert (
        cli_main(
            [
                "analyze",
                "--cells",
                str(STUDIES_DIR / "study_a_10rep_confirmation" / "cells.csv"),
                "--output-dir",
                str(out_a),
            ]
        )
        == 0
    )
    assert "## Pass-Rate Stratification by Grader Type" in (out_a / "report.md").read_text(
        encoding="utf-8"
    )

    out_b = tmp_path / "study_b_cli"
    assert (
        cli_main(
            [
                "analyze",
                "--cells",
                str(STUDIES_DIR / "study_b_7harness_sweep" / "cells.csv"),
                "--output-dir",
                str(out_b),
            ]
        )
        == 2
    )
