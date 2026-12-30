<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Compare context or agent setups

For evaluators, researchers, documentation and MCP authors. Choose the track that matches the outcome you want to measure.

| Outcome | Inputs you need | Execution guide |
|---|---|---|
| Better answers from a skill, docs, MCP source or profile | Fixed question set, context variants, answer model and judge | [Treatment comparisons](../evaluating-treatments.md) |
| Better executable work across models or harnesses | Tasks, environment, reference solution and verifier | [Coding harnesses](../coding-harnesses.md) |
| Better work in one repository | Repository manifest, tasks and guidance variants | [Repository evaluation](../repo-evaluation-contract.md) |
| What the content teaches a model | Artifact and probe/judge setup | [Novelty walkthrough](../skill-novelty-walkthrough.md) |

## Before running

1. [Install Dokimi](README.md) and validate your [external evaluation content](../external-content.md). Dokimi does not ship your workload's question set.
2. State the hypothesis and change one experimental factor where possible. An *arm* is one tested configuration; the baseline is its control.
3. Freeze tasks and input revisions. Select models, harness versions and graders explicitly; check their supported capabilities.
4. Validate the grader with negative and reference controls. Size the run before you start: `arms run` and `tasks run` have no spending cap or cost estimate (questions times arms, or tasks times harnesses). `--max-usd` caps `repo run`, `repo hits judge`, `content novelty analyze|atoms|probe`, `content shorten`, `catalog novelty`, `catalog routing`, `skill routing`, `skill sensitivity`, `tools preference`, `eval graph`, `eval skill-coverage`, `eval personas discover`, `eval questions analyze|refine|review`, `eval score checklist|pairwise|pointwise`, `eval judge agreement|validate|wording` and `eval triggers generate --rewrite`. `skill routing` and `catalog routing` are free without `--model`; with `--model` they call a model, at a cost. On most of these leaves `--dry-run` prints the calls and their cost at list prices and calls no model.

## Run and inspect

Use the linked execution guide for the exact input schema and command. The [Q&A pipeline tutorial](../quickstart.md) covers the longer target-to-report flow; it is not a prerequisite for running a single treatment comparison.

**Output:** recorded outcomes and reports for the selected track. Inspect missing cells, errors and per-task differences before aggregates. Compare quality with cost and latency; preserve the task set, model, harness and grader configuration with the conclusion.

## Decide what the experiment supports

