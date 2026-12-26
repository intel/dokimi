---
depends_on:
  - dokimi/dokimi/treatments/**
  - dokimi/dokimi/commands/arms.py
  - dokimi/dokimi/eval/arms_checkpoint.py
  - dokimi/dokimi/eval/arms_run.py
  - dokimi/dokimi/eval/plugin_delta.py
  - dokimi/dokimi/schemas/arms.v1.json
  - dokimi/dokimi/skills/loader.py
  - dokimi/dokimi/agent_profiles/loader.py
  - dokimi/dokimi/eval/agent_runner.py
  - dokimi/dokimi/mcp/factory.py
  - dokimi/scripts/sync_skilltext_profile.py
  - dokimi/dokimi/commands/skill_pilot.py
  - dokimi/dokimi/commands/skill_pilot_run.py
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Evaluating treatments (docs, MCP, skills, agent profiles)

The original LLM benchmark answers one question — *do retrieved docs improve
answers?* — by comparing two arms, `with_docs` and `without_docs`. The
**treatment-arm** framework generalizes that to an N-way comparison so you can
measure the marginal value of any context-augmentation artifact:

| Arm spec | Scenario | What it changes |
|---|---|---|
| `baseline` | control | nothing (the old `without_docs`) |
| `docs` / `docs:<doc-source>` | documentation injection | injects retrieved doc chunks (the old `with_docs`) |
| `mcp:<ref>` | MCP doc server | retrieves docs through a real MCP server |
| `profile:<path>` | agent persona prompt | swaps the answering agent's system prompt |
| `skill:<path>` | agent skill | injects a `SKILL.md` as context |
| `agent[:source]` | **agentic** doc use | gives the model a doc-search tool; it decides when to call it |
| `skill-agent:<path>` | **agentic** skill use | offers the skill via progressive disclosure |
| `skill-catalog:<dir>` | **agentic** skill selection | offers every skill under `<dir>` (a `template/` copy, a byte-identical mirror that loads under the same skill name, and anything under a vendored or VCS directory such as `.git` or `node_modules` are left out); scores the one loaded against `expected_skill` |
| `<spec1>+<spec2>[+...]` | **combined** treatment | merges multiple treatments into one arm (e.g., `docs+skill:path`) |

The last two run through a tool-calling loop
([`eval/agent_runner.py`](../dokimi/eval/agent_runner.py)): the model
*decides* whether to query docs or load a skill, and the report records how often
it actually did (the faithful test of whether a doc source or skill is *usable by
an agent*, not just whether its text is relevant). The rest are single-shot.

The `docs`, `mcp:` and `agent` arms ask the doc source for `--top-k` docs per question, before reranking.
Left out, `arms run`, `arms matrix-run` and `subjects run` use what `evaluate` and `answers generate` use:
`retrieval.top_k` of the runtime config (3, fixed there), else 3. A run that left `--top-k` out before this
default was unified asked for 5; pass `--top-k 5` to repeat it. An arms file of a run with such an arm records
the breadth as `retrieval` (`top_k`, and `rerank_threshold` for a `docs` or `mcp:` arm). `report model-compare` and
`arms plugin-delta` warn when two files name different values of a field both name, and when one names it and another
does not (a file made before it was recorded), and still compare them. The `answers` file of `answers generate` and
the `answers` and `eval` files of `evaluate` and `benchmark` carry the same object, with `retrieval_tokens`, and
`eval score pointwise` copies the object of the answers file it judges into its eval file.

Each arm is a [`Treatment`](../dokimi/treatments/base.py) that produces
an `AgentConfig` (system prompt + injected context) per question. The answers
are scored by the same LLM-as-judge used elsewhere, and the report shows each
arm's average score and its delta vs the baseline arm.

The judge scores each answer against the material its arm was given: the full
injected chunks for `docs`, the skill body plus its bundled-file list for
`skill:`, and the same body and list for `skill_agent:`, whose agent reads them
only through a tool. A `skill-catalog:` arm gives the bodies of the skills its agent
loaded plus every catalog file list (see [Skill selection](#skill-selection-does-the-agent-load-the-right-skill)).
`baseline`, `mcp_agent:` and `profile:` arms give it none.
The output records this as `judge_context: treatment_material.v1` when every
score saw the stored material, and `judge_context_sources` counts the scores by
source. The artifact keeps the material: each arm record names its text by digest
(`judge_context_sha256`) and `judge_materials` holds one copy of each distinct
text — a skill arm's, identical for every question, is stored once (about 4,500
characters for the perf skill, +0.3% for the text itself on an 81-question run;
each arm record and stored score also carries a 108-byte digest line, about 2% more
for a baseline plus skill run). The material is kept whether or not `arms run` was
given `--judge`. For docs arms, the material is the retrieved chunks, rarely
identical across questions, so each question adds its own copy (up to the
15,000-char cut); on a synthetic 20-question docs run the artifact grew from
93,209 to 392,852 bytes (4.2x). Sharing an arms artifact shares the skill or doc
text it contains. With `eval judge agreement` and a repeated `--judge`, the judge is given the same text
through `JudgeContextStore.from_artifact`, which skips any text that does not
match its digest. Question ids must be unique for this (a question with no id is
given a positional one; duplicated ids are refused).
Scores that fell back to the 200-character report snippets leave the run unstamped
if all of them did — the protocol runs used before the stamp existed — and stamp it
`treatment_material.v1+snippet_fallback` if only some did, which pools with nothing.
A `baseline` arm's empty material always counts as stored, so with a baseline arm a
fallback gives the mixed stamp. To compare with an older run, written before
`judge_materials`, run answering and judging again: re-judging that file sees only
the snippets.

To measure how much the material itself moves the judge, run with `--judge`
and `--judge-context baseline` (on `arms run` or `arms matrix-run`). The flag is refused
without `--judge`, since an answers-only run would keep the withheld text in place of the
material. The judge is then
shown no material on any arm, the context a baseline arm's judge sees, so every
arm is judged on one context. The answering path is unchanged. The output is
stamped `treatment_material.withheld.v1`, which pools only with other withheld
runs. Partial artifacts saved before judging also keep this stamp. Rejudging a
withheld artifact still supplies no treatment material when a stored context
is missing. Its stored scores can be included in `eval judge agreement` with
pairwise or checklist results, whose judges see the answers alone. The default,
`--judge-context arm`, is the material protocol above.

What this changes is the evidence the judge has, not how well it separates good
answers from bad ones. On 81 skill-arm answers to the perf golden set (Haiku 4.5
judge, 24 bases, one run), the full material raised the mean intact score from
85.9 to 89.9, while pairwise accuracy on deterministic degradations went from
0.869 to 0.808: better on an appended contradiction of the skill (score drop
+11.5, 20/24 pairs, sign test p = 0.002), worse on wrong tool names (0.891 →
0.674, not significant at this size), unchanged on wrong numbers. A skill arm's
delta measured with the material is therefore on a higher level than one
measured without it, and the difference between the two is not evidence that
the skill helps. `eval judge validate` passes no context by default; run it on an
arms artifact with `--context stored` to gate the judge the way it scored the
arms — each answer with its arm's stored material (bases with no stored entry are
dropped and counted, except baseline with the no-context marker). It exits 2
with a typed scorer or `--mode pairwise`, on a file with no non-empty verified
material, when an arm loses all its bases, has only `padding` pairs or gets none sampled by `--bases`,
when a `--sequential` run would pass with none of an arm's bases scored, or
when no pair is usable.

Runtime plugins are a separate run dimension, not arms. They modify every arm
inside the same `(model, harness, plugin_set)` cell, and the JSON/Markdown
outputs stamp `harness`, `plugin_set`, `plugin_set_id`, and concrete plugin
metadata. The initial supported plugin is `plugin:caveman[:lite|full|ultra]`,
which adds a brevity system instruction before answer generation. Enable a
plugin for every arm of a run with `arms run --plugins plugin:<name>`
(comma-separated for several).

Plugin effects are computed from paired runs, not from one artifact in
isolation. Run the same product, questions, arms, model, provider, and harness
once with no plugin and once with the plugin enabled, then compare the two
`arms.v1` artifacts:

```bash
python cli.py arms plugin-delta \
  --baseline results/arms/oneTBB-none.json \
  --plugin-json results/arms/oneTBB-caveman.json \
  --out results/arms/oneTBB-caveman-delta.json
```

`--baseline baseline:NAME` reads the `arms.v1` artifact of the run a
[runs baseline](runs.md#reading-a-baseline-baselinename) points to.

The command writes a `plugin_delta.v1` artifact plus a Markdown report with
judge-score deltas, token/cost deltas, and answer-length deltas. It refuses
confounded comparisons where model, provider, harness, arms, baseline arm, or
question IDs, order, text, or expected outcomes differ. A question with no
recorded expected outcome uses `answer`. If only one run records question text,
the comparison is refused. The command also refuses runs whose `run_config`
budgets or sampling settings differ, or where only one run pinned a seed; seed
values may differ. A pair
where only one run records `run_config` gets a warning instead.
For each arm, the sets of recorded profile prompt digests must match if
both runs record any. Digests must also match within each paired answer that
has a digest in both runs. A check with digests on just one side is skipped
without a warning. Judged artifacts
must carry the same judge model, provider, context protocol, reference answers,
and any recorded judge prompt digest, temperature and resolved model snapshots.
Pairs are refused when only one run records a non-null judge setting. An
omitted setting and an explicit null compare as equal. The plugin-delta and
matrix rollup reports warn about omitted setting fields and null judge prompt
digests. Missing question text in both runs for a pair also gives a warning.

> **Naming:** an *agent profile* (`profile:`) is the answering agent's system
> prompt. It is **not** a `persona` — in this repo a persona is a synthetic
> *user* who asks questions (`dokimi/personas`).

> **One arm, no docs:** `--arm baseline` alone is a knowledge run, the reference for a comparison;
> see [knowledge-runs.md](knowledge-runs.md).
>
> **Which commands run treatments:** `arms run`, `arms matrix-run`, and the
> `subjects` commands — they are the only callers of `create_treatments`.
> `evaluate`, `benchmark run` and `answers generate` answer through the same arms
> runner, but with two fixed arms, a baseline and a docs arm (`with_docs`/`without_docs`
> in their files): no `--arm` flag and no system prompt, so a `profile:` arm cannot
> be expressed there. `explore run --arm` is an unrelated flag (`oracle`/`empty`/`command:`), not
> a treatment list.

## Quick start

For a candidate skill and imported expectations, [run the paired skill pilot](#run-a-paired-skill-pilot).

To decide whether to ship a documentation change, start with two conditions. Choose a registered product, configure its [documentation source](adding-doc-source.md) and model access, and bring a fixed question set from your content checkout. From the project directory, this example runs oneTBB questions with and without the configured docs. Answering and judging both make model calls.

Set `content_checkout` to the path of your content repository.

```bash
content_checkout=/path/to/your/content-repository
python cli.py arms run --product oneTBB \
  --questions "$content_checkout/questions/onetbb_golden.json" \
  --arm baseline,docs --judge \
  --out results/arms/docs-pair.json --out-md results/arms/docs-pair.md
```

1. Open the Markdown report and read the docs-versus-baseline difference and its uncertainty. Check the number of questions behind it.
2. Open the JSON and follow one question through both conditions. For example, if the docs arm earned a higher score on a build question, read both answers. Did the docs supply a missing build flag? Also inspect a question where the score fell.
3. Check recorded usage and cost where available. Keep the tested question set, model and source revision with the decision so you can [repeat the comparison after the next edit](benchmarking-and-comparison.md#reading-the-significance-tables).

To compare additional sources of context in the same run, add a profile and a skill:

```bash
python cli.py arms run \
  --product oneTBB \
  --questions "$content_checkout/questions/onetbb_golden.json" \
  --arm "baseline,docs,profile:data/agent_profiles/concise_expert.md,skill:$content_checkout/skills/onetbb-quickstart" \
  --judge \
  --out results/arms/oneTBB.json \
  --out-md results/arms/oneTBB.md
```

Question sets and product skills are evaluation content: they are not committed
here, so every example below names them as `<content-checkout>/…` — a checkout of
your own content repository. Agent profiles under `data/agent_profiles/` and
`data/skills/fastcontext/` are the fixtures this repo does commit.
[external-content.md](external-content.md) shows how to lay such a checkout out
and how to check it loads before spending money on a run.

Without `--judge` the command only generates answers (cheap, no judge calls).
Each run writes its own [run directory](run-directories.md#arms-run-and-arms-matrix-run),
`results/<run_id>/` (ignored by git), `results/NAME/` with `--name NAME`, or `--out-dir DIR`:
the comparison is `arms.v1.json` there, its report `arms.v1.md`, beside the run's `run.json`,
plan and result. `--out FILE` and `--out-md FILE` also get copies, written once the run has ended.

While it answers, the run keeps the questions done so far in `arms.v1.partial.json` in its run
directory, rewritten after each question and removed once the whole run is saved. A run
that a provider stop (a usage limit or sign-in) ends keeps it next to its `terminated` artifact. A run
killed or crashed before that save leaves it behind: an `arms.v1` file with a `partial` block
(`questions_requested`, `questions_recorded`) and the answers paid for, none judged,
and reports require a finished artifact. `arms matrix-run` keeps one checkpoint
per cell, `cells/<cell>.partial.json`.

To resume an interrupted single-turn or local-tool `arms run`, rerun the command with
`--resume-from <run directory>/arms.v1.partial.json`; the rerun writes a run directory of its own.
The first attempt must have written a
checkpoint with a resume fingerprint. Keep the ordered question set, arm inputs,
answer model, answer settings, judge context mode, and Dokimi revision identical.
You can change `--concurrency`, the output paths, the judge, and the statistical correction.
Supported arms include `skill-agent:`, `skill-catalog:`, `skill:`, `profile:` and
`baseline`, including combinations and runtime plugins. For a single run, keep the run
directory, `--out` and `--out-md` outside all skill directories so saved outputs do not
change treatment contents. The run checks bundled skill files, ignoring the skill's root
`.git` metadata, and the effective model route. Pin the model to a
provider snapshot when you need protection against a provider changing an alias.

The resumed run restores completed questions and their judge material, and answers
the remaining questions. If a saved question contains an errored, missing, or empty answer,
the resumed run answers that question again. With `--judge`, it scores all answers
after generation. The original checkpoint stays available. Resume requires a single
run (`--reps 1`). A first attempt with `--session-turns`, documentation or MCP arms
saves a checkpoint without a resume fingerprint and gives no warning about it.
Rerun the original command for those runs and for checkpoints without a fingerprint.

For single-turn model calls without tools, set `DOKIMI_RESPONSE_CACHE` before
the first attempt and keep that directory for the rerun. The rerun can reuse
cached answers for identical requests and marks them as replays.

### Repetitions: `--reps N`

One run cannot tell an arm's effect from run-to-run noise. On one 10-question set a
docs arm came out 5.6 points down at p 0.025 in one run, and 0.5 and 2.0 down in the
next two. So the report of a single run never says `yes` or `no` under **Sig.**: it says
`1 run` instead. To get a verdict, repeat the run:

```bash
python cli.py arms run --product oneTBB --questions "$QUESTIONS" \
  --arm baseline,docs --judge --reps 3 --out results/arms/oneTBB.json
```

`--reps N` answers and judges the question set N times (N times the calls). Each
repetition is a whole `arms.v1` run saved in the run directory as `arms.v1.rep<k>.json` (with its
`arms.v1.rep<k>.md` report): the per-repetition files `eval headroom` reads. `arms_reps.v1.json`
there pools them, and `arms_reps.v1.md` is its report; `--out` and `--out-md` get copies of those. For each treatment arm
against `--baseline-arm` it gives:

- the mean delta of every repetition, and the **noise floor**: their spread (max - min);
- whether every repetition moved the same way, and the share of questions whose deltas all
  have one sign;
- the paired sign-flip test over the **per-question means** (each question's score is
  averaged over the repetitions first; the question is the unit, never question x rep),
  corrected across the treatment arms with `--correction`. Beside its p, `test.ci_lo` and `ci_hi` hold
  a 95% interval of the mean delta: the test's own inversion, or, when every repetition scored every
  question 0 or 1, Tango's score interval on the pass rates with each question one pair (`ci_method`
  `tango_score_clustered` or `tango_score`;
  [which rows take which](benchmarking-and-comparison.md)). It does not decide the verdict;
- a verdict: `differs` (significant, the same sign in every repetition and in the pooled
  delta, and larger than the noise floor), `within_noise` (a repetition disagrees in sign
  with the others or with the pooled delta, or the delta is no larger than the floor),
  `not_significant`, or `inconclusive` (fewer than two repetitions measured the comparison).

Questions with `expected_outcome: ask` are graded on their own rubric and are not pooled;
their results stay in the per-repetition files. Each repetition file's `judge_metrics` holds
that repetition's own judge calls, tokens and cost.

A pinned `--seed` is advanced by one per repetition (recorded in each run's `run_config`),
so the repetitions are not the same sample. `--reps` above 1 is refused without `--judge`
(nothing would be scored), while `DOKIMI_RESPONSE_CACHE` is set (every repetition would
replay the first). A repetition that
stops is saved and the command exits 1 without pooling.

Example Caveman plugin cell:

```bash
mkdir -p results/arms
cat > results/arms/matrix.json <<'JSON'
{
  "matrix": {
    "cells": [
      {
        "id": "openclaw-no-plugin",
        "model": "gpt-6.1-sol",
        "provider": "openai",
        "harness": "arms-runner",
        "plugins": []
      },
      {
        "id": "openclaw-caveman",
        "model": "gpt-6.1-sol",
        "provider": "openai",
        "harness": "arms-runner",
        "plugins": ["plugin:caveman"]
      }
    ]
  }
}
JSON

python cli.py arms matrix-run \
  --product oneTBB \
  --questions <content-checkout>/questions/onetbb_golden.json \
  --arm "baseline,docs,skill:<content-checkout>/skills/onetbb-quickstart" \
  --matrix-cells results/arms/matrix.json \
  --judge \
  --name oneTBB-matrix
```

`--matrix-cells` accepts JSON shaped as `{"matrix": {"cells": [...]}}`,
`{"cells": [...]}`, or a top-level list. Each cell can use `id` or
`name` as its identifier. A selected cell controls `model`, `provider`,
`harness`, and `plugins`, and the run refuses unsupported plugin/harness
combinations before calling the model. `arms matrix-run` writes, in its
[run directory](run-directories.md#arms-run-and-arms-matrix-run) (`results/oneTBB-matrix/`
here), one `arms.v1` artifact per cell under `cells/`, a `matrix_rollup.v1` JSON/Markdown
report (`matrix-rollup.json`, `--out` and `--out-md` get copies), and paired
`plugin_delta.v1` artifacts for no-plugin/plugin cells that only differ by
`plugin_set`.

## Run a paired skill pilot

Use a small set of real requests and write an observable expectation for each
point a good answer should cover. Include cases the skill should help and a few
ordinary requests whose answers it should leave intact. Reserve separate cases
before editing the skill. The pilot sends the same requests to the same model
with and without the candidate's skill text. It checks both answers against
the imported expectations.

From the `dokimi/` project directory of a source checkout set up with
`make dev`, point to your content checkout. The examples use a skill directory
at `skills/NAME/` and a development set at `evals.json`.

```bash
content_checkout=/path/to/your/content-repository
skill="$content_checkout/skills/NAME"
questions="$content_checkout/questions.json"

../.venv/bin/python cli.py eval import "$content_checkout/evals.json" --out "$questions"
../.venv/bin/python cli.py eval leak "$skill" "$questions"

../.venv/bin/python cli.py skill pilot \
  --skill "$skill" --questions "$questions" \
  --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 \
  --out-dir results/skill-pilot-v1
```

Read the import report for skipped cases and fixtures the answer-only import
left out. In the leak report, inspect matches and checks too short to assess.
Then review the candidate for paraphrased expectations and near-duplicate
cases. [Leak and split-lock details](#leak-gate-and-split-lock-is-the-candidate-skill-carrying-the-answers)

If you installed the package, use the `dokimi skill pilot` console command.

By default the command plans offline using the locally installed list-price
map. It makes no provider requests and writes no files. For each case the
plan counts two answer requests and four reference judge requests per judged
expectation. Each arm's expectation is asked in two polarities. Deterministic
checks make no judge calls. The estimate prices answers at the configured
`--max-output-tokens` limit and assumes 256 tokens per judge reply. Tokenization
is approximate, and formatting redraws and transport retries can add requests.
Add `--json` to read the plan and estimate as a `cli_output.v1` document.
On execution the document also gives the paths to the saved evidence.
If a write fails or you interrupt scoring with Ctrl+C, check `cost` and
`artifacts` before retrying. When `cost.priced` is false, the subtotal
excludes requests without a known price. Check your provider’s records.
When the final answers could not be saved, `artifacts.partial_answers` can
point to a checkpoint. Review it for completed work. Scoring requires the
finished answers file.

Review the data sent, model routes and estimate before paying. Use a different
model as your judge. Add `--execute --max-usd 1.00` to the same pilot command to
run it, choosing an amount appropriate for your budget. The command refuses a
run whose estimate is unknown or over that amount, before any provider call.
The flag gates the estimate before the run and provider billing can exceed it.
With `--execute`, the pilot copies `SKILL.md` to a temporary directory. The
preflight and candidate requests use that copy even if you edit the original
skill during execution. The plan identifies the source directory and the digest
of the injected context. The native arms artifact records the temporary path
used for the candidate. The pilot removes the copy when it exits.
Bundled files stay in the original skill directory. The candidate's saved
judge context omits their inventory. The pilot's imported checks grade the
answers against the questions and expectations. If you rescore these answers
with a judge that verifies file citations, supply the original bundled-file
inventory as reference material.
The output directory must be new and outside the skill directory. Missing or
invalid skill and question inputs, and questions without answer grading
checks, are refused before requests are made. If a check specifies
`negate`, its value must be the JSON Boolean `true` or `false`.

Open `pilot.md` in the output directory. It lists the plan and each case's
baseline and candidate result. **Gained** means a failed expectation passed
with the skill, **Lost** means a passed expectation failed with it, and
**Still missing** means both answers failed that expectation. **Kept** means
both passed. The Expectation column identifies negated conditions and
describes the match location and mode. A completed zero-weight check shows
its individual verdicts and weight even when both aggregate scores are
**Unscored**. The pilot marks checks on a missing, errored or truncated answer,
or an errored grade, as **Unmeasured**. Pairs with an unmeasured check or a
disputed judge verdict are **Unresolved**. The paired answer text and original
scorer details, including any scores on partial text, are in
`reference-scored.arms.v1.json`. The original
`arms/arms.v1.json` and `arms/arms.v1.md` are kept alongside the question
snapshot. The original arms report contains the recorded answer usage and
available answer cost. For execution with `--json`, the cost block counts
answer and judge provider attempts, including retries and failed attempts.
Response cache hits are excluded. It reports the known cost subtotal and marks
pricing incomplete if any attempt returned no price. The preflight budget is
shown separately in the plan data. Reconcile the subtotal against provider usage. If answer generation stops after writing an arms artifact, the pilot
report shows the saved answers and unresolved checks without starting
reference scoring.

Follow **Recommended next steps** in `pilot.md` to find the cases for manual
review, retry or a focused revision. The report points to gains to preserve
and passing controls to retain. If the plan flags truncated skill context,
shorten the skill to fit the injection limit before rerunning.

Rerun after fixes or edits with the same development cases, model routes and
a fresh `--out-dir`, such as `results/skill-pilot-v2`. Keep the same output
limit unless addressing an incomplete answer. For independent repetitions,
unset `DOKIMI_RESPONSE_CACHE` before running. Once the development results
support the decision, freeze the candidate and settings, import the reserved
cases separately, run the leak check and repeat the pilot in a fresh
directory. If you use those results to edit the skill, reserve new cases for
the next holdout. Share the candidate revision, model routes, paired
artifacts, observed costs and gaps with the owner.

This pilot measures text supplied to the answer model. For evidence about
skill discovery, file access or executed code, use the
[skill-selection comparison](#skill-selection-does-the-agent-load-the-right-skill)
or a [coding task with a verifier](coding-harnesses.md).

## Arm specs in detail

- **`docs:<doc-source>`** — `<doc-source>` is anything
  [`create_doc_source_client`](../dokimi/mcp/factory.py) accepts:
  `context7` (default), `local:<path>`, `url:<url>`, or `mcp:<ref>`. Bare
  `docs` uses Context7.
- **`mcp:<ref>`** — retrieve through a real MCP server. `<ref>` is
  `<transport>=<target>[;opt=val...]`:
    - `mcp:cmd=npx -y @upstash/context7-mcp` (stdio)
    - `mcp:http=https://mcp.context7.com/mcp;tool=get-library-docs` (streamable HTTP)
    - `mcp:sse=https://example.com/sse;id=uxlfoundation/oneTBB` (SSE)

    Options: `tool=` (docs tool name), `resolve=` (resolve tool), `id=` (fixed
    library id). Requires the optional `mcp` SDK: `pip install mcp`.

- **`profile:<path>`** — a Markdown file; the body (frontmatter stripped) is the
  system prompt. See [`data/agent_profiles/concise_expert.md`](../data/agent_profiles/concise_expert.md).
  The arm is **named after the frontmatter `id`, not the path**: an arm passed as
  `profile:data/agent_profiles/concise_expert.md` appears in reports and in `--baseline-arm`
  as `profile:concise_expert`, and a file renamed without touching its `id` keeps the old arm
  name. With no
  frontmatter — or with malformed YAML, which is ignored silently — the id falls back to
  the filename stem, so name profile files after their id.

    Because the arm name comes from the id, **editing a profile in place does not change the
    arm name**: old and new cells look identical in a report. Each answer therefore records
    `profile_path`, `profile_prompt_chars`, and `profile_prompt_sha256` (a digest of the
    prompt text, not the file, since the text is what reaches the model). Compare that digest
    across a batch before pooling cells — differing digests mean two different prompts were
    measured under one arm name. On a **combined** arm the same three fields live one level
    down, under the matching entry of `metadata["treatments"]` rather than at the top of the
    metadata — so anything reading them has to look in both places, `prompt_digests()`
    included.

    The prompt is capped at **12,000 characters**, the same cap `skill:` applies to a skill
    body. The parity is the point: comparing the system-prompt channel against the context
    channel only means something if one side cannot carry a payload the other would have had
    truncated. A capped arm records `profile_prompt_truncated: true` alongside
    `profile_prompt_chars` (sent) and `profile_prompt_chars_source` (on disk), logs a warning,
    and digests the *rendered* text — so a truncated cell is visibly a different treatment
    rather than a quietly shorter one. `skill:` arms record `skill_truncated` on the same
    terms, with three sizes rather than two: `skill_chars` (body after the cap) pairs with
    `skill_chars_source` (body on disk) the way the profile fields do, while
    `skill_chars_injected` is the whole rendered block — header and description included,
    which is why it exceeds the source for a skill that was never truncated and is not the
    number to compare against the cap. `ViewSkillTool` records `skill_file_truncated` /
    `skill_file_chars_source` when an agent views a bundled file that exceeds the cap.
    `skill_context_sha256` identifies the rendered skill context. The arm's answer also
    records `truncated` if the provider reports hitting its answer token ceiling.
    [Skill proposal generation](features/skills.md#propose-edits-from-failed-training-answers)
    uses these fields to validate the seed and training answers.

    `profile_prompt_sha256` is the profile's *contribution*, not always the whole prompt sent:
    a `prompt_middleware` plugin appends to the system prompt after the arm has already
    digested it. `PluginWrappedTreatment` therefore also records `system_prompt_sha256` (the
    prompt as it leaves the wrapper) and `system_prompt_extended_by_plugins`, so a caveman
    cell and a bare profile cell are distinguishable in the artifact instead of sharing one
    profile digest.

    Where 12,000 comes from: it is the default the skill loader has always carried
    (≈3k tokens), an inherited convention rather than a tuned figure — no design note or commit
    justifies the number, and profiles adopted it for parity, not because it is optimal.
    Read it as a guardrail against a fixture that would dominate the prompt. If you change
    it, change it in **all** channels at once (`skills/loader.py`,
    `agent_profiles/loader.py`, `treatments/arms.py`, `treatments/tools.py`,
    `scripts/sync_skilltext_profile.py`): an unequal cap turns the channel comparison into a
    payload comparison. Raising it also re-truncates nothing retroactively — already-scored
    cells keep their old digests.

    Two tests guard the cap, and it is worth knowing exactly what each covers:

    - `test_no_injected_fixture_is_within_5_percent_of_the_cap` scans the **injected**
      payloads — every profile body and every `SKILL.md` body under `data/` — and fails at
      95%, so a fixture is caught while it is still growing rather than after it truncates.
      Its message prints the current largest fixture, so no percentage is hardcoded anywhere.
      It also fails when either channel has no fixture at all: a scan over an empty directory
      would otherwise report success while measuring nothing.
    - `test_over_cap_bundled_resources_are_known` covers the third channel, the bundled
      files `ViewSkillTool` serves. These are **not** in the injected scan. Its
      `OVER_CAP_RESOURCES` allowlist is currently empty — no committed resource exceeds the
      cap — and anything new going over fails the test until it is split or listed there with
      a reason, which keeps a truncation visible in code instead of silent.
    - Neither test sees a skill in an external content checkout. A skill you pass as
      `skill:<path>` is capped the same way at run time and records
      `skill_truncated` / `skill_chars_source`, so check those fields in the artifact.

- **`skill:<path>`** — a `SKILL.md` file or its directory, following the Agent
  Skills convention (frontmatter `name`/`description` + Markdown body). See
  [`data/skills/fastcontext/SKILL.md`](../data/skills/fastcontext/SKILL.md) for the shape;
  product skills come from a content checkout.
- **`agent[:<doc-source>]`** — agentic doc use. The model is given a
  `search_documentation` tool over `<doc-source>` (default `context7`) and
  chooses when and what to query. Tune the loop with `--max-iterations`.
- **`skill-agent:<path>`** — agentic skill use. The model sees only the skill's
  name + one-line description and calls a `view_skill_*` tool to load the full
  instructions on demand (progressive disclosure).
- **`skill-catalog:<dir>`** — skill selection. Every skill under `<dir>` is offered
  the same way, so the question is answered among its rivals. A `SKILL.md` under a
  `template/` or `templates/` directory, at any depth below `<dir>`, is not a skill and is
  skipped (a real skill kept under such a directory is skipped too). Vendored and VCS
  directories (`.git`, `.hg`, `.svn`, `node_modules`, `site-packages`, `.venv`, `venv`,
  `.tox`, `.nox`, `__pycache__`) below `<dir>` are not walked, and no note says so. A `SKILL.md`
  byte-identical to another under `<dir>` that loads under the same skill name (a plugin's
  copy of `skills/`) is offered once. Questions that carry `expected_skill` are scored
  on the skill loaded first; see
  [Skill selection](#skill-selection-does-the-agent-load-the-right-skill).
- **`code-mode:<spec>`** — the inner arm's tools, offered through one `run_code`
  tool instead of directly. The model writes Python; inside it each tool is a function
  (`echo(x=...)`, or `call_tool(name, ...)`), and only what the code prints goes back to
  the model. The inner `<spec>` must offer tools (`agent`, `skill-agent`, `skill-catalog`,
  or a `+` combination that includes one); any other spec is refused. Budgets are fixed in
  `CodeLimits`: 20 s per snippet, 50 inner calls, 4000 characters of output, 30 s CPU,
  1 GiB memory. The snippet runs in a fresh `python -I` child with an empty environment
  and a temporary working directory. Inner calls are recorded with `via: "code"`, and
  `reached_model` says whether the result text was in what the model saw. Counts are over
  the inner calls: `run_code` itself is not a tool call, and a skill read in code counts as
  loaded only when its text appears in the snippet's retained output (its first 60
  characters are matched). A timed-out snippet returns the output captured before
  it was stopped. An inner call already running at the time limit finishes before the
  run returns, so a snippet can run past 20 s. The local tool bridge
  admits eight simultaneous requests with a 1 MiB body limit per request. Linux Landlock
  restricts ordinary filesystem writes and entry changes to the temporary directory.
  Code Mode requires Linux x86-64 or ARM64 with Landlock ABI 3 or later. The arm
  probes this requirement and its process limits before asking any questions. The child
  retains host filesystem read and network access, so run Code Mode in an externally
  isolated environment and use read-only tools.
  `code-mode:` must lead the spec and wraps the whole rest of it, so it cannot be
  combined with `+`.
- **`<spec1>+<spec2>`** — combined treatment. Merges multiple treatments into a
  single arm by concatenating their contexts. Example:
  `docs+skill:<content-checkout>/skills/onetbb-quickstart`
  retrieves docs AND injects the skill, allowing measurement of synergistic effects.
  The `+` operator works between any treatment types except `baseline`.
  A `+` only starts a new part when the text after it starts a known kind, so a
  path may contain `+` (`skill:/skills/c++-guide`); a spec that *starts* with
  `mcp:` is never split, because an MCP URL may carry `+` in its query.

**Specs are not names.** `--arm` takes specs; the artifact's `arms` list, the
report and `--baseline-arm` use arm *names*: `docs:<source>` is named `docs`,
`mcp:<ref>` is `mcp_doc`, `agent[:<source>]` is `agent`, and `profile:`,
`skill:` and `skill-agent:` arms are named after the content they load —
`profile:<frontmatter id>`, `skill:<skill name>`, `skill_agent:<skill name>` (note
the underscore); a `skill-catalog:<dir>` arm is named `skill_catalog:<dir>`, after
its argument, so two catalogs of one size can run side by side. A combined arm is named by joining its parts' names with `+`. A `code-mode:<spec>` arm is named `code_mode:<inner arm name>`.
The grammar lives in
[`treatments/specs.py`](../dokimi/treatments/specs.py).

Example comparing injection vs agentic use of the same MCP server:

```bash
python cli.py arms run --product oneTBB --questions <content-checkout>/questions/onetbb_golden.json \
  --arm "baseline,mcp:http=https://mcp.context7.com/mcp,agent:mcp:http=https://mcp.context7.com/mcp" \
  --judge --max-iterations 6
```

Example testing combined treatments (docs + skill together):

```bash
QUESTIONS=<content-checkout>/questions/onetbb_golden.json
SKILL=<content-checkout>/skills/onetbb-quickstart

# 4-way comparison: baseline, docs-only, skill-only, and docs+skill combined
python cli.py arms run --product oneTBB --questions "$QUESTIONS" \
  --arm "baseline,docs,skill:$SKILL,docs+skill:$SKILL" \
  --context7-id "uxlfoundation/onetbb" \
  --judge

# Or just baseline vs combined (to test synergy hypothesis)
python cli.py arms run --product oneTBB --questions "$QUESTIONS" \
  --arm "baseline,docs+skill:$SKILL" \
  --context7-id "uxlfoundation/onetbb" \
  --judge
```

The combined treatment concatenates contexts from all sub-treatments. Use this to
test whether treatments provide synergistic benefit (positive interaction effect)
or interfere with each other (negative interaction effect). Calculate interaction
as: `(docs+skill)_delta - docs_delta - skill_delta`. Positive = synergy, negative
= interference, zero = independent effects.

**More combined treatment examples:**

```bash
# Docs + profile (expert persona with comprehensive reference)
python cli.py arms run --product oneTBB --questions "$QUESTIONS" \
  --arm "baseline,docs+profile:data/agent_profiles/concise_expert.md" \
  --context7-id "uxlfoundation/onetbb" \
  --judge

# Triple combination (docs + profile + skill)
python cli.py arms run --product oneTBB --questions "$QUESTIONS" \
  --arm "baseline,docs+profile:data/agent_profiles/concise_expert.md+skill:$SKILL" \
  --context7-id "uxlfoundation/onetbb" \
  --judge

# Test if multiple skills complement each other
OTHER_SKILL=<content-checkout>/skills/onetbb-flow-graph
python cli.py arms run --product oneTBB --questions "$QUESTIONS" \
  --arm "baseline,skill:$SKILL,skill:$OTHER_SKILL,skill:$SKILL+skill:$OTHER_SKILL" \
  --judge
```

## Authoring fixtures

**Agent profile** (`agent_profiles/<id>.md`):

```markdown
---
id: concise_expert
name: Concise Expert
description: Terse, code-first senior engineer.
---
You are a senior systems engineer. Lead with code, be terse, …
```

A persona states *how to approach a problem*; a skill states *what is true about a
library*. Keeping them separate is what makes a comparison between them mean anything —
a persona that lists APIs is documentation delivered through the system-prompt channel,
and it is measuring the skill, not the persona. A persona measurement is therefore a ladder
of profiles that holds the channel fixed and varies only what each one carries:

| Rung | Carries | Role |
|------|---------|------|
| product persona | identity, convictions, reasoning order — no API names | the treatment under test |
| style-only variant | voice and stance, no product content | style floor: how much is tone alone |
| channel control | the skill's own text, verbatim | isolates the channel from the content |
| briefing | a product fact sheet | facts without a skill's structure |
| generic expert | expert framing with no product in it | negative control |

Only the two rungs that carry no product content are committed here —
`concise_expert.md` (style floor) and `generic-expert.md` (negative control). The product
persona, its style-only variant, the channel control and the briefing name a product, so
they are evaluation content: write them in your content repository and pass them as
`profile:<path>`.

`tests/test_agent_profiles.py` pins those roles for whatever profiles are committed. It
fails if a profile grows an API name — dotted names, keyword arguments, or a bare call — or
reuses five consecutive words of a committed skill, and if the negative control starts
naming a registered product. The denylist is `API_SHAPES` in that file, and companion tests
assert neither check is vacuous; it is a denylist, so it catches the shapes we have thought
of, not every possible leak. The same file also demonstrates paraphrase detection on
synthetic fixtures, so an external ladder can be checked the same way.

A channel control must stay byte-identical to the skill it mirrors — otherwise it varies
content *and* channel and isolates nothing — so generate it rather than hand-editing it.
Both paths are required, since skill and profile alike live wherever you keep them:

```bash
python scripts/sync_skilltext_profile.py \
  --skill <content-checkout>/skills/onetbb-quickstart \
  --profile <content-checkout>/agent_profiles/onetbb-skilltext.md \
  --check          # exit 1 if drifted, no write

python scripts/sync_skilltext_profile.py \
  --skill <content-checkout>/skills/onetbb-quickstart \
  --profile <content-checkout>/agent_profiles/onetbb-skilltext.md
                   # rewrite the body, keep the frontmatter
```

Re-syncing changes the prompt text and therefore `profile_prompt_sha256`, so cells already
scored on that arm measured the old text: re-run them rather than pooling.

**Skill** (`skills/<name>/SKILL.md`):

```markdown
---
name: my-skill
description: One line that tells the agent when to use this skill.
---
# Instructions
…
```

**Multi-file skills** (progressive disclosure):

Skills can contain multiple `.md` files alongside `SKILL.md`, or nested in
subdirectories (`references/`, `patterns/`). When used with
`skill-agent:<path>`, the tool offers a `file` parameter listing all available
files by path relative to the skill root. The model can load `SKILL.md` first
(typically a navigation table) and then load specific topic files as needed.

Example structure, flat or nested:
```
skills/my-skill/
  SKILL.md              # Navigation/overview with topic-to-file mapping
  getting-started.md    # Topic-specific guidance
  advanced.md           # Deep-dive content
  references/deep.md    # Nested files work too, offered as references/deep.md
```

When the `ViewSkillTool` detects bundled `.md` files, it automatically offers
them by path relative to the skill root, so a file nested under `references/`
is offered as `references/<name>.md`:
```json
{
  "file": {
    "type": "string",
    "enum": ["SKILL.md", "advanced.md", "getting-started.md", "references/deep.md"],
    "description": "Which file to load. Start with 'SKILL.md' to see the navigation..."
  }
}
```

The `SKILL.md` should contain a navigation table mapping user contexts to files:

```markdown
| Your context | Read this file |
|--------------|----------------|
| Installing and basic setup | `getting-started.md` |
| Advanced configuration | `advanced.md` |
| Deep dive on one topic | `references/deep.md` |
```

**Note:** When used with injected mode (`skill:<path>`), only `SKILL.md` is
loaded. Multi-file structure only activates in agentic mode (`skill-agent:<path>`).
For best results with injected mode, consolidate content into a single `SKILL.md`
file rather than relying on multi-file progressive disclosure.

## Skill selection: does the agent load the right skill?

Answer-quality arms ask whether a skill *helps once loaded*. Selection is a separate
question — whether the agent loads it at all, and loads it rather than a rival — and
it needs its own query set: the questions a skill helps with are usually not the
messages that make an agent reach for it.

**Relation to `skill routing`.** [`skill routing`](skill-novelty.md#can-the-artifact-be-selected-at-all)
asks the same question for one artifact: can its card win against named competitors?
The two differ in unit and in what the model sees:

| | `skill routing` | `skill-catalog:` arm |
|---|---|---|
| Unit | one artifact vs `--competitors` | a whole catalog; every skill is a target |
| Model sees | cards (name + description) in one pick prompt, order permuted per query | one `view_skill_*` tool per skill in the agent loop; it may load none |
| Negatives | none; an abstention is a miss | `expected_skill: null`, scored as false triggers |
| Reports | BM25 floor; model `selection_rate`, recall@1/@3, MRR | accuracy, recall, misroute, false-trigger rate, confusion |
| Use it | while writing one skill's description, before content work | to compare models and find rival skills across a catalog |

Both are upper bounds on harness behaviour (see *Real harness* below). The positives of
a trigger set are routing queries for their skill:

```bash
jq '[.questions[] | select(.expected_skill == "linux-perf") | .question]' trigger_questions.json > linux-perf.queries.json
```

*Trigger set* here means a selection query set: messages labelled with the skill that
should load. It is unrelated to the `trigger` axis of the
[difficulty rubric](difficulty-rubric.md#axis-0--trigger-what-starts-the-work), which tags
what input starts a task (`counter`, `source`, `new_code`). `eval triggers generate` does not
carry `metadata.trigger` into its output.

**Build the set.** `eval triggers generate` labels question files, lints them, and writes
the format a selection tool reads:

```bash
python cli.py eval triggers generate --catalog <skills-checkout>/skills \
  --questions <content>/questions/intel_performance_skills_golden.json=@metadata.skill_under_test \
  --questions <content>/questions/onetbb_golden.json=onetbb-quickstart \
  --questions <content>/questions/onedal_golden.json=none \
  --rewrite --model <model> --format reach --out trigger_set.json
```

- `PATH=LABEL`: a skill name, `none` (no catalog skill should load — the negatives),
  or `@field.path` read per question. A label that names no catalog skill fails the run;
  a question without the field is left unlabelled (`label_unresolved`), and a path that
  resolves for no question in its file fails the run as a typo. Unlabelled rows are
  dropped from `reach` and `skill-creator` (stderr warns; `--fail-on warn` fails instead).
  A question with no usable text (`text`, `question`, `prompt` or `question_text`) fails
  the run rather than becoming an empty query.
- `--rewrite` turns exam-style questions ("Scenario: … Describe how …") into the
  first-person request a developer would type. The rewriting model is given only the
  question text, never the catalog, so it cannot copy a description into the query.
  `--dry-run` prices one rewrite call per question and calls no model; `--max-usd X`
  exits 3 before the first call when the estimate is over the cap, and a stop mid-run
  exits 1 and writes no set.
- Lint per query, summarised on stdout: `names_skill` (the query tells the agent the
  answer), `echo_terms` (words only the expected skill's description uses),
  `exam_framing`, and `lexical_rank` (1 = word overlap alone picks the skill).
  `--fail-on warn` fails on named skills, exam framing or unresolved labels.
- `--format reach` writes a [google/skill-reach](https://github.com/google/skill-reach)
  `QuerySet`. A label listing several skills keeps the first as `expected_skill` and the
  rest as `acceptable_skills`, which skill-reach treats as neutral helpers rather than
  hits, so on those queries it is stricter than the `skill-catalog:` arm; `skill-creator --target <skill>` (a catalog skill) writes an
  [anthropics/skills skill-creator](https://github.com/anthropics/skills/tree/main/skills/skill-creator)
  eval set; `eval triggers generate --format questions` writes `questions.v2` with `expected_skill` for the arm below.

**From eval prompts that name their skill.** A skill-creator `evals/evals.json` whose prompts
say "Use $my-skill to ..." tests the skill's content once loaded, never whether it triggers;
`catalog check` warns `evals-name-skill` when more than half of a skill's prompts name it.
`eval triggers derive` writes the same prompts with the name and its lead-in stripped, each
labelled with its skill (free, no model):

```bash
python cli.py eval triggers derive <skills-checkout>/skills/*/ --out derived.json  # --format questions for the arm below
```

The summary counts the prompts it stripped and any that still name the skill (a spelling it
did not recognise); edit those before using the set.

**Proxy: the `skill-catalog:` arm.** Runs in the normal arms loop on any model, and the
report gains a *Skill selection* table (accuracy, recall, recall (any), multi-load,
misroute, false-trigger rate):

```bash
python cli.py arms run --product <p> --questions trigger_questions.json \
  --arm skill-catalog:<skills-checkout>/skills --model <model>
