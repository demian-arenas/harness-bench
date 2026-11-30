# Study A — 10-Repetition Paired Confirmation (1,011 Scored Cells)

- **Study ID:** `study_a_10rep_confirmation`
- **Tasks:** 34 public tasks (20 with varying pass rate, 8 always-0%, 6 always-100%) | **Harnesses:** 3
- **Final scored cells:** 1011 (460 passed, 45.5%)
- **Failure-inclusive attempts:** 1014 (3 `infra_invalid`, 0 superseded reruns)
- **Ledger accounting:** $156.34 settled across 28,985 requests (28,985 rate-card replay `match`, 0 `mismatch`); 33 fenced requests held at $118.31 worst-case reservations.

## Failure-Inclusive Outcomes by Harness

| Harness | Passed | Att | USD | $/att | $/pass | Hours | Med min | Cache | Mtok |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `droid` | 162/337 (48.1%) | 338 | 45.93 | 0.136 | 0.28 | 43.2 | 5.3 | 96.1% | 370.5 |
| `droid-factory-config` | 152/337 (45.1%) | 337 | 50.78 | 0.151 | 0.33 | 45.9 | 5.5 | 96.3% | 426.7 |
| `t3-droid` | 146/337 (43.3%) | 339 | 59.63 | 0.176 | 0.41 | 46.3 | 6.0 | 96.7% | 537.1 |
| **All** | **460/1011 (45.5%)** | **1014** | **156.34** | **0.154** | **0.34** | **135.4** | **5.6** | **96.4%** | **1334.3** |

## Pass-Rate Stratification by Grader Type

| Harness | `verifier` (20 tasks) | `llm-judged` (14 tasks) |
|---|---:|---:|
| `droid` | 102/198 (51.5%) | 60/139 (43.2%) |
| `droid-factory-config` | 99/198 (50.0%) | 53/139 (38.1%) |
| `t3-droid` | 95/198 (48.0%) | 51/139 (36.7%) |
| **All** | **296/594 (49.8%)** | **164/417 (39.3%)** |

## Paired Per-Task Inference (Sign-Flip Permutation + Holm p + Unadjusted 95% Bootstrap CI)

| Comparison (`A - B`) | Pass rate (pp, 95% CI, Holm p) | USD/attempt (95% CI, Holm p) | Min/attempt (95% CI, Holm p) | Cache read (pp, Holm p) | MDE (80%) |
|---|---|---|---|---|---:|
| `droid-factory-config - droid` | -2.9 [-7.4, 1.2], p=0.53 | +0.014 [0.002, 0.030], p=0.02 | +0.48 [0.21, 0.82], p=0.002 | +0.6, p=0.02 | 7.7 pp |
| `t3-droid - droid` | -4.7 [-9.1, -0.6], p=0.19 | +0.040 [0.028, 0.056], p<0.001 | +0.54 [0.09, 0.90], p=0.02 | +2.7, p<0.001 | 7.8 pp |
| `t3-droid - droid-factory-config` | -1.8 [-7.1, 3.2], p=0.60 | +0.026 [0.012, 0.041], p<0.001 | +0.06 [-0.44, 0.48], p=0.82 | +2.1, p<0.001 | 8.8 pp |

*Note:* 95% bootstrap confidence intervals are unadjusted marginal intervals; `Holm p` applies Holm-Bonferroni correction across the family of comparisons. Aggregate `Cache` above is token-weighted; paired `Cache read (pp)` averages per-attempt cache-read ratios within each task (excluding zero-token tasks) so small-token and large-token tasks carry equal weight in paired inference. `MDE (80%)` is the two-sided Student-$t$ minimum detectable pass-rate difference at 80% power (`df = n_tasks - 1`, family-adjusted alpha).