Read [results and next steps](results.md) and [comparison statistics](../benchmarking-and-comparison.md#reading-the-significance-tables). An inconclusive result needs more evidence or a better experiment, not an automatic keep/cut decision. A knowledge gain is not a demonstrated task gain.

**Done when:** another evaluator can identify the tested inputs and conditions, understand the uncertainty and limitations, and reproduce the procedure without relying on the illustration.

[Experiment features](../features/experiments.md) · [Grader checks](../features/judging.md) · [Methodology](../methodology.md)

[Coverage development](../development/README.md#coverage-and-relevance) · [Grading development](../development/README.md#grading-evidence)

## AI-Ready visibility scans

`dokimi scan choice` [paid] asks each versioned answer-key phrasing three
times per model by default. Training-only and web-search results are reported
independently. Use an HTTPS route that supports the Responses API's `web_search`
tool and returns its trace. Dokimi marks this mode `NOT RUN` for routes without it.
The judge must use a different provider/model pair from each answering model.
Set `--web-key-env PROVIDER=ENV` for each non-OpenAI web route. The OpenAI
route uses `OPENAI_API_KEY` by default. One route also accepts the variable
name on its own.

```bash
dokimi scan choice --answer-key answer-key.json --model openai/gpt-example \
  --judge anthropic/claude-example --mode web \
  --web-route openai=https://api.openai.com/v1/responses \
  --out results/choice.json --json
```

Choice weights Recall 30%, Rank 20%, Current-Path 30% and No-Retired 20%.
Name the product aliases, competitors, and retired names in the key. The
judge measures the current path, whether the answer recommends the product
first, and whether it recommends retired items without a caveat. Current-Path
also checks any `expected_terms`. Put migration prompts under `migration` for
`CUDA`, `ROCm` and `Arm`. Migration prompts appear in the per-question report.
Product and component Choice use the core questions. Give each core or
migration question a unique ID.

The JSON records answers, citations, original search-source ranks and
competitor mentions. Competitor share is computed separately for training
and web answers. Associate a query-free canonical `page` with a question to
check whether it ranks among the first 10 sources in a search and is cited.
For multiple searches in one answer, the best original rank is used.
Search coverage is available when the trace is usable, including if the judge
fails. The report selects stable answer IDs for human review. Supply `--notes`
with `human_reviews` keyed by ID and a boolean Current-Path verdict. The ID
binds the verdict to the prompt, answer and grading key. The same notes can
supply `page_fixes` keyed by URL, `content_plans`
keyed by question ID, and `freshness` entries for Context7 and DeepWiki with
`updated` dates and source `record` URLs. Apply reviews to the saved answers
with `dokimi scan review` [free]. The updated report lists unmatched IDs in
`unmatched_human_reviews` and keeps the original observation timestamp.

```bash
dokimi scan review results/choice.json --notes reviewed.json --out results/reviewed.json --json
```

Pass `--context7-index uxlfoundation/scikit-learn-intelex` to fetch the latest
published Context7 index date for that exact library. The live observation
takes precedence over the notes for Context7. Missing or inaccessible
timestamps leave the freshness check inconclusive. Record the DeepWiki date
in notes when it can be verified from the service.

Use `dokimi scan choice --dry-run` with the scan arguments to preview
training, web and maximum judging calls before retries. The preview makes
no network calls and writes no artifact. With `--max-usd` it also prints two
list-price estimates of a training scan: one for answers of 400 tokens with a
judge reply of 30, and one for long answers of 2000 tokens with a judge reply of
500 (a reasoning judge bills its reasoning as output). Both lengths are
assumptions, not a bound and not fitted to any run: the real cost depends on
the length of the answers. When the first figure is over the cap, the run is
refused before its first call (exit 3). When only the second is over it, the run
starts and stderr says it may stop mid-run. A figure equal to the cap is not
over it. With `--json` the figures are `data.estimate.usd` and `usd_high`, beside
the assumed token counts; `usd_high` is null whenever `usd` is.
`--max-usd X` checks the settled spend before each call and starts no further
call once it has reached $X; a call that started below $X can take the total
past it, so $X is not a hard ceiling (use the provider's own spending limit if
you need one). `--max-calls N` is exact: it stops before the (N+1)th model or
web call. A stopped scan keeps the
answers made: `--out` gets a `partial` block, an answer the stop reached before
its judge call stays as an `INCONCLUSIVE` row with its answer and web evidence
and no grades, and every answer never made is a NOT RUN row. A mode or
component summary that holds either kind has no Choice value, whatever its
coverage, the exit code is 3 and the JSON status is `budget_stopped` with `cost.cap_usd` and a `limits` entry of
`max_usd` or `max_calls`. `scan review` refuses a partial scan. A web-search
answer reports no price, so a web scan under `--max-usd` is refused before
its first call (exit 3): cap it with `--max-calls`, or scan `--mode training`.
A CLI-login provider has no price either; `--max-usd` on one is exit 2.
Live JSON counts model and web calls. `cost.priced: false` means some pricing
is unavailable and `cost.spent_usd` is the known subtotal. `cost.by_role` splits
those figures between `choice-answer` (the answers and web searches) and
`choice-judge`, with each role's prompt and reply token counts. A role that made
no call has no row. Both token counts of a row are null when no paid call of the
role reported one above 0; otherwise a count of 0 stays 0. Exit 0 means the
requested modes have usable results, 2 means invalid input, and 3 means a
requested mode is inconclusive or was not run.

`dokimi scan replay` [free] recalculates the November pilot using its historical
Choice rules. It exits 0 for usable training evidence, 2 for invalid archive
data, and 3 with JSON status `partial` when the archive is inconclusive.
Run `pytest tests/test_choice_scan.py` after changing the scan or its grading.