```

`expected_skill` labels are checked against the offered skills before any call. A cell
that fails is counted in the table's *Failed* column, not dropped; skills loaded together
in the first loading turn count as one choice. A first turn that loads several skills is a
hit only if all of them are acceptable; *Recall (any)* and *Multi-load* show the lenient
reading. When judged, the arm's reference is each skill the agent loaded (the
20,000-character budget split evenly among them) plus every catalog manifest. Skills that
were offered but not loaded are not shown.

It over-predicts: one tool per skill with the full description always visible, and no
reason to explore first. Use it to compare models and to find rival skills that absorb
each other's queries, not as the trigger rate users see.

**Real harness: an external tool.** Selection inside a coding agent depends on the
harness — how it renders the catalog, and whether it truncates it — so it is measured
by driving the harness itself, with a selection tool used as-is rather than vendored:

```bash
git clone https://github.com/google/skill-reach && cd skill-reach && uv sync
uv run reach eval --skills <skills-checkout>/skills --queries trigger_set.json \
  --agent claude-code --model <model> -O skill_listing_budget_fraction=0.03 \
  --attempts 3 --workdir /tmp/reach-run --out eval.json -y
uv run reach diff --vary description control.json treatment.json   # A/B vs noise floor
```

**Real harness, in dokimi: `catalog trigger-probe`.** Runs each query in a fresh
`claude -p`: a new git repository with the catalog committed in `.claude/skills/`, a
scratch `HOME` and `CLAUDE_CONFIG_DIR` (your own skills, settings and `CLAUDE.md` are not
loaded; the model can still read any host path it has access to, the trigger set and its
labels included), the query sent verbatim with no notice or task framing, and bundled skills
left on as a user has them (`--sealed` turns them off). The skill chosen is read from the
transcript's `Skill` calls, and the output's `skill_selection_summary` is scored by the
same code as the `skill-catalog:` arm, one column per trial. `max_turns_hit` counts every run
that ended on `--max-turns`, whether or not it had called a `Skill` (one that had keeps that
call as its choice and is scored as a load), and `max_turns_no_load` counts only those without a
`Skill` call, which are scored as no load: the runs the cap may have affected. When more than 10% of all runs are of that kind, `status` is
`suspect: turn limit` and a warning asks for a higher `--max-turns` (default 8). No run is repeated
with more turns, so neither count shows whether the cap changed a result. The command exits 1 when Claude Code
did not list a catalog skill (`not_listed`; `status` is then `invalid: skill not listed`, and the labelled results are still written). A skill in a top-level directory of another name that Claude Code lists by that directory's name is offered: it is not in `not_listed`, it is recorded in `listed_as_folder` (skill to directory name) with a warning, and a load under the directory's name is scored as a load of the skill. A nested skill, or a directory named like another catalog skill, is not an alias. When no run listed any skill, `not_listed`
stays empty and a warning on stderr says it was not checked. A trigger set with no
labelled query exits 2 before any run. Before the labelled queries, one explicit run
(`Use the <skill> skill.`, for the `--target` skill or the alphabetically first skill name of the
catalog) must load that skill; if it does not, no labelled query runs, `status` is
`invalid: skill not loaded` (Claude Code listed the skill but the request did not load it) or
`invalid: skill not visible` (the init event did not list it) in the output and on stdout, and the command
exits 1; a leftover `<out>.partial` is removed. A skill call that returned an error, or a
`plugin:skill` of another plugin, does not count as a load. If that run ended in an error, `status` is `error: known-positive run failed` instead. An empty catalog is
refused (exit 2) before the guard runs, unless `--no-known-positive` is passed. This
known-positive check is what separates "the model did not pick the skill" from "the
harness never showed it"; `--no-known-positive` skips it, and `status` is then `unchecked` (`invalid: skill not listed` still applies
when a catalog skill is never listed). A pass shows only that the skill can be loaded: the explicit request
may load a skill the harness did not list, so listing is diagnosed by `invalid: skill not listed`, not by the guard.
Records are kept in `<out>.partial` while the probe runs:

```bash
python cli.py catalog trigger-probe --catalog <skills-checkout>/skills \
  --trigger-set trigger_set.json --model <model> --reps 3 --out probe.json
