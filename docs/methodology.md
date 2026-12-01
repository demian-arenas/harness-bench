# Experimental & Statistical Methodology

## Paired Task-Blocked Design

Software-engineering tasks vary by orders of magnitude in difficulty, build time, and token volume. Both studies therefore use a **task-blocked schedule** on a fixed model (**GPT-6.1 Terra**, `reasoning effort: high`):
- Within each repetition $r \in \{1, \dots, R\}$, the 34 public tasks are shuffled using a fixed seed.
- Within each $(r, \text{task})$ block, all harnesses run back-to-back in a seeded random order.
- When Study A stopped on `budget_guard` at 1,011/1,020 cells, the 9 unrun cells were repetition 10 of 3 tasks across all three harnesses, preserving balanced pairing (9 or 10 repetitions per task per harness).

## Small-N Exploratory Sweeps vs. 10-Repetition Confirmation

In Study B ($N=3$, 714 cells), point estimates put `droid-factory-config` (47.1%) and `t3-droid` (45.1%) ahead of stock `droid` (42.2%). Even within Study B, however, Holm-adjusted paired tests already returned `p_holm = 1.00` with ±10 pp confidence intervals—showing that raw 3-rep leaderboards cannot distinguish ±5 pp pass-rate swings from noise.

Study A ($N=10$, 1,011 cells, independent campaign, never pooled with Study B) inverted the point estimates (`droid` 48.1%, `droid-factory-config` 45.1%, `t3-droid` 43.3%):
- **Pass rate & statistical power:** No pair is significant after Holm-Bonferroni correction (`p_holm >= 0.19`). At $N=34$ tasks (of which 20 vary in pass rate, 8 always fail, and 6 always pass), 80%-power paired Student-$t$ MDE is **7.7–8.8 pp**. Paired Student-$t$ 95% CIs (`df = 33`) and Bonferroni-adjusted ($m=3$) 95% Student-$t$ CIs confirm that large gains are ruled out while small negative differences remain statistically unresolved:
  - `droid-factory-config - droid`: mean `-2.94 pp`, unadjusted bootstrap 95% CI `[-7.4, +1.2]`, Student-$t$ 95% CI `[-7.6, +1.7]`, Bonferroni ($m=3$) 95% CI `[-8.7, +2.8] pp` (`p_holm = 0.53`).
  - `t3-droid - droid`: mean `-4.71 pp`, unadjusted bootstrap 95% CI `[-9.1, -0.6]`, Student-$t$ 95% CI `[-9.4, +0.02]`, Bonferroni ($m=3$) 95% CI `[-10.6, +1.2] pp` (`p_holm = 0.19`).
  - `t3-droid - droid-factory-config`: mean `-1.76 pp`, unadjusted bootstrap 95% CI `[-7.1, +3.2]`, Student-$t$ 95% CI `[-7.1, +3.6]`, Bonferroni ($m=3$) 95% CI `[-8.4, +4.8] pp` (`p_holm = 0.60`).
- **Cost & latency:** Per-attempt cost increases (`+10.9%` for `droid-factory-config`, `+29.5%` for `t3-droid`, both `p_holm < 0.025`; exact `0.0228` and `<0.001`) and mean per-attempt wall-clock increases (`+0.48` and `+0.54 min/attempt`, both `p_holm < 0.025`; exact `0.002` and `0.0222`; median differences `+0.27` and `+0.76 min`) are robust across tasks despite higher cache-read ratios, driven by more turns and 15%–45% more total input tokens.

## Grader Stratification (Deterministic Verifier vs. LLM-Judged)

[`studies/tasks.toml`](../studies/tasks.toml) partitions the 34 tasks into **20 deterministic-verifier tasks** (8 SWE-rebench + 12 Terminal-Bench) and **14 LLM-judged SWE-Atlas tasks** (4 QnA + 5 Refactor + 5 Test-Writing, scored uniformly by `claude-sonnet-5-5-medium` in Study A). In Study A, the exact same harness ranking holds inside both subsets:
- **Deterministic verifier (20 tasks, 198 scored cells/harness):** `droid` `51.5%`, `droid-factory-config` `50.0%`, `t3-droid` `48.0%`.
- **LLM-judged SWE-Atlas (14 tasks, 139 scored cells/harness):** `droid` `43.2%`, `droid-factory-config` `38.1%`, `t3-droid` `36.7%`.

