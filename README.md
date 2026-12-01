# harness-bench

[![CI](https://github.com/demian-arenas/harness-bench/actions/workflows/ci.yml/badge.svg)](https://github.com/demian-arenas/harness-bench/actions/workflows/ci.yml)
![Python 3.12-3.13](https://img.shields.io/badge/python-3.12--3.13-3776ab?logo=python&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

This repository combines two things: **(a)** a clean-room, reusable **evaluation accounting, scheduling, and paired-statistics kernel** for coding-agent benchmarks (with an offline fixture runner and a single-turn OpenAI-compatible HTTP runner), and **(b)** a reproducible **re-analysis of 1,725 sanitized coding-agent cells** exported from an earlier private container stack across **34 public software-engineering tasks** on a fixed model (**GPT-6.1 Terra**, `reasoning effort: high`).

## Key Finding — Small-N Point Estimates vs. 10-Repetition Confirmation

In an exploratory 3-repetition sweep ([Study B](studies/study_b_7harness_sweep/report.md), 714 scored cells across 7 harnesses), point estimates put custom harness wrappers **+3 to +5 percentage points** ahead of stock tooling (`droid-factory-config` 47.1%, `t3-droid` 45.1% vs. stock `droid` 42.2%)—even though Holm-adjusted tests already showed `p_holm = 1.00` with ±10 pp confidence intervals.

Running an independent **10-repetition paired confirmation** ([Study A](studies/study_a_10rep_confirmation/report.md), 1,011 scored cells, 3 Droid-wrapper harnesses, 34 tasks) reversed those point estimates:

- **No significant pass-rate gain.** No pair survives Holm-Bonferroni correction (`p_holm >= 0.19`; 80%-power MDE ~7.7–8.8 pp). Bonferroni-adjusted 95% CIs rule out gains larger than **~1.2 pp** for `t3-droid` and **~2.8 pp** for `droid-factory-config`. The ordering `droid >= droid-factory-config >= t3-droid` holds on the **20 deterministic-verifier tasks** alone (`51.5%` / `50.0%` / `48.0%`), so it is not driven by LLM-judge noise alone.
- **Clear cost and latency overhead.** Per-attempt cost rose **+10.9%** (`droid-factory-config`) and **+29.5%** (`t3-droid`), both `p_holm < 0.025`. Mean wall-clock rose **+0.48 / +0.54 min/attempt** (`p_holm < 0.025`; median `+0.27` / `+0.76` min), because wrappers issued more turns and 15%–45% more input tokens.

Per-pair CIs, exact p-values, cache-rate effects, and arm-selection rationale are in [`docs/methodology.md`](docs/methodology.md) and [`studies/README.md`](studies/README.md).

## Provenance & Scope

The 1,725-cell datasets under `studies/` were collected on **GPT-6.1 Terra** (`effort: high`) using an earlier private container-execution stack and exported here as sanitized cell-level CSVs (outcomes, durations, token counts, and API-equivalent micro-USD costs using [`studies/pricing_table.toml`](studies/pricing_table.toml) and [`studies/tasks.toml`](studies/tasks.toml); no raw prompts, transcripts, or container harness configs). Consequently, the committed CSVs preserve the original anonymized `cell_id` identifiers rather than IDs produced by this repository's dispatcher, and this repository does not bundle Docker agent harness runtimes.

`harness-bench` is a clean-room open-source kernel implementing the evaluation control-plane invariants and analysis pipeline:

1. **Transactional SQLite budget ledger ([ADR-001](docs/decisions/ADR-001-fail-closed-budget-ledger.md)):** `BEGIN IMMEDIATE` pre-request reservation, 64-digit `Decimal` ceiling micro-USD settlement, fencing on truncated/malformed HTTP responses and transport errors, internal rate-card integrity replay, and read-only global spend carry (including crash-fencing orphaned reservations) across reseals.
2. **Deterministic task-blocked scheduling & `carry` ([ADR-002](docs/decisions/ADR-002-carry-over-and-resealing.md)):** SHA-256 sealed schedules (`schedule_sha256` independent of `code_version`), single-writer root locking (`root/.lock`), bounded concurrent workers (`ThreadPoolExecutor`), retry & `infra_streak` guards, and fail-safe ordered, idempotent mid-campaign carry (ledger spend first, then scored attempts, across two SQLite databases) rejecting identical `seal_sha256` reuse.
3. **Paired statistical inference ([ADR-003](docs/decisions/ADR-003-paired-statistics-and-failure-inclusive-metrics.md)):** Task-level pairing (`N=34`), exact/Monte Carlo sign-flip permutation, Holm-Bonferroni correction, task-level bootstrap 95% CIs, Student-$t$ / Bonferroni CIs, grader stratification (`verifier` vs. `llm-judged`), and Student-$t$ MDE cross-checked against `scipy.stats`.
4. **Pluggable `CellRunner` seam & full CLI:** Ships with both a deterministic offline fixture simulator (`fixtures/`) and a single-turn stdlib OpenAI-compatible HTTP adapter (`runners/openai_http.py` with `.env` support), exposed via `harness-bench schedule | run | carry | collect | analyze | verify-studies | report | demo`.

### How This Repository Was Built

This public repository was extracted as a clean-room reimplementation of the accounting, carry-over, and paired-statistics components from the earlier private evaluation program so the methodology and 1,725-cell dataset could be shared without private infrastructure details or transcripts (the initial public export was committed as a single clean-room snapshot). Implementation was agent-assisted under direct human architectural specification, code review, adversarial audit, and deterministic test/artifact verification.

## Verify Offline in Under a Minute ($0, 0 API Keys)

`uv sync --frozen` downloads the locked dependencies once. After that, `make check` and `make demo` run fully offline with zero API calls and `$0` spend.

```bash
uv sync --frozen  # one-time dependency install (network)
make check        # offline: lint, strict mypy, AST boundaries, hygiene, pytest + scipy, drift
make demo         # offline: crash -> fix -> reseal -> carry + 1,725-cell HTML/SVG report
```

## Architecture

```mermaid
flowchart LR
    S["Schedule\n(SHA-256 Sealed)"] --> D["SQLite Dispatcher\n(Workers + Carry)"]
    D --> R["CellRunner\n(Fixtures / HTTP)"]
    R --> L["Budget Ledger\n(Reserve / Settle / Fence)"]
    D --> A["Paired Stats\n(Permutation + Holm)"]
    L --> A
    A --> O["Reports & SVGs\n(Drift-Checked)"]
```

## Harnesses Evaluated (Fixed Model: GPT-6.1 Terra, `effort: high`)

| Harness | Configuration |
|---|---|
| `droid` | Stock Factory Droid CLI (`1.10.0`), default system instructions and tools |
| `droid-factory-config` | Droid CLI with custom task-profile rules, skills, and workflow prompts |
| `t3-droid` | T3 Code orchestration wrapper driving `droid-factory-config` over ACP daemon |
| `t3-codex` | T3 Code driving Codex app-server directly (Study B) |
| `omp-practical` | Oh-My-Pi CLI using its `practical` preset (Study B) |
| `t3-claude` | T3 Code driving Claude Code SDK routed to GPT-6.1 Terra via Messages bridge (Study B) |
| `claude-ng-sdlc` | Claude Code with `ng-sdlc` spec-approval workflow plugin routed to GPT-6.1 Terra (Study B) |

## Empirical Results (Generated from `studies/*/cells.csv`, CI Drift-Checked)

In the outcome tables below, `USD`, `$/att`, and `$/pass` are settled spend only (fenced worst-case reservations are reported separately), and `Mtok` is total input megatokens (uncached + cache read + cache write) across all attempts.

All costs use explicit API-equivalent rates loaded from [`studies/pricing_table.toml`](studies/pricing_table.toml) and count **every physical attempt** (passing, failing, `infra_invalid`, and superseded reruns). Aggregate `Cache` is token-weighted; paired `Cache read (pp)` averages per-attempt ratios within each task so small and large tasks carry equal weight in paired inference.

**Operational caveats.** Budget fencing is deliberately conservative: each unreceipted request stays fenced at a worst-case `$3.585` reservation, which left `$118.31` fenced in Study A (stopping it on `budget_guard` with 9 cells unrun) and `$326.24` in Study B. This is a known fail-closed trade-off; a production system would use dynamic reservations. Study B also contains `101` superseded reruns across `87/714` cells (`12.2%`, `11` verdict flips) caused by a mid-sweep judge migration and host OOMs; see [`studies/README.md`](studies/README.md).

### Study A — 10-Repetition Paired Confirmation (1,011 Scored Cells, 1,014 Attempts)

<!-- BEGIN:GENERATED:study_a_outcomes -->
| Harness | Passed | Att | USD | $/att | $/pass | Hours | Med min | Cache | Mtok |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `droid` | 162/337 (48.1%) | 338 | 45.93 | 0.136 | 0.28 | 43.2 | 5.3 | 96.1% | 370.5 |
| `droid-factory-config` | 152/337 (45.1%) | 337 | 50.78 | 0.151 | 0.33 | 45.9 | 5.5 | 96.3% | 426.7 |
| `t3-droid` | 146/337 (43.3%) | 339 | 59.63 | 0.176 | 0.41 | 46.3 | 6.0 | 96.7% | 537.1 |
| **All** | **460/1011 (45.5%)** | **1014** | **156.34** | **0.154** | **0.34** | **135.4** | **5.6** | **96.4%** | **1334.3** |
<!-- END:GENERATED:study_a_outcomes -->

#### Paired Per-Task Inference (`A - B`, 34 Tasks)

<!-- BEGIN:GENERATED:study_a_pairwise -->
| Comparison (`A - B`) | Pass rate (pp, 95% CI, Holm p) | USD/attempt (95% CI, Holm p) | Min/attempt (95% CI, Holm p) | Cache read (pp, Holm p) | MDE (80%) |
|---|---|---|---|---|---:|
| `droid-factory-config - droid` | -2.9 [-7.4, 1.2], p=0.53 | +0.014 [0.002, 0.030], p=0.02 | +0.48 [0.21, 0.82], p=0.002 | +0.6, p=0.02 | 7.7 pp |
| `t3-droid - droid` | -4.7 [-9.1, -0.6], p=0.19 | +0.040 [0.028, 0.056], p<0.001 | +0.54 [0.09, 0.90], p=0.02 | +2.7, p<0.001 | 7.8 pp |
| `t3-droid - droid-factory-config` | -1.8 [-7.1, 3.2], p=0.60 | +0.026 [0.012, 0.041], p<0.001 | +0.06 [-0.44, 0.48], p=0.82 | +2.1, p<0.001 | 8.8 pp |
<!-- END:GENERATED:study_a_pairwise -->

![Study A Paired 95% Bootstrap CIs](docs/assets/study_a_paired_ci.svg)

![Study A Failure-Inclusive Spend Decomposition](docs/assets/study_a_cost_decomposition.svg)

### Study B — 7-Harness Exploratory Sweep (714 Scored Cells, 846 Attempts)

<!-- BEGIN:GENERATED:study_b_outcomes -->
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
<!-- END:GENERATED:study_b_outcomes -->

![Study B Pass Rate vs USD/Pass Scatter](docs/assets/study_b_frontier.svg)

## CLI Commands

```bash
# 1. Seal a deterministic task-blocked schedule
uv run harness-bench schedule --tasks t1,t2 --harnesses stock,config-v2 \
  --repetitions 5 --seed 42 --code-version v1 --output .runs/seal-v1.json

# 2. Execute a campaign root (offline fixture or live OpenAI-compatible HTTP via .env)
uv run harness-bench run --seal .runs/seal-v1.json --root .runs/attempt1 \
  --runner fixture --max-workers 4 --limit-usd 50 --guard-usd 5
# Live API mode: --runner openai-http --dotenv .env

# 3. Reseal after a fix and carry scored cells + all archived ledger spend
uv run harness-bench schedule --tasks t1,t2 --harnesses stock,config-v2 \
  --repetitions 5 --seed 42 --code-version v2 --output .runs/seal-v2.json
uv run harness-bench carry --source-root .runs/attempt1 --dest-root .runs/final \
  --dest-seal .runs/seal-v2.json --limit-usd 50 --guard-usd 5

# 4. Export failure-inclusive cells.csv across chronological roots (read-only)
uv run harness-bench collect --study-id my-study \
  --roots .runs/attempt1,.runs/final --output .runs/cells.csv

# 5. Analyze any sanitized cell CSV into JSON, Markdown, and SVG/HTML
uv run harness-bench analyze --cells studies/study_a_10rep_confirmation/cells.csv \
  --output-dir .runs/study_a

# 6. Verify committed studies & SVGs byte-for-byte, render reports, or run demo
uv run harness-bench verify-studies
uv run harness-bench report --output-dir .runs/report
uv run harness-bench demo --output-dir .runs/demo
```

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — Layer boundaries, SQLite schemas, concurrency model, and invariants.
- [`docs/methodology.md`](docs/methodology.md) — Experimental design, statistical power, grader stratification, API-equivalent accounting, and threats to validity.
- [`studies/README.md`](studies/README.md) & [`studies/tasks.toml`](studies/tasks.toml) — CSV schema, sanitization contract, deviations, rerun sensitivity, and the 34-task verifier/judge manifest.
- Architecture Decision Records: [`ADR-001`](docs/decisions/ADR-001-fail-closed-budget-ledger.md), [`ADR-002`](docs/decisions/ADR-002-carry-over-and-resealing.md), [`ADR-003`](docs/decisions/ADR-003-paired-statistics-and-failure-inclusive-metrics.md).

## License

MIT — see [`LICENSE`](LICENSE).