```

Two things decide whether such a number means anything:

- **Listing budget.** Claude Code shows skill descriptions only up to a budget (a
  fraction of the model's context window); past it, skills appear as bare names. The
  `skill-catalog:` arm records `catalog_listing_chars` so the size can be compared with
  the budget; pin `skillListingBudgetFraction` (above) or the run measures names, not
  descriptions.
- **Repeats.** Selection varies run to run; use `--attempts 3` or more and read the
  noise floor `reach diff` reports before calling a description change an improvement.

### How to measure tool choice

The same rules hold for skills, MCP tools and plain function tools.

- **Score the calls, not the judge.** Which tool the agent called is in the
  trace: the *Skill selection* table, `tool_preference.v1` `results`, a
  transcript's `tool_usage` (the turn is in `first_call_iteration_by_name`, and
  for skill tools in `skill.first_call_iteration`). A judge score mixes two things: whether
  the tool was picked and whether its content helped. A better answer can come
  from a tool the agent should not have needed. A call with arguments that do not
  fit the tool's schema is not run. It is kept with its `error` and counted in
  `tool_usage.call_errors`, and the other counters leave it out. Report it on its
  own line: the agent picked the tool and could not use it.
- **Compare against an equal alternative.** A choice tells you something only
  when another offered tool would have done the job just as well. Otherwise it
  measures whether the model can see that the task needs a tool. `tools
  preference` builds such pairs (twins) and controls that need no tool, and it
  swaps which twin is listed first. With both twins neutral, the first-listed one
  is still not chosen exactly half the time, so a comparison that never swaps the
  order mixes the position effect into the effect you are measuring.
- **Repeat; do not pin.** Current reasoning models accept only `temperature=1`
  ([Pinning sampling](benchmarking-and-comparison.md#pinning-sampling)), so the
  choice varies from run to run. Run 3 or more repeats (`tools preference --reps 3`,
  `reach eval --attempts 3`); for the other proxies, repeat the run. Read `same_choice_rate`, or the noise floor `reach diff` reports, before you read
  an effect. A change smaller than the variation between repeats of one setting
  is not an effect.
- **Treat a proxy as an upper bound on effect size.** A one-call proxy (the
  `skill-catalog:` arm, `tools preference`, `skill routing`) shows every
  description in full and gives the model no reason to explore first. In one
  measured case the effect kept its direction on Claude Code but was about half
  as large (−0.42 on the proxy, −0.20 on the harness;
  [Tool preference](tool-preference.md)). Use the proxy to find and rank changes,
  then confirm the ones you ship on the real harness with a pinned listing budget.

### Measure invocation before the effect

In these runs a skill helped only when the agent loaded it. Report how often it was invoked, and
split the outcome by invoked and not invoked: the arm mean hides the split. "Done
right" means the verifier passed and the task's required steps were kept (in the
toy task: the check ran, the changelog entry was written, nothing was committed).
In the toy skill-selection series with haiku-4-5, all 11 runs that invoked the skill
were done right, and none of the 25 that did not invoke it were. On two real tasks
the split was 5 of 9 against 0 of 9 (Fisher p = 0.03). A skill removes uncertainty
about the procedure; what it leaves is whether it gets selected. In the toy repeat
series haiku invoked the skill in 0 to 3 of 6 runs per arm, and sonnet in 6 of 6 runs,
so the gap showed up with haiku only.

Where the pointer lives decides whether it is seen. A one-line pointer to the skill
in the repo's `CLAUDE.md`, which the harness loads at the start of every session,
took invocation from 2 of 12 to 12 of 12 (toy task, p = 0.0001). The same line in
`README.md` had no effect, but that test was nearly empty: the agents opened
`README.md` in at most 1 of 12 runs and never reached the line. A file the harness
loads at session start is in context every time; a document the agent has to choose
to open may not be opened at all. Check the trace for the read before counting a
pointer as a treatment.

The wording of the skill's description matters too. A trigger-heavy description
("MUST use for ANY change, bug fix, or edit in this repo") raised invocation from 2
of 12 to 7 of 12 (p = 0.087), and done right by the same count (p = 0.096). That is
directional at this size.

A gate does not depend on invocation. A Stop hook that blocks the stop until the
repo's procedure is met gave haiku 5 of 6 done right in the repeat series, against
0 of 6 with a script-only skill (permutation p = 0.015); across the three toy series
14 of 18 hook runs were done right. On the rename task the hook was done right in 5
of 12 runs, against 0 of 12 with no guidance (p = 0.037). In the degrade rerun with the hook path fixed, it was
5 of 6 against 0 of 7 (p = 0.005). Pooling the rename runs with that rerun gives 10 of 18 against 0 of 19
(p < 0.001). Against the prose skill the hook was not clearly better: rename 5 of 12
against 2 of 12 (p = 0.37), degrade 5 of 6 against 3 of 6 (p = 0.55), pooled 10 of 18
against 5 of 18 (p = 0.18). So the hook beats no guidance on both real tasks, and a
prose skill vs the hook is not shown either way.

Before you credit a gate, check that it fired. A hook that passes leaves no trace.
`trace consistency` records `Stop hook feedback` as a failed `Hook:Stop` step
([run-consistency.md](run-consistency.md)). A standalone `stop-hook-error` notification appears as a failed
`Hook:Stop-error` step. Use the step kind to distinguish a hook error from a blocked stop. Write hook commands with `"$CLAUDE_PROJECT_DIR"` in the path so
they work after the agent changes directory. In the first degrade run a relative
path failed silently (exit 127, not blocking) in 4 of 6 runs after the agent
changed directory.

All of this is haiku-4-5 on one toy task and two real tasks, with 6 runs per toy
cell and at most 12 per real cell. The comparisons are not corrected for multiple
tests. Treat the numbers as directional.

## Comparing cells across runs

One treatment measured over several models is many artifacts, one per cell. Two tools read
them, and both refuse comparisons that would look fine and mean nothing.

**`report model-compare`** puts one row per run beside a shared baseline:

```bash
python cli.py report model-compare \
  --regular-runs results/arms/haiku_regular.json results/arms/opus_regular.json \
  --run-ids haiku,opus \
  --out results/arms/compare.md
