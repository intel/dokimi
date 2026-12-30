<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Q&A pipeline: from target to report

End-to-end recipe for the canonical benchmark flow: target → preflight → fixed question/task set → `without_docs` vs `with_docs` answer generation → judge scoring → report.

For the static documentation benchmark (`coverage`, `freshness`, `readability`,
`example_pass_rate`), see the top-level [README](../README.md#static-benchmark-metrics).


## Prerequisites

### 1. API keys

```bash
# OpenAI (question generation, answering)
export OPENAI_API_KEY="sk-..."

# Anthropic (judging — separate provider to reduce self-evaluation bias)
export ANTHROPIC_API_KEY="sk-ant-..."

# GitHub (optional — raises persona-discovery rate limit from 60 to 5000/hour)
export GITHUB_TOKEN="ghp_..."
```

### 2. Dependencies

```bash
pip install dokimi               # released package
# or, from a source checkout:
pip install -e ".[dev]"          # package + dev tooling
# or, dependencies only:
pip install -r requirements.txt
```

The package install provides the `dokimi` console entry point used below.
`python -m dokimi …` is equivalent. The dependencies-only route installs no `dokimi` command: run `python -m dokimi …` from the inner `dokimi/` package directory in its place. Source-install and requirements-file commands run from the inner `dokimi/` package directory; see [installation](start/README.md#install).

The pipeline degrades gracefully if optional deps are missing — see
[Troubleshooting](#troubleshooting).

## Content setup

`onetbb` ships in the package's product registry, and `benchmark run` discovers personas and generates its own questions, so the canonical flow below needs only the credentials above. For a fixed comparison, pass `--questions-root <dir>` with an `onetbb_golden.json` in it; that set then replaces the generated questions. [External content](external-content.md) covers your own targets and question sets. For a first skill or repository check, use [Start here](start/README.md).

## Canonical flow

Use this path after installation, credentials and content setup. Manual persona/question/answer/eval commands below are advanced debugging tools.

```bash
dokimi benchmark preflight --target onetbb
dokimi benchmark run --target onetbb
```

Defaults: `results/<target>_final/`, `anthropic/claude-haiku-5-5` answer model, `openai/gpt-6.2-sol` judge, semantic-only retrieval with `top_k=3`, and `without_docs` vs `with_docs` arms.

For fair model/context comparisons, reuse the seed questions and keep the judge fixed:

```bash
dokimi benchmark run --target onetbb --judge anthropic/claude-sonnet-5-5 --out-dir results/onetbb_seed
dokimi benchmark run --target onetbb --questions-from results/onetbb_seed --model openai/gpt-6-astra --judge anthropic/claude-sonnet-5-5
```

0.2.0 and earlier spell this flag `--output-dir`.

See [user-flow.md](user-flow.md) for target/generalization rules.

## Pipeline

0.2.0 and earlier spell the `--out` flags in these steps `--output`.

Commands use the installed CLI. For source-relative paths, run from the inner `dokimi/` package directory, not the outer checkout root. Use
`--help` on any subcommand for the full option list.

### Step 1 — Discover personas

```bash
dokimi eval personas discover \
  --product oneTBB \
  --repo uxlfoundation/oneTBB \
  --count 5 \
  --save-analysis
```

Reads the GitHub repo (README, issues, API patterns), generates 5–8 user
personas via LLM, and writes `personas/oneTBB.json`. Each persona has `id`,
`name`, `description`, `skill_level`, `concerns`, and `typical_questions`.
Add `--dry-run` to price the call first (it reads the repo and calls no model); `--max-usd X` makes the call only if its estimate is within X, else it exits 3.
Add `--json` for one `cli_output.v1` document on stdout. `data` holds the persona count on success or the
estimate for a dry run or a pre-call refusal.

Review and approve:

```bash
$EDITOR personas/oneTBB.json
dokimi eval personas validate --file personas/oneTBB.json
```

### Step 2 — Generate questions

```bash
dokimi eval questions generate \
  --product oneTBB \
  --personas personas/oneTBB.json \
  --count 2 \
  --validate \
  --model openai/gpt-6.1-sol
```

Extracts seed topics from the docs, generates questions per persona × topic,
LLM-validates them (threshold 60/100), and deduplicates via embeddings
(similarity > 0.85). Expected output: ~30–50 unique questions in
`questions/oneTBB.json`.

A verdict needs enough questions: a `—` means the set was too small to give a verdict, and a `no` means the evidence did not clear 0.05, not that there is no effect; at 8 questions a `no` is weak evidence ([how many questions a verdict needs](benchmarking-and-comparison.md#how-many-questions-a-verdict-needs)).

### Step 3 — Generate context-arm and baseline answers

```bash
dokimi answers generate \
  --product oneTBB \
  --questions questions/oneTBB.json \
  --out answers/oneTBB.json \
  --model openai/gpt-6.1-sol \
  --top-k 3 \
  --rerank-threshold 0.3 \
  --debug-retrieval
```

For each question, two answers are produced: context arm (retrieved via the
configured `--doc-source`, default Context7) and baseline (model knowledge
only). Use `--doc-source local:<path>` or `--doc-source url:<url>` for
alternative sources — see [adding-doc-source.md](adding-doc-source.md).

### Step 4 — Score answers

```bash
dokimi eval score pointwise \
  --product oneTBB \
  --answers answers/oneTBB.json \
  --out eval/oneTBB.json \
  --judge anthropic/claude-sonnet-5-5
```

LLM-as-judge scores each answer on five 0–100 dimensions
(correctness, completeness, specificity, code_quality, actionability), then
computes an aggregate and the context-arm minus baseline delta.

Multi-judge panel:

```bash
dokimi eval score panel \
  --product oneTBB \
  --answers answers/oneTBB.json \
  --out eval/panel/oneTBB.json
```

### Step 5 — Generate the analysis report

```bash
dokimi report generate \
  --product oneTBB \
  --eval eval/oneTBB.json \
  --questions questions/oneTBB.json \
  --out reports/oneTBB.md \
  --format markdown
```

`reports/oneTBB.md` contains summary stats (min/max/avg context-arm/baseline/delta),
top-N best and worst answers, top improvements and degradations, topic and
persona clustering, and recommendations. The summary stats cover only the questions
scored in both arms; questions scored in one arm are counted and left out of them, and
`report eval` computes the same numbers from the same file. The `reports/` directory is
git-ignored.

### Step 6 — Dashboard (optional)

```bash
dokimi dashboard generate --results-dir .
```

Aggregates per-library results into `DASHBOARD.md` / `dashboard.json` for cross-library
comparison. It reads every `eval/*.json`, `eval_*.json` and `evaluations/*.json` under
`--results-dir` (default `results`). With `.`, that includes step 4's `eval/oneTBB.json` and the
`results/onetbb_seed` and `results/onetbb_final` runs from the `benchmark run` steps, so oneTBB appears once per file. The panel file sits in `eval/panel/`, which the pattern does not match. Like `report generate`, it averages both
arms and the delta, per library and per question source, over the questions scored in
both arms; a run that scored one arm only shows that arm's mean.

## Full run (single command)

```bash
PRODUCT=oneTBB
REPO=uxlfoundation/oneTBB

dokimi eval personas discover --product $PRODUCT --repo $REPO --count 5 && \
dokimi eval personas validate --file personas/$PRODUCT.json && \
dokimi eval questions generate --product $PRODUCT --personas personas/$PRODUCT.json --validate && \
dokimi answers generate --product $PRODUCT --questions questions/$PRODUCT.json --model openai/gpt-6.1-sol \
  --out answers/$PRODUCT.json && \
dokimi eval score pointwise --product $PRODUCT --answers answers/$PRODUCT.json --judge anthropic/claude-sonnet-5-5 \
  --out eval/$PRODUCT.json && \
dokimi report generate --product $PRODUCT --eval eval/$PRODUCT.json --questions questions/$PRODUCT.json --out reports/$PRODUCT.md
```

Advanced manual pipeline wrapper:

```bash
dokimi evaluate --product $PRODUCT --repo $REPO
```

## Output layout

| File | Content |
| --- | --- |
| `personas/<product>.json` | 5–8 user personas |
| `questions/<product>.json` | Validated, deduped questions |
| `answers/<product>.json` | Context-arm/baseline answer pairs + retrieval metadata + token counts |
| `eval/<product>.json` | Per-question scores (5 dimensions) + aggregates + deltas |
| `reports/<product>.md` | Human-readable analysis (git-ignored) |
| `DASHBOARD.md` | Cross-library summary |

Curated *inputs* live under `data/` (`data/skills/fastcontext/`,
`data/agent_profiles/`, `data/explore_tasks/`) — the fixtures the framework's own
examples and tests need. Question sets, product skills and personas are
evaluation content, kept in a separate content repository and passed in by path
(`--questions <path>`, `--questions-root <dir>`, `skill:<path>`) —
[external-content.md](external-content.md) walks through pointing the framework
at such a checkout.
Everything the pipeline produces — answers,
eval scores, benchmark snapshots, reports — stays under the git-ignored
`answers/`, `eval/`, `baselines/`, `reports/` and `results/` directories. See
[`data/README.md`](../data/README.md). `dokimi runs list` lists the
artifacts under `results/` ([runs.md](runs.md)).

## Cost estimate

For 35 questions on the defaults, `claude-haiku-5-5` ($0.10/$0.50 per MTok input/output)
answering, `gpt-6.1-sol` ($2/$10) generating and `gpt-6.2-sol` ($2/$10) judging:

| Step | Calls | Approx. cost |
| --- | --- | --- |
| Persona discovery | a few | $0.20 |
| Question generation | ~35 | $0.20 |
| Answer generation | ~70 (context arm + baseline) | $0.10 |
| Judge scoring | ~70 | $5 |
| **Total** | | **~$5.50** |

The estimate scales earlier measurements by the current models' list prices.
Use the new defaults for both sides of a comparison.
[Default models](benchmarking-and-comparison.md#default-models)

Costs scale roughly linearly with question count. Token counts are recorded
per answer in `answers/<product>.json`.

## Exit codes

`dokimi` commands use these codes, so a script can tell a bad invocation from a
failed check.

| Code | Meaning | Examples |
|------|---------|----------|
| 0 | The command ran and, if it checks something, the check passed. | |
| 1 | A verdict or a gate that ran and failed, or a runtime failure the command reports (a model call, a model call that failed and the run went on, a run, a clone or fetch); `skill routing`, `content novelty atoms`, `probe` and `analyze` and `catalog routing` write their result first, with a status that is not `ok` where the file has one, while `tools preference` and `repo hits judge` record the failed item in their output and exit 0, as `eval score panel` records a lost vote and exits 0 while every question keeps its quorum and every panelist has voted; a crash that escapes is 5. `eval judge validate --strict` and `eval leak`/`eval redteam` that fail as blocked. | `baseline compare --max-context-drop 0` over a regression, `repo reach` with a harness binary that cannot run, `eval triggers generate --fail-on warn` over a lint finding |
| 2 | A bad invocation: a missing, unreadable or malformed input file (a file whose `schema_version` names a schema it does not satisfy, such as a `novelty.v1` run without `model` at `content novelty retest`, is malformed: `<flag> <path> is not a valid <kind> artifact`), a configuration the agent's CLI rejects (`repo run --tools all` with a `.mcp.json` the CLI does not accept: refused before any cell runs), a device given as one (`<flag> <path>: not a file`), a flag combination the command refuses, an output file that cannot be written, a missing provider credential, a source string that is malformed, unpinned or not a repository root. | `baseline save` on a bad eval file, `evaluate --questions` on an empty or non-JSON file (`--questions <path>: <reason>`), `benchmark preflight` with no golden set, `repo scan --manifest ../x.yaml` |
| 3 | Inconclusive: the run stopped short because a budget ran out (`--max-usd`, or a call with no price) and kept the partial output (`tools preference`, `content novelty atoms`, `probe` and `analyze`, `skill routing` and `catalog routing`, `repo run` when the batch budget is the only reason a cell was not started (with a cell error or a failed probe too it exits 1, 5 for a cell that crashed of the machinery; a batch that started no cell exits 1), and `repo hits judge`; a stop on a permanent provider error, on 3 judge calls in a row failing with one error, or a `skill routing`, `content novelty atoms`, `probe` or `analyze` or `catalog routing` run with a failed model call (for `probe` and `analyze`, a probe answer or judge grade call too; for `atoms` and `analyze`, a faithfulness check call, and for `analyze` the need-graph call), exits 1; `eval personas discover` refuses its one call before it runs, so nothing is written), or the result is undecided (`trace consistency --contract`: a rule depends on an unlabelled write; `eval judge validate`: a pass whose interval straddles the gate, or a variant no pair was built for, with `--strict` making it 1; `eval leak`: an item that could not be checked, or none could; `eval redteam`: a graded question not measured, or nothing graded; `eval judge agreement --strict`: an arm NOT MEASURED, or no arm to compare; `repo security --fail-on`: an unfinished cell or an arm with no measured cell, when no arm failed and every model has a baseline cell). | `tools preference --max-usd 5` with calls not run; `eval judge validate` with too few bases |
| 4 | Invalid: the result is not comparable or not trustworthy: a model that differs from the baseline's, or one that cannot be verified, under `baseline compare --strict` or the regression gate (`--max-context-drop` or `--max-lift-drop`); under `repo security --fail-on`, a model with no baseline cell when no arm failed; under `eval judge agreement --strict`, an arm JUDGE-DEPENDENT; under `runs baseline save --expect-previous`, a baseline that no longer points to the run expected (a stale baseline, the pointer left as it was). | `baseline compare --strict` over a baseline scored with another judge |
| 5 | Infrastructure failure: a crash (an uncaught exception) in any command, with its traceback on stderr. For a command that emits the cli_output document, `--json` prints its `infra` document on stdout first. Also a `repo run` cell that crashes (a harness that exits nonzero before its first trace line, unless the cap killed it, a docker daemon or CLI failure that stops the agent, a scratch directory that vanished): the batch keeps the other cells and exits 5. | `backends --json` when `detect` raises; `repo run` with the docker daemon down |

The codes are the names `EXIT_USAGE`, `EXIT_FAILURE`, `EXIT_INCONCLUSIVE`, `EXIT_INVALID` and `EXIT_INFRA` in
`dokimi/exit_codes.py`, and the commands exit with those names; that module and this table list the same codes.

`repo run --json` prints one `cli_output.v1` document on stdout instead of the summary line: the batch summary under `data`, the batch directory under `artifacts.batch_dir` (a run refused before any cell keeps no new batch directory, and its document then has no `batch_dir`; on Windows the open `_eval/lock` cannot be removed, so a run refused after taking it keeps that file and its directories, and the document names `batch_dir`), and a verdict from the exit code (`pass` for 0, `inconclusive` for 3, `fail` for 1, `infra_error` for 5, `invalid` when the batch never started). Its own lines go to stderr. Each cell's grade stays in that cell's `result.json`.

`trace inspect --summary --json` writes the full comparison under `data` and
exits 1 when any trace is `invalid`, `partial` or `no_usage`. Conflicting flags
exit 2. See [Context trace comparisons](context-window.md#compare-prompt-tokens-across-traces).

A command that validates its input and then runs exits 2 for the first and 1
for the second. Not every command follows this yet: `repo run` and
`eval check` exit 2 for a source that does not parse, a pinned local path inside a repository, a `--cache-dir` (or `$DOKIMI_REPO_CACHE`) that is not a usable directory or a `--cache-root` or `--cache NAME=DIR` that is not one (and, with `--schema-only` only, a task `setup_patch` or `review_patch` link that a run would refuse because it leaves the repository or the task directory),
but still exit 1 for other input refusals (a missing or malformed manifest, a bad arm; the `✗` lines;
a `.mcp.json` the CLI rejects under `--tools all` is exit 2 before any cell;
a `--manifest` path that leaves the source tree as typed is exit 2, pinned or not, as a source refusal; a link in the tree that leads out of it is exit 1), and
`tools preference` exits 1 when every call failed and 3 when `--max-usd`
or an unpriced model stopped it short, and `eval personas discover` exits 3 when its `--max-usd` refuses the one call. `repo run --max-usd` exits 3 when the batch budget stops cells and nothing else went wrong
(with a cell error or a failed probe too it exits 1, and 5 for a cell that crashed of the machinery), and
`repo hits judge --max-usd` exits 3 when the budget or an unpriced call stops it, and 1 when 3 judge calls in a row failed with one error.
`content novelty atoms`, `probe` and `analyze` and `skill routing` and `catalog routing` exit 3 when
the budget or an unpriced call stops them and they keep a partial file, and 1 when they keep
nothing (`content shorten`, and a stop that leaves no partial file: "nothing was written") or a permanent provider error
stopped them or a model call failed and the run went on (`catalog novelty` exits 1 too, once it has written
its rows, when any skill it took on is `partial`, `error` or not run, or is `ok` with a model call that failed: its row then holds `failed_calls`).
`eval coverage` exits 3 when a budget or Ctrl-C stops its mapping. The map keeps completed mappings and draws for a rerun.
It exits 1 when a permanent provider error stops it (no key, an unknown model, a refused account; fix the provider and rerun). `eval draft-evals` exits 3 when a budget stops its drafting (the
drafts made before the stop are kept, and a rerun drafts every target again) and 1 when a permanent provider error stops
it or a draft call fails and the run goes on. Drafting never runs on an unmapped eval set (exit 2).
A `--judge2` second judge that the budget or an unpriced call stops in its own stage makes `probe` and `analyze` exit 3, and one that a permanent provider error stops makes them exit 1,
after the result is written with its `judge2.stopped` (the result is kept, not a partial file).
`skill sensitivity` exits 1 once it has saved its result when a model call failed and the run went on, as `skill routing` does.
`eval score pointwise`, `eval score pairwise`, `eval score checklist`, `eval judge wording`, `eval judge agreement` and `eval questions refine` exit 1 once they have saved their report and printed its "saved" line when a model call was lost and the run went on (a judge or gap-fill call that failed, or a reply that did not parse after the retries), with the count of lost calls and the report's path on stderr; `eval judge agreement --strict` exits 1, not 3 or 4, when a call was lost.
`answers generate`, `evaluate`, `benchmark run`, `benchmark batch`, `arms run`, `arms matrix-run`, `subjects run`, `eval questions generate` and `eval score reference` exit 1 once they have saved their files when a model call was lost and the run went on, with the count of lost calls of all calls and the report's path on stderr. A lost call is an answer call that failed or returned nothing (in an agentic arm too), a judged answer the judge gave no score, a question generation call or a `--validate` scoring call that failed, and, counted by check, a `judge` check of `eval score reference` whose call failed (`--no-judge` loses none). A document source that could not be read is no model call and does not change the exit code. A stop that ends the whole run keeps its own message and exit code. `skill pilot` runs `arms run` and `eval score reference` as its own steps and goes on to its report.
`eval score panel` counts a lost vote for each panelist call on one answer that gave no valid score (the call failed, or its reply did not parse after the retries). Once it has saved its report and printed its "saved" line, it exits 1 when a question got no verdict on an answer because of lost votes (every panelist failed on it, or fewer votes than the quorum, a majority of the panelists, were valid), with the count of such questions of all questions judged and the report's path on stderr, and when a panelist gave no valid vote in the whole run, with its role and first error on stderr; it exits 0, with the count of lost votes and the report's path on stderr, when votes were lost but every question kept its quorum and every panelist voted at least once. An answer that is missing or empty makes no call and is no lost vote. When every call fails, for a missing provider credential too, it exits 1, not 2.
`eval triggers generate --rewrite` exits 1, with the stop reason on stderr and no set written, when a permanent provider error (an invalid key, an unknown model) stops its rewrite calls; a cap stop exits 1 the same way.
`eval skill-coverage` exits 1, with the stop reason on stderr and no map written, when a permanent provider error, or a transient one (a rate limit, an outage, a timeout) that ran out of retries, stops its two calls.
`eval skill-coverage` exits 1 too, with the stop reason on stderr and no map written, when `--max-usd` stops it mid-run, after its first call; a `--max-usd` below its estimate, or a `--max-calls` below its two calls, exits 3 before the first call.
A call with no price is a budget stop (row 3): when the very first call of `content novelty atoms`, `probe` or `analyze`, `skill routing` or `catalog routing` has no price, they exit 3, and the stop writes its partial file, which is kept even when the file holds nothing or one answer.
`eval personas discover` prices its one call from the price list before it is made, so a reply with no price is no stop for it: it writes its personas and exits 0.
`eval questions analyze` and `eval questions review` take a call with no price, the first or a later one, as a mid-run budget stop: `analyze` exits 1, and `review` exits 3 when the stop leaves a checkpoint from this run and 1 when no complete review was saved.
`eval questions analyze` and `eval questions review` exit 3 before the first call if `--max-usd` is used with a CLI login.
`eval questions analyze` exits 1 on a mid-run budget stop and discards completed classifications.
`eval questions review` exits 3 if a mid-run stop leaves a checkpoint from this run, or 1 if it saved no complete review.
Its JSON records how many questions were planned and how many were reviewed.

Each of these commands accepts `--json` and prints one `cli_output.v1` document to stdout.
`eval questions analyze` puts the quality summary in `data` and the saved report path in `artifacts.out`.
`eval questions review` puts the panel summary or saved checkpoint count in `data` and its report path in `artifacts.out`.
A dry run puts the estimate in `data` and exits 0. A clean measurement is `complete` and exits 0.
After saving a report with failed model calls, either command exits 1. With `--json` its status is `partial` if any calls succeeded or
`failed` if every call failed. An exit-3 budget stop reports `budget_stopped`.

`eval judge agreement` with a repeated `--judge` and `eval score pairwise` exit 1, not 2, when
every judge call fails, a missing provider credential included.

`trace inspect` in detailed mode, `trace consistency` and `trace prefilter` exit 2 when no trace or session reads. `trace consistency --contract` exits 3 when a rule remains inconclusive.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| LLM calls fail / wrong provider | All providers go through LiteLLM (`dokimi/llm.py`); set the matching `*_API_KEY` and pass `--model PROVIDER/MODEL`. LangChain is used only by `eval score ragas`, which wraps its judge in `ChatOpenAI`/`ChatAnthropic`; it and ragas come with the `ragas` extra (`pip install 'dokimi[ragas]'`). |
| `No module named numpy` | Pipeline falls back to exact-text dedup; install numpy for embedding-based dedup |
| `GitHub client not available` | Pipeline uses `gh` CLI fallback; `pip install PyGithub` to silence |
| Context7 timeout | Raise `context7.timeout` in `dokimi/config/products.yaml` (or in a config/products.yaml of your own in the working directory) |
| Rate limiting | OpenAI 10K TPM default, Anthropic 10K TPM default; lower `--concurrency` |

## Where to look next

- [adding-doc-source.md](adding-doc-source.md) — point the pipeline at local
  files, a single URL, or a custom MCP-style client.
- [architecture.md](architecture.md) — high-level data flow and module
  boundaries.
- [contributing-metric.md](contributing-metric.md) — add a new static
  documentation metric.
- [contributing-terminal-bench-task.md](contributing-terminal-bench-task.md)
  — add an executable oneTBB / oneAPI task.
- [methodology.md](methodology.md) — model roles, question types, judging, and
  trust checks.
