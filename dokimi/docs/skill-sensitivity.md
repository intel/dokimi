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
  --model claude-haiku-5-5 --provider amazon-bedrock --reps 2 --out sensitivity.json
```

`queries.json` holds requests a user would write for this skill, written without looking at its
description or headings (a JSON list, or one per line). Headings are not offered as a source: they
would set the skill's own relevance.

## Reading the result

| Field | Meaning |
|---|---|
| `baseline.selection_rate` | The model picks the gold card in this share of calls, with the full description |
| `sentences[i].delta` | Ablated rate minus baseline rate: negative means removing sentence `i` lowers selection |
| `sentences[i].ci_low`, `ci_high` | 95% paired percentile bootstrap over the queries (2,000 resamples, `--seed` default 0) |
| `sentences[i].significant` | The interval excludes 0 |
| `queries_worse`, `queries_better` | Queries whose own hit rate fell or rose: one query moving, or many |
| `largest` | Up to three sentences with the largest non-zero `|delta|` |

A single call moves a query's hit rate by 1 over its attempts; a query whose three calls all flip
(with `--reps 3`) moves the pooled rate by 3 over the calls, about 0.05 with 20 queries. A `delta` on fewer than five shared queries is never marked significant,
because the interval collapses on so few pairs; a `delta` on more queries is significant only when
the interval excludes 0. The competitors, the card order
(seeded, one permutation per query, the same in every arm) and the queries are identical across arms,
so only the gold card's text differs.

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
without calling a model; `--max-usd` stops the run at a cap and saves the arms that finished, with a
`partial` block, as `skill routing --model` does.
