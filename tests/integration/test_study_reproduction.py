"""End-to-end verification of committed sanitized studies, charts, and offline CLI commands."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from harness_bench.cli.main import main as cli_main
from harness_bench.domain import PricingTier
from harness_bench.reporting import analyze_committed_study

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
