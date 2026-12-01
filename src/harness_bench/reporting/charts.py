"""Deterministic, data-driven SVG and HTML chart generator."""

from __future__ import annotations

import html
import math
from pathlib import Path

from harness_bench.stats import StudySummary

PALETTE = [
    "#38bdf8",
    "#2dd4bf",
    "#fbbf24",
    "#f87171",
    "#a78bfa",
    "#34d399",
    "#94a3b8",
]

FRIENDLY_STUDY_TITLES: dict[str, str] = {
    "study_a_10rep_confirmation": "Study A (N=10, 1,011 cells)",
    "study_b_7harness_sweep": "Study B (N=3, 714 cells)",
    "offline-fixture-demo": "Offline Fixture Demo",
}

_ADAPTIVE_SVG_STYLE = (
    "<style>"
    "@media (prefers-color-scheme: light) {"
    'rect[fill="#0f172a"] { fill: #ffffff; stroke: #cbd5e1; stroke-width: 1; }'
    'text[fill="#f8fafc"] { fill: #0f172a; }'
    'text[fill="#e2e8f0"] { fill: #1e293b; }'
    'text[fill="#cbd5e1"] { fill: #334155; }'
    'text[fill="#94a3b8"] { fill: #475569; }'
    'text[fill="#93c5fd"] { fill: #1d4ed8; }'
    'text[fill="#fdba74"] { fill: #c2410c; }'
    'text[fill="#fbbf24"] { fill: #b45309; }'
    'text[fill="#fde68a"] { fill: #92400e; }'
    'line[stroke="#1e293b"] { stroke: #e2e8f0; }'
    'line[stroke="#334155"] { stroke: #cbd5e1; }'
    'line[stroke="#64748b"] { stroke: #94a3b8; }'
    'circle[fill="#f8fafc"] { fill: #ffffff; }'
    "}"
    "</style>"
)


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _fmt_p_label(p_val: float) -> str:
    if p_val < 0.001:
        return "p_holm<0.001"
    if p_val < 0.01:
        return f"p_holm={p_val:.3f}"
    return f"p_holm={p_val:.2f}"


def _nice_ticks(lo: float, hi: float, count: int = 5) -> list[float]:
    span = max(hi - lo, 1e-6)
    raw_step = span / max(1, count - 1)
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    step = (1.0 if norm <= 1.2 else 2.0 if norm <= 2.5 else 5.0 if norm <= 6.0 else 10.0) * mag
    start = math.ceil(lo / step - 1e-9) * step
    ticks: list[float] = []
    cur = start
    while cur <= hi + step * 1e-6 and len(ticks) < 10:
        ticks.append(0.0 if abs(cur) < 1e-12 else cur)
        cur += step
    if lo <= 0.0 <= hi and all(abs(t) > 1e-9 for t in ticks):
        ticks.append(0.0)
        ticks.sort()
    return ticks


