# ADR-003: Paired Task-Blocked Inference & Failure-Inclusive Metrics

## Status
Accepted

## Context
Coding-agent benchmark comparisons commonly suffer from three errors:
1. **Pseudoreplication:** Treating repeated runs of the same 34 tasks as 340 independent samples shrinks standard errors and produces false positives.
2. **Small-N point-estimate leaderboards:** Ranking harnesses at $N=3$ without confidence intervals or multiple-testing adjustments mistakes Monte Carlo noise for capability gains.
3. **Success-only cost and latency reporting:** Dropping failing attempts, retries, and superseded reruns understates true cost per solved task.

## Decision
Standardize `src/harness_bench/stats/` on four practices:
1. **Task as the unit of inference:** Aggregate per `(task_id, harness)` so paired differences $d_t = m_A(t) - m_B(t)$ have $N = 34$ tasks.
2. **Nonparametric paired inference & power:** Two-sided sign-flip permutation tests (exact $2^N$ for $N \le 16$, vectorized Monte Carlo with Phipson-Smyth correction for $N > 16$), Holm-Bonferroni step-down adjustment per metric family, task-level 95% percentile bootstrap CIs, and Student-$t$ 80%-power MDE (`df = N - 1`)—cross-checked against `scipy.stats` in CI.
3. **Failure-inclusive metrics by default:** Report all-attempt settled USD, USD/attempt, USD/pass, cell hours, median minutes, and cache rates while disclosing pass-only spend and fenced exposure transparently.
4. **Data-driven reporting:** Generate README tables, `report.md`, and chart titles/subtitles/axes programmatically from `StudySummary` and verify them byte-for-byte in CI.

## Consequences
- **Positive:** Keeps claims aligned with statistical power (explicitly surfacing Study A's 7.7–8.8 pp MDE and 20/34 varying tasks) and prevents manual chart/table drift.
- **Trade-off:** Task-level inference requires larger task suites to resolve sub-5 pp pass-rate effects; percentile bootstrap CIs at $N=34$ with 14/34 floor/ceiling tasks can be slightly narrower than Holm-corrected permutation p-values and should be read together.
