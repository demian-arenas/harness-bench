# Study B — 7-Harness Exploratory Sweep (714 Scored Cells)

- **Study ID:** `study_b_7harness_sweep`
- **Tasks:** 34 public tasks (24 with varying pass rate, 8 always-0%, 2 always-100%) | **Harnesses:** 7
- **Final scored cells:** 714 (304 passed, 42.6%)
- **Failure-inclusive attempts:** 846 (31 `infra_invalid`, 101 superseded reruns)
- **Ledger accounting:** $180.57 settled across 30,237 requests (30,237 rate-card replay `match`, 0 `mismatch`); 91 fenced requests held at $326.24 worst-case reservations.

## Failure-Inclusive Outcomes by Harness

| Harness | Passed | Att | USD | $/att | $/pass | Hours | Med min | Cache | Mtok |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `omp-practical` | 50/102 (49.0%) | 120 | 27.60 | 0.230 | 0.55 | 19.0 | 6.1 | 94.8% | 206.7 |
| `droid-factory-config` | 48/102 (47.1%) | 120 | 17.87 | 0.149 | 0.37 | 19.9 | 6.1 | 95.9% | 146.5 |
| `t3-droid` | 46/102 (45.1%) | 120 | 21.64 | 0.180 | 0.47 | 19.6 | 6.2 | 96.6% | 197.0 |
| `t3-codex` | 44/102 (43.1%) | 122 | 13.94 | 0.114 | 0.32 | 19.6 | 5.3 | 95.9% | 111.7 |
| `droid` | 43/102 (42.2%) | 122 | 16.42 | 0.135 | 0.38 | 22.0 | 5.9 | 95.1% | 121.3 |
| `t3-claude` | 42/102 (41.2%) | 123 | 17.36 | 0.141 | 0.41 | 23.0 | 6.0 | 94.8% | 130.1 |
| `claude-ng-sdlc` | 31/102 (30.4%) | 119 | 65.74 | 0.552 | 2.12 | 25.8 | 7.5 | 87.9% | 338.6 |
| **All** | **304/714 (42.6%)** | **846** | **180.57** | **0.213** | **0.59** | **149.0** | **6.2** | **93.5%** | **1251.9** |

## Pass-Rate Stratification by Grader Type

| Harness | `verifier` (20 tasks) | `llm-judged` (14 tasks) |
|---|---:|---:|
| `omp-practical` | 27/60 (45.0%) | 23/42 (54.8%) |
| `droid-factory-config` | 28/60 (46.7%) | 20/42 (47.6%) |
| `t3-droid` | 28/60 (46.7%) | 18/42 (42.9%) |
| `t3-codex` | 23/60 (38.3%) | 21/42 (50.0%) |
| `droid` | 28/60 (46.7%) | 15/42 (35.7%) |
| `t3-claude` | 23/60 (38.3%) | 19/42 (45.2%) |
| `claude-ng-sdlc` | 23/60 (38.3%) | 8/42 (19.0%) |
| **All** | **180/420 (42.9%)** | **124/294 (42.2%)** |

## Paired Per-Task Inference (Sign-Flip Permutation + Holm p + Unadjusted 95% Bootstrap CI)

| Comparison (`A - B`) | Pass rate (pp, 95% CI, Holm p) | USD/attempt (95% CI, Holm p) | Min/attempt (95% CI, Holm p) | Cache read (pp, Holm p) | MDE (80%) |
|---|---|---|---|---|---:|
| `omp-practical - droid` | +6.9 [-2.9, 16.7], p=1.00 | +0.097 [0.053, 0.149], p<0.001 | -0.86 [-3.92, 1.28], p=1.00 | +1.4, p=0.05 | 19.1 pp |
| `droid-factory-config - droid` | +4.9 [-4.9, 14.7], p=1.00 | +0.019 [0.006, 0.034], p=0.008 | -0.35 [-3.04, 1.54], p=1.00 | +0.5, p=0.41 | 19.4 pp |
| `t3-droid - droid` | +2.9 [-7.8, 13.7], p=1.00 | +0.049 [0.024, 0.081], p<0.001 | -0.36 [-3.22, 1.74], p=1.00 | +2.6, p<0.001 | 20.2 pp |
| `t3-codex - droid` | +1.0 [-11.8, 12.7], p=1.00 | -0.020 [-0.052, 0.002], p=0.27 | -1.30 [-2.12, -0.59], p=0.003 | +0.5, p=0.98 | 23.3 pp |
| `t3-claude - droid` | -1.0 [-16.7, 13.7], p=1.00 | +0.010 [-0.005, 0.025], p=0.27 | +0.39 [-0.77, 1.62], p=1.00 | +0.6, p=0.98 | 28.4 pp |
| `claude-ng-sdlc - droid` | -11.8 [-20.6, -2.9], p=0.15 | +0.429 [0.269, 0.617], p<0.001 | +2.65 [0.75, 4.84], p=0.05 | -5.4, p<0.001 | 17.0 pp |

*Note:* 95% bootstrap confidence intervals are unadjusted marginal intervals; `Holm p` applies Holm-Bonferroni correction across the family of comparisons. Aggregate `Cache` above is token-weighted; paired `Cache read (pp)` averages per-attempt cache-read ratios within each task (excluding zero-token tasks) so small-token and large-token tasks carry equal weight in paired inference. `MDE (80%)` is the two-sided Student-$t$ minimum detectable pass-rate difference at 80% power (`df = n_tasks - 1`, family-adjusted alpha).
