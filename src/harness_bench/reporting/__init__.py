"""Deterministic Markdown, JSON, and self-contained SVG/HTML report generator."""

from .charts import (
    render_cost_decomposition_svg,
    render_frontier_scatter_svg,
    render_html_report,
    render_n3_vs_n10_ci_svg,
)
from .markdown import (
    STUDY_CONFIGS,
    analyze_committed_study,
    render_harness_table_md,
    render_pairwise_table_md,
    render_readme_blocks,
    render_study_report_md,
    render_summary_json,
)

__all__ = [
    "STUDY_CONFIGS",
    "analyze_committed_study",
    "render_cost_decomposition_svg",
    "render_frontier_scatter_svg",
    "render_harness_table_md",
    "render_html_report",
    "render_n3_vs_n10_ci_svg",
    "render_pairwise_table_md",
    "render_readme_blocks",
    "render_study_report_md",
    "render_summary_json",
]