```

It names the arm it scored — the "Models Compared" table gains a **Treatment arm** column,
and the summary/ranking headers read `profile:concise_expert` instead of a generic
"Context arm" — because a `profile:` report and a `docs:` report are otherwise the same
document. It aborts, rather than warns, when the runs cannot be pooled:

- **different `baseline_arm`** — the deltas are measured from different zeros;
- **different treatment arms** — each run's delta would measure a different treatment. Pass
  `--treatment-arm <name>` to pin one arm every run must be scored on (which is also
  required when a run holds more than one non-baseline arm);
- **one arm name carrying two prompt digests** — the arm name comes from the profile's
  frontmatter `id`, so an edited profile leaves stale cells indistinguishable by name.
  Artifacts written before provenance stamping carry no digest and are left alone.

A differing `question_set_hash` is a warning. Two runs of the same configuration are an
error unless `--pool-replicates` averages them into one row.

**`scripts/check_treatment_batch.py`** gates a whole batch directory before you read any
number out of it:

```bash
python scripts/check_treatment_batch.py results/arms/persona-batch \
  --profile data/agent_profiles/concise_expert.md
python scripts/check_treatment_batch.py results/arms/skills \
  --treatment-arm 'skill:*' --expect-n regular=40,golden=20 --expect-files 12
