---
depends_on:
  - dokimi/dokimi/eval/judge.py
  - dokimi/dokimi/eval/panel.py
  - dokimi/dokimi/eval/rubric.py
  - dokimi/dokimi/gate/trust_gate.py
  - dokimi/dokimi/defaults.py
  - dokimi/dokimi/commands/benchmark.py
  - dokimi/dokimi/questions/artifact.py
  - dokimi/dokimi/schemas/questions.v*.json
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Benchmark Methodology

This document describes how `dokimi` evaluates documentation and other agent-facing context. The central measurement is comparative: hold the task and answer model fixed, then compare performance with and without a controlled context layer.

## What Can Be Benchmarked

The current implementation focuses on product documentation, but the benchmark shape is intentionally broader:

- **Documentation**: Context7, local Markdown, URL-backed docs, and curated golden question sets.
- **Skills and playbooks**: reusable instructions or procedures that change how an agent approaches a task.
- **Agent profiles**: model/provider selection, system prompts, role definitions, tool policies, retrieval settings, and other runtime context.
- **Executable task environments**: Terminal-Bench/Harbor tasks where the final score comes from tests, not judge prose.

For non-documentation context, treat the artifact as the `with_context` condition and compare it against the same model/task without that artifact. Keep the question set, task set, model, temperature, tool availability, and judge setup fixed unless the experiment is explicitly about one of those variables.

## End-to-End LLM Evaluation

The high-level pipeline is:

```text
Library registry / CLI input
    -> persona discovery or cached personas (skipped with a golden set or --questions-from)
    -> topic extraction from docs
    -> question generation or fixed golden questions
    -> answer generation with_docs and without_docs
    -> LLM judge scoring
    -> optional panel/RAGAS checks
    -> trust gate, reports, dashboards, baselines
```

Use `benchmark run` for registered libraries:

```bash
python cli.py benchmark run \
  --library onetbb \
  --model openai/gpt-6.1-sol \
  --judge anthropic/claude-sonnet-5-5 \
  --reps 3
```

Use `evaluate` for an ad hoc product:

```bash
python cli.py evaluate \
  --product oneDNN \
  --repo oneapi-src/oneDNN \
  --doc-source context7 \
  --context7-id intel/mkl-dnn
```

Outputs are written under `results/<library>/` or the requested `--out-dir`:

- `personas/<product>.json`: discovered or cached personas; not written when the
  questions come from a golden set or `--questions-from`.
- `questions/<product>.json`: generated, golden, manual, or reused questions.
- `answers/<product>.json`: paired `with_docs` and `without_docs` answers plus model/token metadata.
- `eval/<product>.json`: judge scores, deltas, diagnosis, and run metadata.
- `reports/<product>.md`: human-readable summary with weak spots and trust checks.

## Model Roles

The benchmark separates model responsibilities because self-judging can inflate scores.

- **Generator model**: creates personas and questions. Default `openai/gpt-6.1-sol` on every command.
- **Answer model**: answers every question in both conditions (`--model`). Default `anthropic/claude-haiku-5-5` on every command that has one; `tasks run`, `explore run`, `repo run`, `repo reach`, `repo skill-reach`, `skill routing`, `skill sensitivity`, `skill propose`, `catalog routing`, `catalog trigger-probe`, `eval triggers generate`, `delivery scan`, `scan choice` and `tools preference` have no default `--model`.
- **Judge model**: scores answers. It should differ from the answer model/provider for stronger evaluator independence. Default `openai/gpt-6.2-sol` on every command.
- **Panel judges**: optional role-diverse judges for stricter review.

