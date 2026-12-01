# Empirical Studies — Schema, Provenance & Sanitization Contract

This directory contains the sanitized, cell-level numerical records from two paired coding-agent harness evaluation studies totaling **1,725 final scored cells** (**1,860 failure-inclusive physical attempts**) across **34 public software-engineering tasks**, evaluated at a fixed model (**GPT-6.1 Terra**, `reasoning effort: high`) with explicit API-equivalent cost accounting ([`pricing_table.toml`](pricing_table.toml)).

## Studies & Disclosed Deviations

1. **[`study_a_10rep_confirmation/`](study_a_10rep_confirmation/)** — **10-repetition paired confirmation** (`droid`, `droid-factory-config`, `t3-droid`; 1,011 of 1,020 cells scored across `campaign-attempt1` and `campaign`, 1,014 physical attempts).
   - **Arm selection rationale:** Study A intentionally isolated the three-way Droid wrapper progression (`droid` stock → `droid-factory-config` custom rules/skills → `t3-droid` ACP orchestration wrapper) to measure whether custom prompts and orchestration improved over stock `droid` under high statistical power. Cross-CLI Study B arms (including `omp-practical`, which led Study B's 3-rep point estimate at `49.0%` with `p_holm = 1.00` vs. `droid` at `1.7×` higher cost/attempt, `$0.230` vs. `$0.135`) were outside this wrapper-ablation scope.
   - **Task difficulty & grader breakdown:** 20 of 34 tasks varied in pass rate across harnesses/repetitions; 8 tasks scored 0% across all runs and 6 tasks scored 100% across all runs. Stratified by [`tasks.toml`](tasks.toml) grader type, the harness ordering is identical on the **20 deterministic-verifier tasks** (`droid` `102/198 = 51.5%`, `droid-factory-config` `99/198 = 50.0%`, `t3-droid` `95/198 = 48.0%`) and the **14 LLM-judged SWE-Atlas tasks** (`droid` `60/139 = 43.2%`, `droid-factory-config` `53/139 = 38.1%`, `t3-droid` `51/139 = 36.7%`).
   - **Budget-guard stop:** Halted cleanly on `budget_guard` with 9 unrun cells—repetition 10 of `apache-pulsar-25865`, `tw-grafana-grafana`, and `mvcc-lsm-compaction` across all three harnesses—preserving exact per-task pairing (every task retained 9 or 10 repetitions per harness).
   - **Mid-campaign runner bug & carry:** `campaign-attempt1` halted on `infra_streak` after 306 scored cells when the runner rejected `repetition > 3` (`no_trial_result` on the first 3 repetition-4 cells). After fixing the runner and resealing at the same schedule, `carry` migrated all 306 scored cells forward while preserving the 3 `infra_invalid` attempts in failure-inclusive accounting.
   - **Fenced requests & `rf-secdev-scapy` rep 2 edge case:** all 28,985 settled requests passed the internal rate-card replay check (`0` mismatches), which confirms that ledger costs are arithmetically consistent with [`pricing_table.toml`](pricing_table.toml) but does not verify external provider billing; 33 unreceipted requests (30 during a 24-minute upstream `settlement_unavailable` window) remained fenced at `$118.31` of worst-case reservations (`$3.585/request`). During that window, `rf-secdev-scapy` repetition 2 hit fenced requests on all three harnesses (`droid`: 19 settled / 8 fenced, `reward=1`; `droid-factory-config`: 21 settled / 9 fenced, `reward=1`; `t3-droid`: 0 settled / 12 fenced, `NonZeroAgentExitCodeError`, `reward=0`), and the original runner scored the `t3-droid` cell as `0` rather than `infra_invalid`. Even if that single cell were excluded or flipped to a pass (`+0.3 pp`), every study conclusion is unchanged.

2. **[`study_b_7harness_sweep/`](study_b_7harness_sweep/)** — **7-harness exploratory sweep** (3 repetitions, 7 harnesses: `omp-practical`, `droid-factory-config`, `t3-droid`, `t3-codex`, `droid`, `t3-claude`, `claude-ng-sdlc`; 714 final scored cells across 7 chronological roots `campaign-attempt1`–`6` and `campaign`, 846 physical attempts including 101 superseded scored attempts and 31 `infra_invalid` attempts).
   - **Superseded reruns & sensitivity (101 attempts across 87 unique cells):** Most superseded cells came from migrating the automated LLM grader for judged tasks (`rf-*`, `tw-*`, `qna-*`, such as `rf-grafana-k6` and `tw-secdev-scapy`) from an Opus API judge to Sonnet 5.5 (`medium`) mid-campaign and re-running judged cells so all 7 harnesses were scored by the same grader; host OOMs on `rf-automattic-wp-calypso` also triggered invalidations and reruns. Comparing first-scored vs. final-scored outcomes across those 87 cells shows **76 unchanged**, **8 `pass -> fail`**, and **3 `fail -> pass`** (all 101 superseded attempts remain in `cells.csv` and are included in cost, latency, and token totals).
   - **Cross-family adapter & workflow caveats:** `t3-claude` and `claude-ng-sdlc` ran the Claude Code harness shell over GPT-6.1 Terra through a Messages bridge, measuring the harness shell rather than native model pairing. `claude-ng-sdlc` also paused for explicit approved requirements on several repository scaffolds (an intentional workflow property that depressed both pass rate and cache reuse).
   - **Fenced requests:** 91 unreceipted requests across the 7 roots remained fenced at `$326.24` of worst-case reservations alongside `$180.57` settled spend.

## Sanitization Contract

Every committed CSV contains **strictly numerical, cell-level execution metadata**:
- **Included:** `study_id`, `root`, `cell_id`, `schedule_index`, `task_id`, `harness`, `repetition`, `attempt`, `status`, `is_final_scored`, `reward`, `duration_sec`, `requests_settled`, `requests_fenced`, `reconciled_match`, `reconciled_mismatch`, `input_uncached_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `settled_cost_micro`, `fenced_reserved_micro`, `reason`. Note: `cell_id` values in the committed CSVs preserve the original anonymized cell identifiers from the earlier evaluation stack (`study_a_*` / `study_b_*`), whereas new runs executed with `harness-bench run` generate `{seal_sha256[:8]}-idx{index:04d}-{harness}-r{rep}-a{attempt}` identifiers.
- **Excluded:** zero agent prompts, zero transcripts, zero patches/diffs, zero private infrastructure addresses, and zero personal account data.
- **CI verification:** `uv run harness-bench verify-studies` regenerates `summary.json`, `report.md`, and `docs/assets/*.svg` from `cells.csv` and [`tasks.toml`](tasks.toml), failing on any byte-level drift.

## Public Task Suite (34 Tasks — [`tasks.toml`](tasks.toml))

All 34 benchmark tasks come from public open-source software-engineering suites: **8 SWE-rebench** (deterministic verifier), **12 Terminal-Bench / Harbor** (deterministic verifier), and **14 SWE-Atlas** (QnA / Refactor / Test-Writing, LLM rubric-judged). Machine-readable suite and grader metadata lives in [`tasks.toml`](tasks.toml):

1. `apache-pulsar-25865`
2. `arcadedata-arcadedb-4455`
3. `better-auth-better-auth-10070`
4. `bun-sourcemap-leak`
5. `cargo-flight-dispatch`
6. `freecad-spring-clip`
7. `gsea-proteomics`
8. `heat-pump-warranty`
9. `ludo-technologies-pyscn-548`
10. `microsoft-typescript-go-4062`
11. `music-harmony`
12. `mvcc-lsm-compaction`
13. `oxc-project-oxc-22623`
14. `qna-grafana-grafana`
15. `qna-kovidgoyal-kitty`
16. `qna-minio-minio`
17. `qna-paperless-ngx-paperless-ngx`
18. `raullenchai-rapid-mlx-426`
19. `rf-automattic-wp-calypso`
20. `rf-grafana-k6`
21. `rf-mariadb-server`
22. `rf-netdata-netdata`
23. `rf-secdev-scapy`
24. `risk-scorer-replay`
25. `sglang-qwen-burst`
26. `soju06-codex-lb-744`
27. `sound-change-cascade`
28. `tw-grafana-grafana`
29. `tw-kovidgoyal-kitty`
30. `tw-minio-minio`
31. `tw-secdev-scapy`
32. `tw-trufflesecurity-trufflehog`
33. `uefi-bootkit`
34. `vf2-speedup-networkx`