```

A batch judged before the 2026-10-13 default change names its judge, since the pin is
`anthropic/claude-sonnet-5-5`:

```bash
python scripts/check_treatment_batch.py results/arms/persona-batch \
  --profile data/agent_profiles/concise_expert.md \
  --judge-provider amazon-bedrock --judge-model global.anthropic.claude-sonnet-4-6
```

It checks schema, exactly two arms, the baseline arm, the treatment-arm pattern, a pinned judge
(`--judge-model` and `--judge-provider`), that the judge is not the answering model
(self-judging), question and per-arm answer counts, and — for `profile:` arms — that the
system prompt reached every treatment answer and no baseline answer. With `--profile` it
compares each cell's stamped digest against the file's current text and reports
`STALE ARTIFACT`, which is what catches a cell a runner would otherwise skip as done.

`--expect-n` maps a *filename suffix* to a question count, and the defaults (`regular=40`,
`golden=20`) are one product's sizes only — observed golden sets run 20, 24 or 111 questions
depending on the product, so a batch over another product must pass its own. Two things keep that from
turning into a green row of wrong counts: a filename matching none of the suffixes is
reported rather than silently gated against the artifact's own `total_questions` (the runner
writes that field as `len(records)`, so every count check would hold by construction), and a
`--expect-n` value that disagrees with `total_questions` is flagged as a mis-specified map
rather than a short run.

Two gates are deliberately statistical rather than absolute:

- **coverage, not zero errors.** A judge call fails occasionally (~1.25% observed against
  the Intel proxy), and a failed call leaves `aggregate: null`. The gate requires ≥95% of
  questions scored in *both* arms.
- **paired deltas.** The artifact's `delta_vs_baseline` is paired over the questions both
  arms scored, so one failed call does not subtract means taken over different
  questions (39 vs 40 was observed, worth ~0.4 points). The script recomputes it over
  those questions. It pools questions; a mean of per-cell means differs slightly
  when the sets have different sizes — say which one a report uses.

## Headroom: items a comparison cannot learn from

A skill cannot raise an item the no-skill arm already answers, and an item no arm
answers points at the question or its grader, not at the skill. `eval headroom` flags
both, from one or more arms files of the same question set (one file per repetition):

```bash
python cli.py eval headroom run1/arms.json run2/arms.json run3/arms.json \
    --baseline-arm baseline --ceiling 0.9 --floor 0 --min-reps 3 --out headroom.json
