<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Which sentence of a description moves selection?

`skill sensitivity` asks a model to choose the skill from the same cards as
[`skill routing --model`](skill-novelty.md#can-the-artifact-be-selected-at-all), once with the description
whole (the baseline) and once for each sentence of it with that sentence removed. Every arm
collapses whitespace in the gold description to single spaces. The change in selection rate,
with a paired interval over the queries, says how much each sentence carries.

```bash
python cli.py skill sensitivity skill:skills/vllm-xpu-run \
  --against skills --queries queries.json \
  --model amazon-bedrock/claude-haiku-5-5 --reps 2 --out sensitivity.json
```

`queries.json` holds requests a user would write for this skill, written without looking at its
description or headings (a JSON list, or one per line). Headings are not offered as a source: they
would set the skill's own relevance.

## Reading the result

`skill sensitivity --json` prints one `cli_output.v1` document with the estimate or ablation
results under `data` and the saved file under `artifacts.out`. Exit 0 is `complete`, exit 1
reports `partial` or `failed`, and an exit-3 budget stop is `budget_stopped`.

The saved file is a `skill_sensitivity.v1` artifact (`dokimi/schemas/skill_sensitivity.v1.json`):
it opens with `schema_version` and the run envelope (`run_id`, `dokimi_version`, `dokimi_commit`),
so `runs list` finds it. Its `status` is `ok` for a measurement; `partial` and `failed` are not
finished ones, and `dokimi.artifacts.load_artifact` refuses them. When `--out` already holds a
finished result, a `partial` or `failed` one goes to `<out stem>.partial.json` beside it instead.
A file saved before the schema has neither key.

| Field | Meaning |
|---|---|
| `baseline.selection_rate` | The model picks the gold card in this share of calls, with the full description |
| `sentences[i].baseline_rate`, `ablated_rate` | Mean per-query selection rates over queries with a reply in both arms |
| `sentences[i].delta` | Mean paired change in selection rate. A negative value means removing sentence `i` lowers selection |
| `sentences[i].ci_low`, `ci_high` | 95% Student-t interval of the per-query deltas, clipped to [-1, 1]. Without SciPy, a paired percentile bootstrap over the queries (2,000 resamples, `--seed` default 0). The result's `ci.method` names the one the run used. Both are `null` (open) when every shared query moved by the same amount, beside a `delta` of that amount; a result saved before this change holds the zero-width pair there instead |
| `sentences[i].significant` | The interval excludes 0, read before `ci_low` and `ci_high` are rounded to four places (an end saved as `0.0` can still be above 0), and the query floor below holds. With open ends, the sign test of every query moving the same way, on six or more queries |
| `queries_worse`, `queries_better` | Queries whose own hit rate fell or rose: one query moving, or many |
| `largest` | Up to three sentences with the largest non-zero `|delta|` |

Each shared query carries equal weight even when some repeats fail. The interval is taken over
those queries' deltas, each the ablated minus the baseline rate of one query, so both arms stay
paired. When every query moves by the same amount, a t interval would have zero width at that
amount, which is no 95% range of the delta: `ci_low` and `ci_high` are then `null` and the
console prints `[open]` (eight queries that all go from always to never picking the skill give
`delta` −1.0 with open ends, eight unchanged ones `delta` 0.0 with open ends). At five queries asked once,
4.3% of samples move every query alike; with their ends left open, the intervals of the
other samples hold a true delta of −0.2 in 96.1% of 2,000 simulated runs, where the zero-width pairs
held it in 92.0% (#2114). With 20 shared queries, changing one query from
always picking the skill to never picking it moves `delta` by −0.05. A `delta` on fewer than
five shared queries is never marked significant. With open ends, `significant` is the sign test of
every query moving the same way, from six queries (`MIN_QUERIES_ZERO_WIDTH` in
`dokimi/novelty/sensitivity.py`; a spread that rounding to four places hides still counts as spread; five queries that all move alike give an exact sign-test p of 2/2^5 = 0.0625). The competitors, the card order (seeded, one
permutation per query) and the queries are identical across arms, so only the gold card's text
differs.

The baseline and each completed ablation record `n_failed` and the failed repeats in `errors`.
The command prints a warning for each arm with failures, saves the result with `status: partial`, and exits 1 with
`N of M model call(s) failed` (with `--json`, a `partial` document). A run exits with `status: failed` in
the saved result when call failures leave the baseline without a reply (the run then stops
before any ablation, since none could be paired) or an ablation without a shared query. Estimates with shared queries still use the replies that arrived.

## What it is not

This is a proxy, not a measurement of a harness. The selector is a model choosing from cards;
a harness lists descriptions in its own prompt and may truncate them, so its response to a
sentence can differ in size and in sign from the proxy's. Use the proxy to choose the sentences
to test. Copy the catalog, remove the sentence from the skill's `description:`, and run
[`catalog trigger-probe`](evaluating-treatments.md#skill-selection-does-the-agent-load-the-right-skill)
on each copy, then compare the harness recall with and without the sentence. A proxy delta is
not a prediction of the harness delta until a harness run has checked it on that skill.

A one-sentence description has one ablation, whose card is the bare name: it measures the whole
description, not a sentence of it.

## Cost

One arm per sentence plus the baseline, each sending every query once per `--reps`:
`(1 + sentences) x queries x reps` calls. `--dry-run` prints the call count and the list-price estimate
without calling a model. `--max-usd` stops further calls when the cap is reached or a call
returns without a price. The result keeps finished arms and adds a `partial` block when
planned calls were left unmade, as `skill routing --model` does.