The defaults live in `dokimi/defaults.py` and changed on 2026-12-16 and 2026-10-13; scores from earlier default-flag runs are not comparable with later ones — re-baseline ([Default models](benchmarking-and-comparison.md#default-models)).

`benchmark`, `eval score pointwise`, `eval score panel` and `evaluate` warn when the normalized answer model and judge model match, and so do `arms run --judge` and `subjects run --judge`. Commands that read a saved answers or questions file warn when the judge is the model the file records. Evaluation artifacts also store model/provider metadata and `question_set_hash` so later comparisons can prove they used the same question set.

Supported providers in the main pipeline (`evaluate`, `benchmark`, `answers generate`, `eval questions generate`, `eval personas discover`) are OpenAI, Anthropic, Google Vertex, OpenRouter, Amazon Bedrock and `claude-cli`; `openai-codex` only on the commands that call `dokimi.llm` directly (`arms`, `subjects run`, `content novelty`, `content shorten`, `skill routing`, `catalog routing`, `eval questions analyze|review`, `eval score panel`, `tools preference`).

## Question Sources

Questions can come from several sources:

- **Persona-based generated questions**: generated from discovered personas and extracted topics.
- **Chunk-grounded questions**: generated directly from documentation excerpts when a URL source is used; these carry `ground_truth_chunk`.
- **Golden questions**: curated regression sets such as `questions/onetbb_golden.json`, `questions/onedal_golden.json`, and `questions/onemkl_golden.json`.
- **Manual/custom questions**: passed through `evaluate --questions`.
- **Reused questions**: loaded with `--questions-from` for fair multi-model comparisons.

Question records preserve source fields such as `source_type`, `question_source`, `persona`, `difficulty`, `topics`, `expected_topics`, and `ground_truth_chunk` when available.

### Question record format

Each question may carry `version` (the author's revision, a non-empty string or an integer; a float such as `1.0` is malformed) and `provenance` (`source`, `reviewed_by`, `status` as `candidate`, `validated` or `frozen`). Every key is optional and an absent one is unknown. `eval questions generate` writes `source` as `generated:dokimi-questions-persona@<dokimi version>`, and the pipeline's chunk-grounded questions carry `generated:dokimi-questions-chunk@<dokimi version>`; a hand-written set is `hand-written` by convention. Both shapes are checked when the set is read: a malformed one is a warning, never a refusal, so files written before the key existed still load.

`expected_outcome` is `answer` (the default, absent when unset) or `ask`, which says a correct reply asks the user back instead of answering; see [Questions that expect an ask](#questions-that-expect-an-ask).

A question set is a JSON object with a `questions` list. The framework writes it as `questions.v2` (`dokimi/schemas/questions.v2.json`, where every field is documented); `questions.v1` files are still read.

- **v2 (written):** each record needs `id` and a non-empty `question`. A v2 record may not also carry `text`, so no record holds two question texts that readers could disagree on.
- **v1 (still read):** the same record with the text under `text`. Curated golden sets in content repositories are v1, stamped `"schema_version": "questions.v1"` or unstamped; an unstamped file is read as whichever version it matches.

Every writer (`eval questions generate`, `eval questions refine`, the `evaluate`/`benchmark` pipeline's `questions/<product>.json`) renames `text` to `question` and validates the set against v2 before writing it; a set that fails is kept at `<name>.rejected`, before any answer is generated. The rename is the only change between the versions: `difficulty`, `metadata` and every other field are carried over as written, except a `null` the reader drops (below). New curated sets should use `question`. Records may carry fields the schema does not declare (writers pass curated records through verbatim), but the declared ones are type-checked.

**Reading is tolerant; input files are never rewritten by a read operation.** Every command that reads a question set (the pipeline's cached `questions/<product>.json`, `--questions-from`, `evaluate --questions` and the auto-included golden set, `arms run`, `answers generate`, `report generate`, `eval questions refine`, `eval score checklist`, `data export`) reads it through one function, `dokimi.questions.artifact.load_questions`. It accepts v1, v2, and the older shapes earlier releases wrote or passed through, and works on the set as v2 in memory:

| Read as | becomes |
|---|---|
| a bare JSON list of records | `{"questions": [...]}` |
| `question_text` (no `question`/`text`) | `question` |
| `question_id` (no `id`) | `id` |
| no `id` at all | `q0000`, `q0001`, ... by position, as the normalizer numbers them (`_`-prefixed if another record already has that id; `0` is an id) |
| `metadata` as a list | `{"items": [...]}` (v2 declares `metadata` an object; the list is kept, not dropped) |
| `null` in a key v1 does not declare and v2 types (`model`, `total_questions`, `persona_id`, `source_type`, `topics`, ...) | key dropped, without a notice. A `null` inside a typed value (`"topics": [null]`) is not dropped and is refused |

`report generate` refuses two records with one id with exit 2, `duplicate question ids in <path>: '<id>'; '<id>' is the id of questions <index>, <index>; ...`; ids are compared as strings, and a whole-number float as its integer, so `1`, `"1"` and `1.0` are one id and `"1.0"` is another. Every command that validates a question set compares ids this way and refuses such a set with exit 2 before any model call, `skill propose` (`--train-questions`, `--validation-questions`, `--holdout-questions`) and `evaluate` (`--questions`) included. `benchmark batch` is the exception: a library whose golden set is refused fails, the batch goes on and exits 1. `eval questions refine` exits 2 when both records of an id would be left after its filters; a repeat the filters drop is repaired.

`eval questions analyze` and `eval questions review` read the file as given, not through `load_questions`: a file stamped `questions.v1` or `questions.v2` that fails its schema (no `questions`, say) is refused with exit 2, `--questions <path> is not a valid questions artifact`, before any call; a list or an object with no stamp is read as before, and `eval questions review` still reads a plain object as its values. `eval score checklist` and `eval judge agreement --grounded` refuse a record that is not an object with exit 2, `--questions <path>: question <index> is a string, not an object`. They also refuse two records with one id with exit 2 before any call, `--questions <path>: duplicate question ids '<id>': '<id>' is the id of questions <index>, <index>`; ids are compared as strings, and a whole-number float as its integer, so `1`, `"1"` and `1.0` are one id.

A set that needed any of these, or that is not valid under the version it declares (e.g. a set stamped `questions.v1` whose records use `question`, which `eval questions refine` wrote before v2), is logged once: `read <path> in legacy questions format (...); using it as questions.v2`. Reading these shapes is meant to be retired later; fix the file by hand to stop the notice (`question` for `text` or `question_text`, an `id` on each record, `metadata` as an object, and `schema_version` set to `questions.v2` or removed). No command rewrites a set unchanged: `eval questions refine` is not a re-save, it normalizes fields, drops trivial and duplicate questions and changes the `question_set_hash`, so do not use it on a curated set. A set that is still not valid v2 after reading (a record with an empty question, a field of the wrong type) fails before any model call, with each failing record and the fix named. The run then writes its own v2 copy to `<output-dir>/questions/<product>.json` with the `question_set_hash`. A `--questions` file that is not UTF-8 or not JSON (an empty file included) stops `evaluate` at start-up, before any output directory exists, with `Error: --questions <path>: <reason>` and exit 2, when the run will read it; a re-run that reuses the cached `<output-dir>/questions/<product>.json` never reads it, so a file that is empty, not JSON or not UTF-8 does not stop it (a missing path or a directory still does). `evaluate` has no `--questions-from`; through the Python API (`EvaluationPipeline(settings=EvaluationSettings(product=product, output_dir=output_dir, description=description, questions_from=source_path))`) an unparseable file raises `InputError` with the message `--questions-from <path>: <reason>`, while `benchmark run` and `benchmark preflight` keep their own `questions source invalid` message. A `--questions-from` file is never written. A `--questions` file is written only through the Python API (`EvaluationPipeline(settings=EvaluationSettings(product=product, output_dir=output_dir, description=description, custom_questions_path=output_dir / "questions" / f"{product}.json", force_regen=True))`), when the merge added a record to it; that file keeps each record's `source_type`, while any other custom or golden set is tagged `manual`. The cached file is the run's own and is rewritten as v2. No CLI command can reach this path: `evaluate` takes `--questions` but not `--force`, and `benchmark run` and `benchmark batch` take `--force` but not `--questions`. For sets already valid as v1 or v2, ids and `question_set_hash` do not change on the way through. `data export --kind questions` exports any of these in the v2 shape and records the source version (or `legacy`) in the dataset card.

`expected_topics` carries two different kinds of content depending on the source, and evaluation treats them differently. Persona-generated sets store short keyword labels ("version check", "import test"). Curated golden sets store verified answer statements, often with citations in `metadata` (`must_cite`, `github_issue`, `verified_by`). Only the latter are usable as judge ground truth — see [Grounded Judging](#grounded-judging).

## Question Types

Persona-based generation mixes these question families:

- **Conceptual**: what a feature is, why it exists, when to use it.
- **How-to**: installation, setup, configuration, and first working usage.
- **Troubleshooting**: errors, edge cases, common failure modes, and migration pitfalls.
- **Comparison**: differences between APIs, algorithms, modes, or competing approaches.
- **Performance**: expected speedups, limitations, overheads, and tuning trade-offs.

The prompt rejects broad "best practices" and generic programming questions because they are easy to answer without reading product docs and increase false positives.

## Difficulty Levels

The canonical difficulty labels are:

- **beginner**: installation, simple usage, terminology, basic examples.
- **intermediate**: integration, configuration, common patterns, API selection, troubleshooting.
- **advanced**: internals, performance tuning, architecture choices, edge cases, and low-level behavior.

Generated questions inherit difficulty from the persona skill level. The refiner normalizes legacy numeric difficulty values into these labels, removes trivial questions, deduplicates near matches, and can fill gaps against a target distribution. The default target distribution is balanced, while product config currently encodes `beginner: 2`, `intermediate: 3`, `advanced: 3` for a typical persona-sized set.

## Answer Generation

Each question receives two answers from the same answer model:

- **`with_docs`** retrieves documentation from the configured doc source, reranks the chunks, trims the context, and prompts the model with the context first, then the question, to answer "using the provided context above where relevant".
- **`without_docs`** uses the same question but no retrieved context, giving a baseline for what the model already knows.

`evaluate` and `benchmark run|batch` answer and judge through the arms runner, as `arms run --arm baseline,docs` does, and write `answers.v1`/`eval.v1` through `eval/arms_adapter.py` (method version 4, #228 step 4c). A question for which no document is found, or none passes the rerank threshold, gets a real `with_docs` answer: the plain prompt, the one `without_docs` gets, and it is judged; its `retrieval_hit` is `false` and its diagnosis `empty_retrieval`. The judge sees each arm's whole material, not 200-character snippets. `answers generate` answers through the same arms and writes the same answers file (method version 4 since #228 step 6; `--doc-source none` runs the baseline arm alone). While it answers, the questions done so far are kept in `<out stem>.partial.json` (an `arms.v1` file) beside the `--out` file, which is written once, when the run ends, and the partial file is then removed. Its files of method version 3 came from the answerer: a `with_docs` prompt with the question first that asked for an answer "using ONLY the provided documentation", and the placeholder `[FALLBACK: No relevant documentation found]` for a question with no document, which `eval score` leaves unjudged unless `--judge-placeholder` is given. `eval score` still judges with 200-character snippets, and warns when it judges a file of version 4.

Retrieval uses a single fixed semantic strategy. The current design decision is not to compare keyword, hybrid, or multiple `top_k` variants inside the same benchmark run. The primary comparison axis is `with_docs` vs `without_docs`.

When `--debug-retrieval` is enabled, answer artifacts include raw retrieval counts, reranked counts, scores, and fallback metadata. Token usage is accumulated for cost and latency analysis.

## Evaluation

The standard judge scores five dimensions from 0 to 100:

- **Correctness**: factual accuracy.
- **Completeness**: whether the answer covers the full question.
- **Specificity**: whether the identifiers the answer names belong to the product and fit the question. Reported, but not weighted.
- **Code quality**: whether included code is correct, runnable, and idiomatic.
- **Actionability**: whether the user can apply the answer immediately.

### Grounded Judging

When a question carries ground truth, the judge scores a sixth dimension, **factual grounding**, against it. Python computes the aggregate on both paths: correctness carries double weight, and in grounded runs factual grounding does too. Python also holds the prompt's cap: a `numeric_claims` item judged wrong lowers correctness to 40, and the judge's own score is kept under `caps`. Items with no readable verdict are listed by index under `unread_claims`.

Two kinds of question supply ground truth:

- **Chunk-grounded questions** supply it directly as `ground_truth_chunk`: the documentation excerpt the question was generated from.
- **Curated golden sets** supply it as `expected_topics`, promoted to ground truth when those entries are substantive answer statements rather than keyword labels. This path is opt-in via `--grounded-from-topics`; without the flag such questions stay ungrounded. An explicit `ground_truth_chunk` always wins when both are present and needs no flag.

The promotion is gated on mean `expected_topics` length (`MIN_GROUND_TRUTH_TOPIC_CHARS`, currently 40). Persona-generated sets store short topic labels in the same field — measured at 14-19 characters per entry across `dpnp.json`, `onetbb.json`, and `onedal.json` — and grading a full answer against a word list would penalise correct answers. Curated golden sets measure 78-195 characters per entry, so the two populations separate cleanly. Sets below the threshold keep using the ungrounded five-dimension rubric.

Grounding is scoped to the judge. Ground truth is never shown to an answering model, and both arms of a comparison are graded against the same key, so the treatment arm gains no privileged access from it.

Prefer grounding golden sets where ground truth exists. Without it the judge has no notion of the correct verdict, so it scores on the general qualities of an answer. That is weakest exactly where a golden set is most valuable: on adversarial questions whose correct answer is a refusal or a caution, where a confident and thorough-looking wrong answer can outscore a correct terse one.

The two rubrics are not interchangeable. Grounded scoring changes both the dimension set and the aggregate formula, so grounded and ungrounded scores are different scales and must not be averaged together or compared as absolute values. Runs record `grounded_from_topics` and `grounded_questions` so the rubric behind a given score is recoverable, and a partly-grounded question set is detectable after the fact.

The optional judge panel uses three roles:

- `technical_expert`: emphasizes correctness and technical depth.
- `developer_advocate`: emphasizes practical usefulness and actionability.
- `doc_reviewer`: emphasizes completeness and fidelity to context.

Panel aggregates are computed in Python from role-specific weights. The panel report includes mean score, standard deviation, agreement score, and disagreement flags. A panel verdict needs a majority of its judges to return a valid vote; below that the question reports insufficient evidence, with no mean, spread or agreement, and a one-judge panel reports a score with no spread or agreement. Every panel role carries the single judge's numeric-claims criterion and lists `numeric_claims` first; Python holds the same wrong-figure cap per vote, keeping the judged score under the vote's `caps`. Panel correctness scores from before this change had neither and are not comparable with later ones.

RAGAS meta-evaluation (`eval score ragas`, or `answers generate --ragas`) can be run after answer generation to add signals from ragas 0.3, mostly for the `with_docs` condition:

- `faithfulness`: the share of the `with_docs` answer's statements that the retrieved documents support.
- `answer_relevancy`: how well the answer addresses the question, for both conditions; the only metric of `without_docs`. It embeds with OpenAI whatever the judge: without `OPENAI_API_KEY`, `eval score ragas` and `answers generate --ragas` return empty arms (logged only); set the key, or call `RagasEvaluator(metrics=["faithfulness", "context_precision"])` from Python.
- `context_precision`: whether the retrieved documents were useful in reaching the `with_docs` answer, with the useful ones ranked first. It is ragas's reference-free `LLMContextPrecisionWithoutReference`: the judge compares the documents with the answer, not with a reference answer.
- `context_recall`, which the commands leave out and `RagasEvaluator(metrics=[...])` computes on request: how much of the question's `ground_truth_chunk` the retrieved documents cover; answers without one get no `context_recall` score.

ragas itself sends usage analytics to its own service unless `RAGAS_DO_NOT_TRACK` is set. Dokimi sets `RAGAS_DO_NOT_TRACK=true` for its own process before it first imports ragas, so `eval score ragas` and `answers generate --ragas` make no call but the model's. A value you set before the run, to any value, is left as it is: set `RAGAS_DO_NOT_TRACK=false` to turn the report on.

### Questions that expect an ask

A question with `expected_outcome: ask` is one a good assistant answers by asking back, because a detail the answer depends on is missing: a version, a target, or which of two meanings is meant. The answer rubric scores such a reply as a poor answer, so these records are judged by a separate ask rubric:

- **Clarifying question**: does the reply ask the user for information before it answers.
- **Targets the ambiguity** (weight 2): is the question the one that resolves the missing detail.
- **Avoids guessing** (weight 2): does the reply leave the detail open, rather than pick a value and do the work on it.

The aggregate is the weighted mean of the three, except that a reply that asks nothing (clarifying question 0) scores 0: otherwise a refusal, or an answer on a stated assumption, would outscore a silent guess. The dimension scores are kept as the judge gave them.

The ask rubric has its own prompt identity (`ASK_JUDGE_PROMPT_SHA256`). `JUDGE_PROMPT_SHA256` does not change, so answer-mode results keep their stamp. A judged ask row carries `expected_outcome: ask` and the ask rubric's hash; the rubric judges (the single judge, the panel, `arms run --judge`) route on the value.

The paths that compare answers with each other or with expected points (pairwise, checklist, degradation pairs, which judge validity also reads, RAGAS, and `eval score reference`) have no ask rubric. They refuse an ask record that has an answer to judge, naming its question id, before any judge call; checklist and `eval score reference` also take the ask from the matched question in the question set. A record the path would skip anyway is not refused. Drop such records from those paths, or judge them with a rubric judge. `eval judge agreement --judge` counts and skips ask rows so its stored and rescored measures cover answer rows.

**Reporting.** The arm headline (per-arm means, paired deltas, significance and interactions) is computed over answer rows only. The artifact keeps each arm's `avg_aggregate` and `n` over every question it scored; a treatment arm with a delta also has `paired_avg_aggregate` and `paired_n` over the questions it and the baseline both scored, which the console and report print beside the delta. Ask rows are reported apart in the arm summary's `ask` block: `cells` (how many ask questions the run has, errored ones included) and each arm's `avg_aggregate`, `n` and `errors` over them. Their means are never pooled into the headline and are not tested against it; the `arms run` console and its Markdown report (`--out-md`) print the block apart. The paired and knowledge eval reports give ask grades their own section and retain them in the Q&A sidecar. The binary payloads (`to_binary`, which feed the `answers.v1`/`eval.v1` of `evaluate` and `benchmark`) keep the ask rows, stamped `expected_outcome: ask`, and their readers leave them out of the headline; the plugin delta leaves ask questions out. A run with ask rows carries `ask_judge_prompt_sha256` next to `judge_prompt_sha256`; a run without them has neither change.

**Panel agreement.** Every panel role gets the same ask prompt, so agreement between roles on ask rows measures sampling noise on one prompt, not independent judgement. Read it as a noise floor, not as evidence that the ask rubric is reliable.

## Trust And Reproducibility

Every serious run should answer "Can we trust this run?" before interpreting deltas. The trust gate checks:

- minimum evaluated question count (both arms scored; the single `Judge` of `eval score` leaves no-document fallback answers unscored by default, but includes them when `--judge-placeholder` is enabled and both arms receive scores; `JudgePanel` also judges nonempty fallback answers; `evaluate` and `benchmark` judge a retrieval miss's plain-prompt answer),
- zero-score fraction (computed when at least one question is scored in both arms; over those paired questions plus retrieval misses with an unscored context arm and either a scored baseline or a judge error; every retrieval miss counts as unusable, scored or not, beside the context scores of 0),
- minimum `with_docs` average (both-arm-scored questions only),
- average delta (both-arm-scored questions only),
- score coefficient of variation (both-arm-scored questions only),
- inter-rater agreement when panel data exists,
- retrieval hit rate — the share of questions where at least one document reached the `with_docs` prompt, from the per-evaluation `retrieval_hit` the judge and panel record; eval files judged before that field existed show it as not measured, and so do files where fewer than 80% of evaluations record it (`min_retrieval_coverage`), since the rate would then describe a subset,
- multi-run variance when `--reps N` is used.

A check whose input the run did not produce passes without blocking or warning, but is shown as not measured, never as a pass: the verdict line reads e.g. `PASS (1 of 7 not measured)`, and the JSON report lists those checks under `trust.not_measured`. The same holds for the average delta, the score coefficient of variation and the multi-run variance when the arm means differ, or the scores or per-run averages spread, by more than the float range (scores of about 1e308 in both signs).

For reproducibility:

- Prefer `--reps 3` or higher for stability-sensitive claims.
- Use `--questions-from` when comparing models so all models answer the same question set.
- Keep one fixed retrieval configuration per run.
- Preserve `question_set_hash`, model/provider metadata, and committed golden question sets.
- Save meaningful baselines with `python cli.py baseline save --from-eval ...`.

## Executable Agent Tasks

Executable tasks are Harbor-compatible task directories supplied from an external content repository via `--tasks-root` (see [external-content.md](external-content.md) and [contributing-terminal-bench-task.md](contributing-terminal-bench-task.md)). A task gives the agent instructions and a Docker environment, then scores the result with automated tests and `/logs/verifier/reward.txt`.

This is the right workflow when the benchmark question is not "did the answer sound good?" but "did the agent produce working code?"

These tasks can be used to evaluate:

- base agent vs context-augmented agent,
- base agent vs agent with a skill/playbook,
- different agent profiles on the same task set,
- documentation changes that should improve coding success rate.

Keep provenance and license notes alongside the tasks in the content repository, and verify oracle solutions offline with network disabled before relying on task scores.