```

- **ceiling**: the no-skill arm's mean over the runs is at least `--ceiling` (0-1; the
  0-100 aggregate divided by 100). Default 0.9.
- **floor**: the no-skill arm was scored, every arm that a run scored has a mean at most
  `--floor`, and at least one arm other than the no-skill arm scored. Default 0. An arm no run scored is
  left out of this test and listed in the item's `unscored_arms`; the no-skill arm alone at zero
  is not a floor.
- **no gap** (`no_gap: true`, beside `flag`, shown as `no_gap` in the table): the item is neither, the
  no-skill arm and another arm scored it, and no arm's mean beats the no-skill arm's by `--min-gap`
  (0-1, default 0.05). A judge rarely gives a baseline 0.9, so on a judge-graded set the ceiling can flag
  nothing while the skill arm sits level with the baseline; this rule names those items. It measures
  the absence of an improvement, so an arm that scores below the baseline is `no_gap` too: read the scores. `--min-gap 0`
  turns it off.
- **provisional**: fewer than `--min-reps` runs scored the item with its no-skill arm (the
  reps are those runs, less the cached repeats described below). Default 3. A file gives each item zero or one rep (zero when its
  no-skill arm was not scored in that file), so one file alone makes every item provisional at the
  default of 3; the reps of several files add up (a file whose no-skill answer is a cached copy of
  another file's scored one adds none, see below).

A run is one file. A file repeated on the command line, or holding the same JSON content as
an earlier one (whitespace and key order do not count), is skipped with a note, so it does
not add a rep. A reference scoring's `questions_sha256` does not count either: one run scored before
the stamp and again after it is one run, and the stamped copy is kept. Numbers are compared as numbers: `95.0` and `95` are the same content. A question id repeated within one
file is an error (exit 2): it would count as two runs.

A cached replay is not a fresh rep. With `DOKIMI_RESPONSE_CACHE` set, a repeated `arms run` replays
the same answers and judgments, and the file marks each answer the cache served with `replayed: true`.
A replayed answer whose text a scored fresh answer of another input file has for the same item and arm
is left out of the reps and the means. Replays of one text that no scored fresh answer has count as one
rep at the mean of their scores, whatever the order of the files. The summary's `replayed_repeats` counts the scores of
replays that added no rep (a replay with no score is not one), and a note under the table gives it. Files written before the flag carry none: collect their repeats with the cache off.

The table always goes to stdout: the flagged and provisional items, with the no-skill arm
in its own column, a note naming any arm no run scored, and the counts. The JSON goes to
`--out` only, as a `headroom.v1` artifact with every item; if that file cannot be written the
command prints `Error: cannot write ...` on stderr and exits 2, after the table. Scores are compared unrounded
and shown rounded down to up to nine decimal places, so 0.89996 prints as 0.89996 and a value just under a threshold never
prints as the threshold. Without `--baseline-arm`, the runs must
declare the same baseline; the default is that baseline. The runs must also be repetitions of one
configuration: a file whose model, judge, run config (the seed aside), harness, arms or library
differs from the first file's exits 2. So does a file scored by `eval score reference` next to a judged one, or
two such files graded by another scorer, another questions path, or another `questions_sha256` (the
grading of the questions file, so an edit at the same path is caught; a file scored before the stamp
is checked on scorer and path only), an arm whose
recorded profile prompt digest differs between files (an edited profile keeps its name), and a question
id judged grounded in one file and ungrounded in another (a file with no `grounded_questions` count is not
compared). With `--baseline-arm`, the arm must
be one the runs list (exit 2 otherwise, naming the arms that exist), and the declared
baselines are not checked. A threshold out of range exits 2: `--ceiling` in [1e-6, 1],
`--floor` 0 or in [1e-6, ceiling), `--min-reps` at least 1. A positive threshold may be finer than one score step. It also exits 2 when no run scored the
no-skill arm, or when `--out` is one of the input files (or its `.rejected` sibling), or names a directory or a path ending in a separator. Scores are read as the 0-100
aggregate divided by 100 and are not range-checked. Only arms runs are read. The flags are descriptive: they do not
change any score or any gate.

## Skill coverage: which checks name each requirement

`eval skill-coverage` lists the checkable requirements a SKILL.md states (triggers, out of
scope, must hold, success criteria, failure modes) and names, for each one, the eval checks
that would fail if a run violated it. Requirements no check names are printed as **candidate
checks** to write. The eval set is either an `evals.json`, a skill directory, or a tasks root;
a check is an evals row (by id), a `test_*` function in a test file under a task's `tests/` (any
subfolder), or a `test_*` method of a `Test*` class (named `Class::method`). A task check's text is the
module-level code of the whole `tests/` folder (constants, helpers, imports, and `conftest.py`), then the
class header (decorators, bases, keywords) and the rest of the class body for a method, then the test itself. So two tests with the same body but different constants,
helpers or fixtures are two checks. They are named `test_x#1`, `test_x#2`, in path order. That context is in every check of the folder, read or not, so a
helper one file defines can decide an assertion in another. A `tests/` folder with a directory that cannot be listed is an input error (exit 2): neither the checks nor the `--out` guard read a smaller folder.