Thus the null/negative pass-rate result is not an artifact of LLM-judge noise alone.

## Statistical Inference Protocol

For each harness pair $(A, B)$ and metric $m$:
1. **Task as unit of inference:** Aggregate observations within each `(task_id, harness)` cell before testing so paired differences $d_t = m_A(t) - m_B(t)$ have sample size $N = 34$ tasks, avoiding pseudoreplication across repetitions.
2. **Paired sign-flip permutation test:** Two-sided test of $H_0: E[d_t] = 0$. Uses exact $2^N$ enumeration when $N \le 16$ and deterministic vectorized Monte Carlo ($B = 20{,}000$, Phipson-Smyth $(c+1)/(B+1)$) when $N > 16$. Cross-checked against `scipy.stats.permutation_test`.
3. **Multiple-testing control:** Step-down Holm-Bonferroni adjustment across all tested pairs within each metric family.
4. **Confidence intervals & MDE:** Unadjusted 95% task-level percentile bootstrap CIs ($B = 10{,}000$, cross-checked against `scipy.stats.bootstrap`) and two-sided Student-$t$ MDE at 80% power (`df = n_tasks - 1`). Because percentile bootstrap CIs are unadjusted marginal intervals and 14/34 tasks sit at 0% or 100%, an unadjusted bootstrap CI can barely exclude 0 (`t3-droid - droid` `[-9.1, -0.6]`) while both Student-$t$ (`[-9.4, +0.02]`) and Holm-adjusted permutation (`p_holm = 0.19`) do not cross significance.
5. **Aggregate vs. paired cache metric:** The summary table reports **token-weighted** cache-read percentage (`sum(cache_read) / sum(input_total)`), whereas paired inference averages per-attempt cache-read ratios within each task (excluding tasks with zero input tokens rather than coercing them to `0.0`) so small-token and large-token tasks have equal weight. This explains why `t3-droid - droid` is `+0.6 pp` token-weighted (`96.7%` vs. `96.1%`) but `+2.7 pp` unweighted across tasks.

## API-Equivalent Cost Accounting & Failure Inclusion

Costs are computed from [`studies/pricing_table.toml`](../studies/pricing_table.toml) (`$1.00/M` uncached input, `$0.05/M` cache read, `$1.25/M` cache write, `$5.00/M` output; `2x` input / `1.5x` output above 272k input tokens; ceiling micro-USD rounding per request). Every metric includes **all physical attempts** across archived roots (`campaign-attempt*`) and the final `campaign` root. `summary.json` exposes both `usd_per_attempt` (total settled spend divided by total physical attempts) and `usd_per_scored_cell` (total settled spend divided by final scored cells), plus failure-inclusive `usd_per_pass`.

## Threats to Validity & Limitations

1. **Single fixed model:** Findings hold for GPT-6.1 Terra (`effort: high`) and may differ on other model families.
2. **Cross-family bridge in Study B:** `t3-claude` and `claude-ng-sdlc` ran Claude Code over GPT-6.1 Terra through a Messages adapter, measuring the harness shell rather than native model pairing.
3. **Workflow-induced early stops:** `claude-ng-sdlc` paused for approved requirements on several scaffolds (an intentional workflow behavior).
4. **Fenced reservation upper bound:** Worst-case reservations (`$3.585/request`, ~660× the median request cost) are intentionally conservative; `$118.31` (Study A) and `$326.24` (Study B) of fenced exposure are disclosed separately from settled spend (`$156.34` and `$180.57`) because unreceipted requests cannot be priced exactly.
5. **Mid-campaign judge migration in Study B:** 101 superseded attempts across 87 cells reflect migrating judged tasks from Opus to Sonnet 5.5 (`medium`) plus OOM reruns on `rf-automattic-wp-calypso` (`76` unchanged, `8 pass -> fail`, `3 fail -> pass`).
6. **Automated verifiers:** Binary test/judge rewards do not capture full code-review mergeability.