def render_frontier_scatter_svg(study_b: StudySummary) -> str:
    """SVG scatter plot: Pass Rate (%) vs. Failure-Inclusive USD/Pass (log X-scale)."""
    w, h = 760, 440
    ml, mr, mt, mb = 68, 32, 58, 62
    pw, ph = w - ml - mr, h - mt - mb

    points = [hs for hs in study_b.harnesses if hs.usd_per_pass is not None and hs.usd_per_pass > 0]
    min_cost = min((hs.usd_per_pass or 0.25) for hs in points) if points else 0.25
    max_cost = max((hs.usd_per_pass or 2.5) for hs in points) if points else 2.5
    log_min = math.log10(min(0.25, min_cost * 0.85))
    log_max = math.log10(max(2.6, max_cost * 1.25))

    rates = [100.0 * hs.pass_rate for hs in points]
    min_y = max(0.0, math.floor((min(rates, default=25.0) - 6.0) / 5.0) * 5.0)
    max_y = min(100.0, math.ceil((max(rates, default=55.0) + 7.0) / 5.0) * 5.0)
    if max_y - min_y < 15.0:
        max_y = min(100.0, min_y + 20.0)

    def sx(val: float) -> float:
        lv = math.log10(max(val, 1e-4))
        return ml + ((lv - log_min) / (log_max - log_min)) * pw

    def sy(val: float) -> float:
        clamped = max(min_y, min(max_y, val))
        return mt + ph - ((clamped - min_y) / (max_y - min_y)) * ph

    friendly = FRIENDLY_STUDY_TITLES.get(
        study_b.study_id, f"{study_b.study_id} ({study_b.scored_cells:,} cells)"
    )
    spread = max_cost / min_cost if min_cost > 0 else 1.0
    if study_b.pairwise:
        min_p = min(
            (
                pw.pass_rate_pp.p_holm
                if pw.pass_rate_pp.p_holm is not None
                else pw.pass_rate_pp.p_value
            )
            for pw in study_b.pairwise
        )
        p_note = (
            f"no Holm-significant pass-rate diff (min p_holm={min_p:.2f})"
            if min_p >= 0.05
            else f"at least one Holm-significant pass-rate diff (min p_holm={min_p:.3f})"
        )
        subtitle = (
            f"Point estimates across {len(points)} harnesses — {p_note}; "
            f"{spread:.1f}x $/pass spread."
        )
    else:
        subtitle = f"Point estimates across {len(points)} harnesses — {spread:.1f}x $/pass spread."

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="Pass rate versus USD per pass exploratory scatter">',
        _ADAPTIVE_SVG_STYLE,
        '<rect width="100%" height="100%" fill="#0f172a" rx="10"/>',
        f'<text x="{ml}" y="30" fill="#f8fafc" font-family="ui-sans-serif,system-ui,sans-serif" font-size="15.5" font-weight="700">{_esc(f"{friendly}: Pass Rate vs. Failure-Inclusive USD/Pass (Log Scale)")}</text>',
        f'<text x="{ml}" y="47" fill="#94a3b8" font-family="ui-sans-serif,system-ui,sans-serif" font-size="11">{_esc(subtitle)}</text>',
    ]

    for y_tick in _nice_ticks(min_y, max_y, count=7):
        y = sy(y_tick)
        parts.append(
            f'<line x1="{ml}" y1="{y:.1f}" x2="{w - mr}" y2="{y:.1f}" stroke="#1e293b" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{ml - 10}" y="{y + 4:.1f}" text-anchor="end" fill="#94a3b8" font-family="ui-monospace,monospace" font-size="11">{y_tick:.0f}%</text>'
        )

    for x_tick in (0.25, 0.35, 0.50, 0.75, 1.00, 1.50, 2.00, 2.50):
        if math.log10(x_tick) < log_min - 1e-6 or math.log10(x_tick) > log_max + 1e-6:
            continue
        x = sx(x_tick)
        parts.append(
            f'<line x1="{x:.1f}" y1="{mt}" x2="{x:.1f}" y2="{h - mb}" stroke="#1e293b" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{h - mb + 20}" text-anchor="middle" fill="#94a3b8" font-family="ui-monospace,monospace" font-size="11">${x_tick:.2f}</text>'
        )

    parts.append(
        f'<line x1="{ml}" y1="{h - mb}" x2="{w - mr}" y2="{h - mb}" stroke="#475569" stroke-width="1.5"/>'
    )
    parts.append(
        f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{h - mb}" stroke="#475569" stroke-width="1.5"/>'
    )
    parts.append(
        f'<text x="{ml + pw / 2:.1f}" y="{h - 16}" text-anchor="middle" fill="#cbd5e1" font-family="ui-sans-serif,system-ui,sans-serif" font-size="12">{_esc("Failure-inclusive USD per pass (log scale, lower is cheaper)")}</text>'
    )
    parts.append(
        f'<text x="20" y="{mt + ph / 2:.1f}" transform="rotate(-90 20 {mt + ph / 2:.1f})" text-anchor="middle" fill="#cbd5e1" font-family="ui-sans-serif,system-ui,sans-serif" font-size="12">{_esc("Pass Rate (%)")}</text>'
    )

    custom_offsets: dict[str, tuple[float, float, str]] = {
        "omp-practical": (18.0, -18.0, "start"),
        "droid-factory-config": (-96.0, -48.0, "start"),
        "t3-droid": (18.0, 4.0, "start"),
        "t3-codex": (-10.0, 82.0, "start"),
        "droid": (48.0, 2.0, "start"),
        "t3-claude": (16.0, 28.0, "start"),
        "claude-ng-sdlc": (-14.0, -12.0, "end"),
    }

    placed_label_ys: list[tuple[float, float]] = []
    for i, hs in enumerate(points):
        cx = sx(hs.usd_per_pass or 0.0)
        cy = sy(100.0 * hs.pass_rate)
        color = PALETTE[i % len(PALETTE)]
        parts.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6.5" fill="{color}" stroke="#f8fafc" stroke-width="1.5"/>'
        )

        if hs.harness in custom_offsets:
            dx, dy, anchor = custom_offsets[hs.harness]
            lx, ly = cx + dx, cy + dy
        else:
            anchor = "end" if cx > w - 210 else "start"
            dx = -14.0 if anchor == "end" else 14.0
            lx, ly = cx + dx, cy - 8.0
            for px_prev, py_prev in placed_label_ys:
                if abs(lx - px_prev) < 160 and abs(ly - py_prev) < 18:
                    ly = py_prev + 20.0

        lx = max(ml + 8.0, min(w - mr - 8.0, lx))
        ly = max(mt + 14.0, min(h - mb - 10.0, ly))
        if anchor == "end" and lx < ml + 150:
            anchor = "start"
            lx = cx + 14.0
        placed_label_ys.append((lx, ly))

        if math.hypot(lx - cx, ly - cy) > 16.0:
            edge_x = lx - 4.0 if anchor == "start" else lx + 4.0
            parts.append(
                f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{edge_x:.1f}" y2="{ly - 3:.1f}" stroke="#475569" stroke-width="1" stroke-dasharray="2 2"/>'
            )

        label = f"{hs.harness} ({100.0 * hs.pass_rate:.0f}%, ${hs.usd_per_pass:.2f})"
        parts.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" fill="#e2e8f0" font-family="ui-monospace,monospace" font-size="11">{_esc(label)}</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_n3_vs_n10_ci_svg(study_a: StudySummary, study_b: StudySummary | None = None) -> str:
    """Data-driven SVG forest plot for paired pass-rate and cost-per-attempt 95% CIs."""
    n_pairs = max(1, len(study_a.pairwise))
    row_h = 32
    panel_h = 46 + n_pairs * row_h
    panel1_y = 60
    panel2_y = panel1_y + panel_h + 36
    footer_space = 38 if study_b is not None else 22
    w = 780
    h = panel2_y + panel_h + footer_space

    friendly = FRIENDLY_STUDY_TITLES.get(
        study_a.study_id, f"{study_a.study_id} ({study_a.scored_cells:,} cells)"
    )
    title = f"{friendly}: Paired Per-Task 95% Bootstrap CIs (Unadjusted); Holm p-Values"

    # Derive panel subtitles strictly from the data (never hardcode empirical conclusions).
    if study_a.pairwise:
        min_pass_p = min(
            (
                pw.pass_rate_pp.p_holm
                if pw.pass_rate_pp.p_holm is not None
                else pw.pass_rate_pp.p_value
            )
            for pw in study_a.pairwise
        )
        n_ci_excludes_zero = sum(
            1
            for pw in study_a.pairwise
            if pw.pass_rate_pp.ci_high < 0.0 or pw.pass_rate_pp.ci_low > 0.0
        )
        if min_pass_p >= 0.05:
            extra = (
                f"; {n_ci_excludes_zero} unadjusted 95% CI excludes 0"
                if n_ci_excludes_zero > 0
                else "; all 95% CIs cross 0"
            )
            pass_subtitle = f"Pass Rate Difference (pp — no Holm-significant diff, min p_holm={min_pass_p:.2f}{extra})"
        else:
            pass_subtitle = f"Pass Rate Difference (pp — at least one pair Holm-significant, min p_holm={min_pass_p:.3f})"

        all_cost_pos = all(pw.usd_per_attempt.ci_low > 0.0 for pw in study_a.pairwise)
        cost_subtitle = (
            "Failure-Inclusive Cost Difference (USD / attempt — all 95% CIs > 0)"
            if all_cost_pos
            else "Failure-Inclusive Cost Difference (USD / attempt — 95% bootstrap CIs)"
        )
    else:
        pass_subtitle = "Pass Rate Difference (pp)"
        cost_subtitle = "Failure-Inclusive Cost Difference (USD / attempt)"

    # Compute dynamic axis ranges from actual CI bounds (always containing 0, never clamping).
    pass_vals = [0.0]
    cost_vals = [0.0]
    for pw in study_a.pairwise:
        pass_vals.extend(
            [pw.pass_rate_pp.ci_low, pw.pass_rate_pp.mean_diff, pw.pass_rate_pp.ci_high]
        )
        cost_vals.extend(
            [pw.usd_per_attempt.ci_low, pw.usd_per_attempt.mean_diff, pw.usd_per_attempt.ci_high]
        )

    p_span = max(max(pass_vals) - min(pass_vals), 4.0)
    p_min = min(pass_vals) - 0.12 * p_span
    p_max = max(pass_vals) + 0.12 * p_span

    c_span = max(max(cost_vals) - min(cost_vals), 0.02)
    c_min = min(cost_vals) - 0.12 * c_span
    c_max = max(cost_vals) + 0.12 * c_span

    left_label = 248
    right_margin = 185
    plot_w = w - left_label - right_margin

    def px(val: float) -> float:
        return left_label + ((val - p_min) / (p_max - p_min)) * plot_w

    def cx_map(val: float) -> float:
        return left_label + ((val - c_min) / (c_max - c_min)) * plot_w

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="Paired difference 95 percent bootstrap confidence intervals">',
        _ADAPTIVE_SVG_STYLE,
        '<rect width="100%" height="100%" fill="#0f172a" rx="10"/>',
        f'<text x="28" y="30" fill="#f8fafc" font-family="ui-sans-serif,system-ui,sans-serif" font-size="15.5" font-weight="700">{_esc(title)}</text>',
        f'<text x="28" y="{panel1_y}" fill="#93c5fd" font-family="ui-sans-serif,system-ui,sans-serif" font-size="11.5" font-weight="600">{_esc(pass_subtitle)}</text>',
    ]

    zero_x = px(0.0)
    parts.append(
        f'<line x1="{zero_x:.1f}" y1="{panel1_y + 12}" x2="{zero_x:.1f}" y2="{panel1_y + panel_h - 14}" stroke="#64748b" stroke-width="1.5" stroke-dasharray="4 4"/>'
    )
    for tick in _nice_ticks(p_min, p_max, count=5):
        tx = px(tick)
        parts.append(
            f'<text x="{tx:.1f}" y="{panel1_y + panel_h}" text-anchor="middle" fill="#94a3b8" font-family="ui-monospace,monospace" font-size="10">{_esc(f"{tick:+.0f} pp")}</text>'
        )

    for i, pw in enumerate(study_a.pairwise):
        ry = panel1_y + 34 + i * row_h
        pr = pw.pass_rate_pp
        x1, xm, x2 = px(pr.ci_low), px(pr.mean_diff), px(pr.ci_high)
        parts.append(
            f'<text x="{left_label - 12}" y="{ry + 4}" text-anchor="end" fill="#e2e8f0" font-family="ui-monospace,monospace" font-size="11">{_esc(pw.label)}</text>'
        )
        parts.append(
            f'<line x1="{x1:.1f}" y1="{ry}" x2="{x2:.1f}" y2="{ry}" stroke="#38bdf8" stroke-width="3"/>'
        )
        parts.append(
            f'<circle cx="{xm:.1f}" cy="{ry}" r="5" fill="#f8fafc" stroke="#38bdf8" stroke-width="2"/>'
        )
        p_val = pr.p_holm if pr.p_holm is not None else pr.p_value
        ann = f"{pr.mean_diff:+.1f} pp ({_fmt_p_label(p_val)})"
        parts.append(
            f'<text x="{w - right_margin + 12}" y="{ry + 4}" fill="#cbd5e1" font-family="ui-monospace,monospace" font-size="11">{_esc(ann)}</text>'
        )

    parts.append(
        f'<text x="28" y="{panel2_y}" fill="#fbbf24" font-family="ui-sans-serif,system-ui,sans-serif" font-size="11.5" font-weight="600">{_esc(cost_subtitle)}</text>'
    )
    c_zero = cx_map(0.0)
    parts.append(
        f'<line x1="{c_zero:.1f}" y1="{panel2_y + 12}" x2="{c_zero:.1f}" y2="{panel2_y + panel_h - 14}" stroke="#64748b" stroke-width="1.5" stroke-dasharray="4 4"/>'
    )
    for tick_f in _nice_ticks(c_min, c_max, count=5):
        tx = cx_map(tick_f)
        parts.append(
            f'<text x="{tx:.1f}" y="{panel2_y + panel_h}" text-anchor="middle" fill="#94a3b8" font-family="ui-monospace,monospace" font-size="10">{_esc(f"${tick_f:+.2f}")}</text>'
        )

    for i, pw in enumerate(study_a.pairwise):
        ry = panel2_y + 34 + i * row_h
        us = pw.usd_per_attempt
        x1, xm, x2 = cx_map(us.ci_low), cx_map(us.mean_diff), cx_map(us.ci_high)
        parts.append(
            f'<text x="{left_label - 12}" y="{ry + 4}" text-anchor="end" fill="#e2e8f0" font-family="ui-monospace,monospace" font-size="11">{_esc(pw.label)}</text>'
        )
        parts.append(
            f'<line x1="{x1:.1f}" y1="{ry}" x2="{x2:.1f}" y2="{ry}" stroke="#f59e0b" stroke-width="3"/>'
        )
        parts.append(
            f'<circle cx="{xm:.1f}" cy="{ry}" r="5" fill="#f8fafc" stroke="#f59e0b" stroke-width="2"/>'
        )
        p_val = us.p_holm if us.p_holm is not None else us.p_value
        ann = f"${us.mean_diff:+.3f} ({_fmt_p_label(p_val)})"
        parts.append(
            f'<text x="{w - right_margin + 12}" y="{ry + 4}" fill="#fde68a" font-family="ui-monospace,monospace" font-size="11">{_esc(ann)}</text>'
        )

    if study_b is not None:
        b_rates = {hs.harness: 100.0 * hs.pass_rate for hs in study_b.harnesses}
        a_rates = {hs.harness: 100.0 * hs.pass_rate for hs in study_a.harnesses}
        shared = [
            name
            for name in ("droid", "droid-factory-config", "t3-droid")
            if name in a_rates and name in b_rates
        ]
        if shared:
            short_names = {
                "droid": "droid",
                "droid-factory-config": "factory-config",
                "t3-droid": "t3-droid",
            }
            note = "N=3 -> N=10 shift: " + " | ".join(
                f"{short_names.get(name, name)} {b_rates[name]:.1f}%->{a_rates[name]:.1f}%"
                for name in shared
            )
            parts.append(
                f'<text x="28" y="{h - 14}" fill="#94a3b8" font-family="ui-monospace,monospace" font-size="10">{_esc(note)}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_cost_decomposition_svg(summary: StudySummary, *, title: str) -> str:
    """SVG stacked bar chart comparing passing-cell spend vs. non-passing spend & fenced exposure."""
    rows = list(summary.harnesses)
    w = 760
    bar_h = 28
    gap = 14
    mt, mb = 64, 52
    h = mt + mb + len(rows) * (bar_h + gap)
    ml, mr = 185, 185
    pw = w - ml - mr

    max_usd = max(max((r.settled_usd for r in rows), default=0.0) * 1.15, 1e-9)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="Failure-inclusive cost decomposition">',
        _ADAPTIVE_SVG_STYLE,
        '<rect width="100%" height="100%" fill="#0f172a" rx="10"/>',
        f'<text x="24" y="30" fill="#f8fafc" font-family="ui-sans-serif,system-ui,sans-serif" font-size="15.5" font-weight="700">{_esc(title)}</text>',
        '<rect x="24" y="42" width="12" height="10" fill="#10b981" rx="2"/><text x="42" y="51" fill="#cbd5e1" font-family="ui-sans-serif,system-ui,sans-serif" font-size="11">Passing attempts settled USD</text>',
        '<rect x="220" y="42" width="12" height="10" fill="#f97316" rx="2"/><text x="238" y="51" fill="#cbd5e1" font-family="ui-sans-serif,system-ui,sans-serif" font-size="11">Failing / infra_invalid / rerun settled USD</text>',
    ]

    for i, r in enumerate(rows):
        y = mt + i * (bar_h + gap)
        pass_w = (r.pass_only_settled_usd / max_usd) * pw
        fail_usd = max(0.0, r.settled_usd - r.pass_only_settled_usd)
        fail_w = (fail_usd / max_usd) * pw
        parts.append(
            f'<text x="{ml - 12}" y="{y + 18}" text-anchor="end" fill="#e2e8f0" font-family="ui-monospace,monospace" font-size="11.5">{_esc(r.harness)}</text>'
        )
        parts.append(
            f'<rect x="{ml}" y="{y}" width="{pass_w:.1f}" height="{bar_h}" fill="#10b981" rx="3"/>'
        )
        parts.append(
            f'<rect x="{ml + pass_w:.1f}" y="{y}" width="{fail_w:.1f}" height="{bar_h}" fill="#f97316" rx="3"/>'
        )
        annotation = f"${r.settled_usd:.2f} (fenced: ${r.fenced_reserved_usd:.0f})"
        parts.append(
            f'<text x="{ml + pass_w + fail_w + 8:.1f}" y="{y + 18}" fill="#cbd5e1" font-family="ui-monospace,monospace" font-size="11">{_esc(annotation)}</text>'
        )

    parts.append(
        f'<text x="24" y="{h - 16}" fill="#94a3b8" font-family="ui-sans-serif,system-ui,sans-serif" font-size="11">{_esc("Failure-inclusive accounting prevents pass-only averages from hiding failing-attempt spend and fenced reservation exposure.")}</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_html_report(
    *,
    study_a: StudySummary,
    study_b: StudySummary | None,
    output_dir: Path,
    title: str = "harness-bench — Empirical Benchmark Report",
) -> Path:
    """Write standalone SVG charts and a self-contained HTML report to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)

    friendly_a = FRIENDLY_STUDY_TITLES.get(
        study_a.study_id, f"{study_a.study_id} ({study_a.scored_cells:,} cells)"
    )
    ci_svg = render_n3_vs_n10_ci_svg(study_a, study_b)
    decomp_svg = render_cost_decomposition_svg(
        study_a, title=f"{friendly_a}: Failure-Inclusive Settled Spend Decomposition"
    )
    (output_dir / "study_a_paired_ci.svg").write_text(ci_svg, encoding="utf-8")
    (output_dir / "study_a_cost_decomposition.svg").write_text(decomp_svg, encoding="utf-8")

    frontier_section = ""
    if study_b is not None:
        frontier_svg = render_frontier_scatter_svg(study_b)
        (output_dir / "study_b_frontier.svg").write_text(frontier_svg, encoding="utf-8")
        frontier_section = (
            f"<section><h2>Exploratory Cost vs. Pass Rate</h2>{frontier_svg}</section>"
        )

    if study_b is not None:
        total_scored = study_a.scored_cells + study_b.scored_cells
        total_settled = study_a.settled_usd + study_b.settled_usd
        total_fenced = study_a.fenced_reserved_usd + study_b.fenced_reserved_usd
        meta_text = (
            "Deterministic offline report generated from sanitized cell-level study artifacts "
            f"({study_a.study_id} + {study_b.study_id})."
        )
        cards_html = f"""    <div class="cards">
      <div class="card"><div class="k">Total Scored Cells (A + B)</div><div class="v">{total_scored:,}</div><div class="sub">{study_a.n_tasks} public tasks</div></div>
      <div class="card"><div class="k">Study A (N=10, {study_a.scored_cells:,})</div><div class="v">{100.0 * study_a.pass_rate:.1f}%</div><div class="sub">${study_a.settled_usd:.2f} settled</div></div>
      <div class="card"><div class="k">Study B (N=3, {study_b.scored_cells:,})</div><div class="v">{100.0 * study_b.pass_rate:.1f}%</div><div class="sub">${study_b.settled_usd:.2f} settled</div></div>
      <div class="card"><div class="k">Combined Settled Spend</div><div class="v">${total_settled:.2f}</div><div class="sub">${total_fenced:.2f} fenced exposure</div></div>
    </div>"""
    else:
        meta_text = (
            "Deterministic offline report generated from sanitized cell-level study artifacts "
            f"({study_a.study_id})."
        )
        cards_html = f"""    <div class="cards">
      <div class="card"><div class="k">Scored Cells</div><div class="v">{study_a.scored_cells:,}</div></div>
      <div class="card"><div class="k">Overall Pass Rate</div><div class="v">{100.0 * study_a.pass_rate:.1f}%</div></div>
      <div class="card"><div class="k">Settled Spend (API-eq)</div><div class="v">${study_a.settled_usd:.2f}</div></div>
      <div class="card"><div class="k">Fenced Exposure</div><div class="v">${study_a.fenced_reserved_usd:.2f}</div></div>
    </div>"""

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{_esc(title)}</title>
  <style>
    body {{ font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background: #020617; color: #e2e8f0; margin: 0; padding: 32px; }}
    .wrap {{ max-width: 860px; margin: 0 auto; }}
    h1 {{ font-size: 24px; margin-bottom: 6px; }}
    h2 {{ font-size: 18px; margin-top: 28px; color: #93c5fd; }}
    .meta {{ color: #94a3b8; font-size: 14px; margin-bottom: 24px; }}
    .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 12px; margin-bottom: 24px; }}
    .card {{ background: #0f172a; border: 1px solid #1e293b; border-radius: 10px; padding: 14px; }}
    .card .k {{ color: #94a3b8; font-size: 12px; }}
    .card .v {{ font-size: 20px; font-weight: 700; margin-top: 4px; font-family: ui-monospace, monospace; }}
    .card .sub {{ color: #94a3b8; font-size: 12px; margin-top: 3px; font-family: ui-monospace, monospace; }}
    svg {{ max-width: 100%; height: auto; display: block; margin: 12px 0 20px; }}
    @media (prefers-color-scheme: light) {{
      body {{ background: #f8fafc; color: #0f172a; }}
      h2 {{ color: #1d4ed8; }}
      .meta, .card .k, .card .sub {{ color: #475569; }}
      .card {{ background: #ffffff; border-color: #cbd5e1; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>{_esc(title)}</h1>
    <div class="meta">{_esc(meta_text)}</div>
{cards_html}
    <section><h2>Paired Per-Task Confidence Intervals</h2>{ci_svg}</section>
    {frontier_section}
    <section><h2>Failure-Inclusive Spend Decomposition</h2>{decomp_svg}</section>
  </div>
</body>
</html>
"""
    report_path = output_dir / "report.html"
    report_path.write_text(html_doc, encoding="utf-8")
    return report_path