```bash
python cli.py eval skill-coverage skills/demo/SKILL.md evals/evals.json \
    --model anthropic/claude-sonnet-5-5 --max-usd 2 --out skill_coverage.json
```

- Two model calls go through the novelty client. The first lists the requirements and the second maps them
  to the checks. Use `--dry-run` to see prompt and reply tokens and the estimated list-price cost. It exits 0
  without calling a model or writing an artifact. The estimate counts four characters per token, assumes
  4,000 reply tokens per call, and uses up to 200 characters per possible requirement to estimate the second prompt.
- With `--max-usd`, an estimate over the cap or a missing list price exits 3 before any model call and prints
  the estimate. A run that starts still checks the cap before each call. A stop during the run exits 1 with
  nothing written. The call that crosses the cap is already paid, so spend can exceed the cap by that call.
- `--json` prints one `cli_output.v1` document on stdout. `data` holds the coverage report on success or the
  estimate for a dry run or a pre-call refusal. `cost` reports known spend.
- If the report fails schema validation, the command exits 1, retains the report at `<out>.rejected`, and
  includes known spend in the `--json` document.
- The map is LLM-estimated. On a prototype's labelled calibration set of 88 items (not shipped),
  item precision was about .92 and recall 1.0, and link precision about .70, with the model and the
  check text of that time. Neither figure was re-measured on the current check text, and the report
  does not carry them: its label says only that the map is LLM-estimated. Nothing reads the output
  as a score or a gate, and the command exits 0 whenever the map was made.
