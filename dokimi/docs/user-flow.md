<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Benchmark user flow

Canonical flow: one benchmark set, one target, two arms.

The benchmark is not split into separate user-facing benchmark types. Static checks, LLM answer scoring, treatment arms, and executable tasks are different evidence layers over the same question/task set. Start with the unified flow below; use low-level commands only when debugging a layer.

## 1. Pick target

A target is a registered product/library key from `products.yaml`. The compatibility flag is `--library`, but `--target` is accepted for the same key.

```bash
python cli.py catalog list --kind product
python cli.py catalog show --kind product onetbb
```

## 2. Preflight

Preflight resolves config and fails before expensive API calls.

```bash
python cli.py benchmark preflight --target onetbb
```

It checks:

- answer and judge providers/models
- API key env vars
- resolved doc/context source
- writable output directory: it creates the directory when it is missing, and creates and removes a scratch file in it, so a refused preflight can still leave `results/<target>_final/` behind
- judge/answer independence warning
- optional `--questions-from` path and JSON shape
- optional `--questions-root`: the directory exists and holds a readable, non-empty `<target>_golden.json`,
  and a `questions/<target>.json` cached in the output directory is that set (preflight takes no `--force`)

It also reports the resolved fixed retrieval policy: semantic-only, `top_k=3`.

## 3. Run canonical benchmark

Question sets live in a separate evaluation-content checkout, so name its
`questions/` directory. The run reads `<target>_golden.json` from there and
answers exactly that set; no questions are generated:

```bash
python cli.py benchmark run --target onetbb \
  --questions-root "<content-checkout>/questions"
```

Quote the path when it holds a space; unquoted, the shell splits it in two.

Without `--questions-root` or `--questions-from` the run **generates**
questions instead of reading a curated set, and logs a warning saying so. That is
fine for a first look, but two runs then answer different questions and cannot be
compared. When the output directory already holds `questions/<target>.json` (and
`--force` is not given), the bare run **reuses** that file instead, and logs that
it does. See [external-content.md](external-content.md).

A `questions/<target>.json` already in the output directory is reused with
`--questions-root` only while it holds the golden set's records, every field
compared (the `source_type` and `persona_id` a run adds aside). If it differs,
for instance after a question or its reference changed in the golden file, the
run stops with exit 2 before any model call, naming both files, their
`question_set_hash` and the records that differ. Use a fresh `--out-dir`, or
`--force` (`benchmark run` and `benchmark batch`) to answer the golden set and
replace the cache. With a golden set under
`--questions-root`, or with `--questions-from`, persona discovery is skipped,
even with `--force`.

Defaults:

- output: `results/<target>_final/`
- answer model: `anthropic/claude-haiku-5-5`
- judge model: `openai/gpt-6.2-sol`
  (changed 2026-10-13: not comparable with older baselines; re-baseline, see
  [Default models](benchmarking-and-comparison.md#default-models))
- retrieval: semantic-only, `top_k=3`
- comparison: `without_docs` vs `with_docs`

Artifacts:

```text
results/<target>_final/
  personas/<target>.json   # only when questions are generated
  questions/<target>.json
  answers/<target>.json
  eval/<target>.json
  reports/<target>.md
```

## 4. Reuse same question set for fair comparison

Use the same judge in the seed and comparison runs.

```bash
python cli.py benchmark run --target onetbb --questions-root "<content-checkout>/questions" --judge anthropic/claude-sonnet-5-5 --out-dir results/onetbb_seed
python cli.py benchmark run --target onetbb --questions-from results/onetbb_seed --model openai/gpt-6-astra --judge anthropic/claude-sonnet-5-5 --out-dir results/onetbb_gpt-6-astra
python cli.py benchmark run --target onetbb --questions-from results/onetbb_seed --model anthropic/claude-opus-5-5 --judge anthropic/claude-sonnet-5-5 --out-dir results/onetbb_claude-opus-5-5
```

Each comparison run has its own `--out-dir`, so its answers, scores and report do not overwrite another model's.

Never compare models on different generated questions. `--questions-from` reuses
the set an earlier run wrote; `--questions-root` reads a curated set that lives in
the content checkout. Either one pins the questions — a bare `benchmark run` does
not.

## 5. Add more evidence layers only when needed

Use same target/question/task set, then add:

- static documentation checks for structure/readability/example gates
- treatment arms for skills/MCP/profile comparisons
- executable tasks for compile/run/performance proof
- dashboard aggregation for cross-target tracking

This keeps one benchmark set and prevents false confidence from mixing unrelated question sets.