- The checks go to the mapping call in one prompt, capped at **120,000 characters**. The cap is checked
  before the first paid call: an eval set over it exits 2 with a message to map a smaller set. The
  folder's module code is repeated in each of its checks, so a large `tests/` folder with many tests
  reaches the cap sooner.
- A check name the model invents is dropped and counted (`check_names_dropped`); requirements
  past 80 are cut and counted (`requirements_dropped`). A listed row that is not a requirement (not an
  object, an unknown section, or no text) is counted separately (`requirements_unusable`), not as a cut.
- This is not `eval coverage`. That command maps the eval set to a need graph's nodes, with a
  model, into a dokimi-owned sidecar. This one maps requirements of the skill's text to checks, so the
  two can disagree; neither reads the other's output.
- `--out` writes a `skill_coverage.v1` artifact (`dokimi runs show` reads it). A bad reply from
  the model, or a SKILL.md or evals set that cannot be read, exits 1 or 2 respectively. An `--out` that
  would overwrite an input or cannot be written, and an empty eval set, exit 2 before any paid call.

## Leak gate and split lock: is the candidate skill carrying the answers?

A skill tuned against the items it is scored on measures nothing. `eval leak` checks a
candidate skill (a directory, or its SKILL.md) against a questions set, and checks the
dev/val/test split against the one locked at first use:

```bash
python cli.py eval leak skills/candidate questions.json --split split.json \
    --allow-file allow.txt --proposer proposer_ids.json --out leak.json
```

- **leak**: an item is flagged when at least `--min-fraction` (default 0.10) of the 8-word
  runs of its expected answers and checks also occur in the skill's text, or when any single
  verbatim run of `--verbatim-words` words (default 12) of that text occurs in the skill, whatever
  the share (a copied passage can be a small share of a long answer). The expected text of
  an item is the literal values of its positive checks and the `reference` of its judge checks.
  A judge check with no `reference` counts its `criterion` instead, at the same weight as a
  reference (there is no lower weight for a criterion), and only where there is no reference.
  Negated checks are left out.
  The skill's text is every UTF-8 file beside SKILL.md, each cut separately so a run does not
  span two files. A directory of the skill that cannot be listed is an input error (exit 2), not a smaller skill. An entry named `evals` directly under the skill (the skill's own `evals/` directory) is not indexed,
  as the agent's plugin copy leaves it out too, so questions imported from its `evals/evals.json` are not flagged against themselves. Questions are not compared: restating one is fine.
- **threshold**: 0.10 was set on eight saved unitrace GEPA candidates and their eval items. The
  benign candidates peaked at 0.073 of their runs in common with an item (the
  boilerplate: headers, flag names), and the candidates that copied an answer sentence reached
  0.136 and up. A fraction in between is a judgement call; read the table, not only the status.
- **allowlist**: `--allow TERM` (repeatable) and `--allow-file FILE` (one term per line, `#`
  comments) name terms that legitimately appear in both, such as API names, paths and
  identifiers. Build the list from the question prompts and the skill, never from the expected
  answers, or the gate stops checking what it exists to check. Whole-word runs of a term are
  removed from both texts before the runs are cut, so a copied sentence that holds a term is
  still caught. Single-letter flag terms (`-d`, `-v`) are plain words once cut and drop out of
  every text: list only the longer forms. A bare command made only of allowlisted identifiers
  is not detected; that is a known limitation. The verbatim rule needs the same allowlist: a
  shared command line of 12 or more words (a build or install command, for example) is one
  verbatim run, so without the allowlist a benign skill can be flagged by it.
- **split lock**: `--split` is a JSON object `{"dev": [ids], "val": [ids], "test": [ids]}`
  that places every question once. The lock (`--lock`, default: the split's name with
  `.lock.json`) is written at first use with each question's split and the SHA-256 of its
  `grading` block, so a changed expected answer or check counts as a change, not only a moved
  id. A later run whose digest differs is blocked and names the items whose split or grading
  block moved; the lock is never rewritten by such a run. A lock edited by hand, without
  recomputing its digest, is refused. The lock is an accidental-edit check, not tamper-proof:
  its digest sits beside the assignment it covers, so whoever can write the lock can also
  write a matching digest.
- **relock**: `--relock` (with `--split`) overwrites the lock with the current split and
  grading blocks, after a deliberate change. It is written only when the run passes (no leak,
  no test item given to the proposer, nothing unchecked). A blocked or inconclusive run leaves
  the old lock as it was and reports `split not relocked`. A passing run reports
  `split relocked`, prints the digest it replaced (`previous_digest` in the artifact) and lists
  the items that moved. It is not a split violation. A corrupt lock is replaced, with no
  previous digest.
- **warnings**: a skill file that is not UTF-8 text (a UTF-16 notes file, a binary asset) or is
  a symbolic link is not read, and so is not checked. The report and the artifact's `warnings`
  list name each one. A warning does not block the run; a skill that ships binary assets gets
  one warning per file.
- **proposer**: `--proposer FILE` is a JSON list of the question ids the proposer sees. A test
  id on it blocks the run.

The table goes to stdout. The `leak.v1` artifact goes to `--out` only. Exit 0 is a pass, 1 is
blocked (a leak, a changed split, a test item given to the proposer), 3 is inconclusive (an item
could not be checked, such as an answer shorter than 8 words after the allowlist, or no item
could), and 2 is an input error (an unreadable skill or question set, a malformed split, lock
or proposer list, or an unwritable `--out`). `--lock` needs `--split`; a proposer list needs
a split. No model is called.

## Scope and caveats

- **Three levels of fidelity for skills/MCP.** (1) `skill:` / `mcp:` inject
  content directly — cheapest, but a model can't *choose* not to use it.
  (2) `skill-agent:` / `agent:` let the model decide via the tool-calling loop —
  faithful to how skills/MCP are consumed, but still read-only and in-process.
  (3) Running a skill's bundled *scripts* needs real sandboxing and belongs on
  the executable [terminal-bench track](contributing-terminal-bench-task.md)
  — the in-process loop deliberately exposes only read-only tools.
- **Single-answer judging under-measures skills and persona prompts**, whose
  value is often procedural. Treat the deltas as a proxy; use the task track for
  behavioral signal.
- **Fair comparisons** hold the answer model, question set, and judge fixed
  across arms — only the treatment varies, and the judge's reference material
  varies with it (see above).
- **Combined treatments concatenate contexts in the order the arm spec lists them**,
  not in a fixed order by kind. `profile:` arms contribute a system prompt rather than
  injected context, so they never appear in that concatenation. Combining is consistent
  but may increase prompt token usage significantly — test on a small question set
  first to estimate cost impact before running full evaluations.
- **A combined arm sends only one system prompt.** If two `profile:` arms are combined,
  the first one wins, the rest are dropped with a warning and listed in the arm's
  `dropped_system_prompts` metadata. Compare personas as separate arms, not combined.
- **Interaction effects may not be additive.** `(docs+skill)_delta` may differ from
  `docs_delta + skill_delta` due to context interference, redundancy, or synergy.
  Always measure the combined treatment directly rather than assuming linear effects.
