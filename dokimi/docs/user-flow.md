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

## Evaluate product discovery and use

Start from a pinned Git checkout or saved documentation. A product with a
public site, hosted API, CLI manual, or tool catalog can use local snapshots of
its documentation, API specification, examples, and limitations. The
document source reads Markdown, reStructuredText, text, JSON, and YAML files.
It hashes their contents and records the excerpts sent to the generator.

```bash
python cli.py visibility generate --documents /path/to/saved-product-docs \
  --product 'Example API' --context docs --out results/visibility/scenarios.json
```

Choose `--context overview` for the overview, `--context docs` for documentation
and examples, or `--context graph` to add resolved links. For a repository,
pass the checkout as the positional argument and pin it with `--revision`.
Add `--index` in graph mode to include definition excerpts from a SCIP index
built for that revision. Repository graph mode follows relative inline Markdown
links and reStructuredText includes. It also recognizes oneDAL's Sphinx C++ and DPC++
example references into its oneAPI examples directory. The evidence order gives
installation and usage pages priority alongside the oneDAL and scikit-learn-intelex
page names `algorithms`, `patching` and `verbose`. Use `--evidence-only` to inspect
the context before paying for generation. Use `--max-files` and `--max-lines` to adjust the
evidence budget when a reference section sits past the default excerpt.
The scenario bundle records model, source identity,
evidence paths and ranges, and a usage draft with observable checks.

Repeat `--family` to reserve questions for user workflows that would otherwise
compete for the same budget. Choose families from documentation, tool
descriptions, or product knowledge before running the review. Each family
receives an equal share of `--count` with any remainder assigned in flag order.
The bundle records the quotas and the family the generator assigned to each
scenario. The reviewer gets the question, evidence, and independent reference
intents. A generated family label does not count as evidence of coverage.

```bash
python cli.py visibility generate --documents /path/to/saved-product-docs \
  --product 'Example API' --context docs --count 4 \
  --family 'Search' --family 'Look up known records' \
  --out results/visibility/family-scenarios.json
```

Review scenarios against a separately authored `visibility_intents.v1`
artifact. Describe the user problem, decisive constraints, and whether the
product supports it. Use `family` for the user's workflow and `capability` for
the documented product function that solves it. One capability can cover
several problem intents with different constraints. Use `weight` when an
independent source establishes relative frequency or importance.

```bash
python cli.py visibility review results/visibility/scenarios.json \
  --intents /path/to/reference-intents.json --model PROVIDER/REVIEWER_MODEL \
  --out results/visibility/review.json
```

Use a judge different from the generator and audit its verdicts. Add
`--judge PROVIDER/SECOND_MODEL` to get a second independent verdict for
each scenario. Both verdicts and the fields where they differ are saved.
A disputed intent match, grounding, realism, or control excludes the
scenario from confirmed coverage. A dispute limited to measurability
affects the usage draft count. Failed judge calls remain visible in partial
results.

Intent coverage is the fraction of supported reference intents matched by at least
one realistic, evidenced question with a valid counterexample. Grounded intent
match coverage (`intent_match_coverage`) shows how many supported intents
have a realistic, evidenced question regardless of the control verdict.
A partial review retains confirmed matches and leaves both coverage rates unavailable.
Unsupported matches, unmatched questions and reviewer errors are recorded
separately.
Usage draft quality measures whether the outcome is testable. The denominator
describes the reference inventory, so include real queries, onboarding,
routine use, and unsupported neighboring problems before drawing conclusions.

### Check coverage against observed user requests

Export a UTF-8 JSONL file with one anonymized request per line. Give each
observation a unique `id` and group requests for the same goal and decisive
constraints under one `intent_id`. Label its workflow (`family`), related
product function (`capability`), `applicability` (`supported` or
`unsupported`), and mandatory `constraints` (an array). Use consistent
annotations across each group. Review and anonymize the export before import.
The import runs locally, and review sends the retained held-out request text
to the chosen judge.

```json
{"id":"q1","query":"Can I retrieve two saved objects from their IDs in one call?","intent_id":"batch-ids","family":"Object retrieval","capability":"Batch lookup","applicability":"supported","constraints":["Known IDs","Single request"]}
```

```bash
python cli.py visibility import-queries /path/to/anonymized-requests.jsonl \
  --product 'Example API' --source 'Support sample, November' --holdout-percent 30 \
  --out-dir results/visibility/query-import
python cli.py visibility generate --documents /path/to/saved-product-docs \
  --product 'Example API' --context docs --count 8 \
  --query-families results/visibility/query-import/query-families.json \
  --out results/visibility/observed-scenarios.json
python cli.py visibility review results/visibility/observed-scenarios.json \
  --intents results/visibility/query-import/holdout-intents.json \
  --model PROVIDER/REVIEWER_MODEL --judge PROVIDER/SECOND_MODEL \
  --out results/visibility/observed-coverage.json
```

The split hashes intent IDs within the supported and unsupported groups, so
request order has no effect and all observations for one intent stay together.
You need at least two supported intents, with at least one in each split.
When there are unsupported examples, the holdout includes at least one.
The percentage applies to intent groups and is rounded down before enforcing
these minima. Add `--split-by-family` to apply that policy within each
family. A family with at least two supported intents keeps at least one in
each split. A supported singleton stays in development, and each family
with unsupported observations contributes at least one to the holdout.
This can put the actual share above the requested percentage. Both
artifacts record `actual_holdout_percent` across distinct input intents.
This mode requires at least one family with two supported intents. Both
artifacts record the source, export digest, and flag when used.

### Freeze a reference across imports

```bash
dokimi visibility import-queries requests.jsonl --product demo --source synthetic \
  --holdout-percent 30 --out-dir v1 --write-manifest private/split.json
dokimi visibility import-queries next.jsonl --product demo --source synthetic \
  --out-dir v2 --reuse-manifest private/split.json --new-intents quarantine
```

A manifest-enabled import writes a private `split-manifest.json` into its
new output directory. `--write-manifest` also publishes an immutable copy at the
requested path. Use each revised manifest as the parent for the next revision.
Reordering preserves semantic identity. New intents are quarantined by
default, or can be placed in development or rejected with `--new-intents`.
Quarantined intents are in neither split and do not count toward
`actual_holdout_percent`.
Known intents retain their partition. Held-out intents also retain their
representative wording, which replay refuses under another intent ID.
Missing IDs are recorded without a replacement, even when replaying an
empty export. If no supported reference remains, the command writes the
manifest and family plan, omits the reference file and exits 3. Replay can
write an empty development plan. Generation refuses an empty plan. Changed
annotations, source, market or split settings require a new lineage. Use
distinct IDs for distinct events.

The manifest records both original and current weights and reports whether
the result is comparable to the baseline. With `--json`, the CLI reports the
revision and comparability in `summary.split`, and `data` matches the saved
family plan. For a fixed-weight series, start the lineage with
`--fixed-weights`. The generation plan continues to contain development
family names and counts only.

The generation plan contains only supported development family names and their
request counts. Generation takes the most frequent families up to the scenario
budget, divides the budget across them evenly and records the plan digest.
Keep the export and imported artifacts outside the product evidence. Freeze
the sample, intent labels, and generation settings before reviewing the
holdout. For a comparison, generate another bundle with the same evidence,
budget, and model and omit `--query-families`. Review both on the same holdout.

The held-out reference uses one request per intent (the lowest observation ID)
and weights it by the number of observations in that group. Compare distinct
intent coverage and frequency-weighted coverage. Use `missing_intents` to
choose which user problems need focused scenarios or executable tasks. The
reference measures coverage of annotated problems and constraints. Its one
request per intent does not test performance across all paraphrases.
If a judge call fails, the review saves completed verdicts and errors. Overall
coverage, weighted coverage and the list of missing intents are `null` until
all verdicts are available. The list of covered intents reflects completed
verdicts, and the family and capability breakdowns are omitted.

### Draft from individual development requests

Use a separate development sample when you want prompts to capture the
requirements of individual users. Prepare UTF-8 JSONL with unique, non-sensitive
IDs, anonymized requests, and optional binding `constraints`. Sample one row per
distinct problem and constraint set. Keep held-out intents and their paraphrases
out of this file, and keep the file outside the product evidence. The selected
model receives the development text.

```json
{"id":"dev-42","query":"Can I fetch two objects when I already know their IDs?","constraints":["One request"]}
```

```bash
python cli.py visibility generate --documents /path/to/saved-product-docs \
  --product 'Example API' --context graph --user-requests /path/to/development.jsonl \
  --out results/visibility/request-scenarios.json
```

The model first classifies each request against the collected evidence.
`supported` requires evidence for all binding requirements. `unsupported`
requires evidence of a conflict. `unknown` records missing or inconclusive
evidence. The bundle saves request IDs, reasons, the input digest and citations
for known decisions. A second call drafts scenarios for supported requests in
input order, up to `--count` (default 4). Each includes a positive prompt, a
control, and a usage draft. The bundle keeps all classifications and reports
how many supported requests were left undrafted when the cap is reached.
Use the independent reference and a separate judge to audit the prompts,
including whether each retained the original binding constraints.

### Repair weak negative controls

Run `visibility review` on the exact bundle to repair. Use the resulting
artifact to rewrite controls that a completed review marked invalid, including
when the two judges disagree on control validity. An errored verdict leaves the
control pending review. Older reviews without a bundle digest need to be run
again before repair. Pass `--discovery` with a matching `visibility run` artifact
from `--judge` to also repair controls where the target recommendation
satisfied all requirements. This can expose an alternative solution that the
original review missed.

```bash
python cli.py visibility repair-controls results/visibility/request-scenarios.json \
  --review results/visibility/request-review.json --model PROVIDER/REPAIR_MODEL \
  --out results/visibility/repaired-scenarios.json
```

Only the selected control text changes within each scenario. The discovery
prompt, usage draft, task link, and scenario ID are preserved. Review the
new bundle to confirm that each revised control changes one binding
requirement and makes the product unsuitable as stated.

Add `--judge PROVIDER/AUDITOR_MODEL` with a different model route to check
proposed replacements before applying them. The auditor compares each
proposal to the original question, cites a direct limitation, and assesses
whether an alternative satisfies every constraint. Dokimi checks that the
quote contains at least three whole words and occurs within the cited lines
in the saved evidence. A confirmed proposal requires a matching quote and a
blocked alternative. Rejected or uncertain
proposals keep the original control. The bundle saves each proposal,
verdict, changed requirement, alternative, and any verified quote under
`control_repair.audit`. The audit records a model's assessment of documented
routes. Run product probes separately to confirm execution behavior.

### Replay external reviews of standalone questions

Save the questions as JSON with this structure.

```json
{
  "schema_version": "visibility_questions.v1",
  "product": "demo",
  "locale": "en-US",
  "questions": [
    {"id": "q0", "text": "Who offers leak detection today?"}
  ]
}
```

A question can also have `evidence_ids` and `negative_control`. The optional
`evidence` array contains objects with `id`, `text`, and optional `source`
and `version`.
A question with no cited evidence has unknown grounding. A question with no
control has no control verdict. These reviews have no executable usage trials.

```bash
dokimi visibility review-sheet --questions questions.json --intents holdout-intents.json \
  --out reviewed.jsonl
dokimi visibility score --questions questions.json --intents holdout-intents.json \
  --decisions reviewed.jsonl --summary-only --out summary.json
```

Fill in each unsigned template with `reviewer` (an object with `kind` of
`human` or `model` and an `id`), `status`, and `intent_id`. A `matched`
decision requires a known intent ID. Use `eligible: false` when the match is
confirmed but does not qualify for coverage. External reviewers otherwise
confirm eligibility when submitting a match. Use `intent_id: null` for
`no_match`, `disputed`, or `error`. Submit one final decision per question.
To record a human override, preserve the original decisions separately and
attach their applicable original decision fingerprint as `supersedes_sha256`
to the human's replacement. The fingerprint identifies content. Reviewer
authorization remains the caller's responsibility.

The `goal-constraints/v1` rubric matches one primary goal, required output
and all decisive constraints. For example, “Who can find a leak?” omits the
timing in a reference for same-day leak detection. The
`external-confirmed/v1` policy counts supported, confirmed, eligible intent
IDs once. It divides their count and weight respectively by the supported
reference count and weight. The denominator describes the reference sample.

Fingerprints use SHA-256 over compact UTF-8 JSON with object keys sorted in
Unicode code point order, literal non-ASCII characters, standard JSON string
escaping and no whitespace between tokens. Use Python's
`json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))`
for the exact encoding, including finite numeric values. Whitespace inside
strings is preserved. The input ` { "z" : "café ☕", "a" : " x " } ` encodes
as `{"a":" x ","z":"café ☕"}` (without a newline) and hashes to
`acc08a147acd19da14f778243c1d0d99bfe40ed26c4b7ed234f2c37585bf366e`.
The question hash covers the version, product, locale, rubric and complete
question object. The evidence hash covers the cited records sorted by ID.
The reference hash covers the complete reference with intents sorted by ID
and excludes the run envelope, `dataset_sha256`, `holdout_percent`,
`actual_holdout_percent` and `split_by_family`. `dataset_sha256` describes
the raw imported corpus. Import statistics can change even when the
reference problems and weights stay fixed.

A complete score exits 0. Invalid or stale inputs exit 2. An incomplete
score exits 3 and preserves the counts. When every decision is present and
the only unresolved rows are disputes, the report gives confirmed lower
bounds. Missing decisions or errors withhold both rates. Any unresolved row
withholds actionable missing-intent lists. Use `--audit` to include
restricted inputs and IDs in the file written to `--out`. The default
aggregate and the `--json` output contain counts and rates without source
text, IDs or group breakdowns.

The Python entry points are `dokimi.visibility_score.decision_bindings`
and `dokimi.visibility_score.score_visibility`. They take decoded objects
and perform no I/O. The paired-scenario adapter
`dokimi.visibility_review.scenario_decisions` applies the existing
scenario eligibility criteria before they reach the same coverage arithmetic.

Use `review-questions` when a model should supply the assessments.

```bash
dokimi visibility review-questions questions.json --intents holdout-intents.json \
  --model PROVIDER/MODEL --out private/review.json --export-decisions private/reviewed.jsonl
```

The restricted review keeps realism, grounding, mapping and control
verdicts individually. A model match qualifies for coverage only when the
question is realistic, its cited evidence supports it, and any supplied control
is valid. A question without cited evidence has unknown grounding and cannot
count even when the model finds an intent. The summary counts all matches that
fail the eligibility rules in `ineligible_matches`. Use
`--judge PROVIDER/SECOND_MODEL` for independent agreement. Both verdicts and
the fields on which they disagree are saved.
The JSONL export can be passed directly to `visibility score`. A disputed review
with no provider or verdict errors exits 3.

### Preview and resume paid visibility reviews

Both `visibility review` and `visibility review-questions` support
`--dry-run`, `--max-calls`, `--max-usd`, `--checkpoint` and `--resume`.
Dry-run shows the planned and remaining calls, largest request in bytes,
token estimates and route pricing. A USD budget requires priced routes. Its
reservation uses a conservative prompt estimate and an output ceiling, and
settles against spend reported by the provider. An unknown settled charge stops a
currency-capped run. A call cap also works for unpriced routes. It counts
each request Dokimi issues. CLI backends manage their own internal requests.

The bounded path limits API responses to 800 output tokens and disables
automatic retries for requests Dokimi issues. Standalone `review-questions`
always uses this path. Paired `review` uses it with budget, checkpoint or
sampling options. Keep these options consistent when comparing reports,
since an unbounded paired review may retry or receive longer responses.

Use a new `--checkpoint` directory for the first invocation, then repeat
the same inputs and add `--resume`. Only one invocation can write outputs
using a given checkpoint at a time. The checkpoint binds the content,
rubric, model routes and sampling settings. Each prior attempt counts
against the call cap. On resume, a priced reservation from a failed or
interrupted attempt reduces the remaining USD budget while its actual
charge stays unknown.
Older checkpoints without saved estimates use the current list-price
reservation. Failed and interrupted attempts can be tried again when the
budget permits. Only valid verdicts are reused. The private checkpoint
keeps judge explanations for control repair after resume. These
explanations may quote sensitive inputs. The checkpoint fingerprints
intent IDs and omits the raw request and provider error records. To
recover explanations omitted by an older checkpoint, rerun the review
in a new directory. Use a different directory after inputs or settings
change.

With a second judge, `--judge-fraction` and `--judge-seed` select a
deterministic subset by seeded ranking of stable IDs, rounding the number
selected up. Reports give the total, selected, completed, disputed, failed
and pending pair counts. Agreement is measured on the selected subset.
If an older checkpoint selected an extra judge because of rounding,
start a new checkpoint with the corrected sample.

### Run discovery and usage trials

`visibility run` measures model recall without a repository. Add
`--target-repository` to include GitHub repository search. For standalone web
search, provide a Responses endpoint with `--web-route` and use `--target-url`
to record retrieval ranks for the product site. For training and
web Choice with product-owner answer keys, use the
[AI-Ready scorecard workflow](ai-ready-scorecards.md).

Add `--judge PROVIDER/MODEL` with a different model route from `--model`
to judge recommendation fit against the saved evidence. Both discovery and
control results keep their original recommendation ranks. Fit distinguishes
`full` coverage of the requirements, `partial` coverage or a conditional
workaround, `incompatible` recommendations, and `unknown` fit when the evidence
is insufficient. An answer without a target recommendation is `absent`
and costs no fit call. A failed fit call leaves the original answer available
with a fit error. Compare full-fit recommendations on discovery prompts and
controls, and audit the judge's stored explanations before interpreting borderline
cases.

Author a validated draft as an [executable task](contributing-terminal-bench-task.md)
in a content checkout. Set the scenario's `usage_task_id` to the task directory
name. Run an oracle and a plausible incorrect solution as separate
`visibility usage` trials against the same verifier. Confirm that the oracle
passes and the negative solution scores zero. Qualification compares the
shared task inputs, including the effective instruction, verifier and
environment. Keep these inputs as self-contained regular files in the task
directory. Rerun older usage artifacts to record the required fingerprints.

```bash
python cli.py visibility qualify --oracle results/visibility/oracle.json \
  --negative results/visibility/negative.json
```

Use `--phase` to record clean-install or preinstalled trials and `--arm` to
label each variation. For Docker Claude or a command with `{prompt_quoted}`,
`--instruction-addon` appends a treatment to the task prompt. A Docker verifier
can opt in with `visibility_stages = true` in its task metadata and write
`/logs/verifier/visibility-stage.txt`. A command harness writes the file into
its trial output directory. The accepted values are `install`, `import`,
`verify`, and `complete`. Stage names supplement the verifier score.

Use `visibility report` with the discovery artifact and one `--usage` per run.
It joins the measurements using scenario IDs.

For a same-trial measurement, add `--journey` to `visibility usage` with a
command harness. The task gives the agent a user request and access to a
tool search surface. Have the harness observe whether the target appeared
in search results and whether the agent called it. Write those two booleans
as `retrieved` and `used` in a `visibility_journey.v1` record named
`visibility-journey.json` in the trial output directory. Derive the fields
from the actual search and tool calls.
The task verifier checks the outcome independently. A missing or invalid
record is a trial error when the verifier passed. Scored failures, including
timeouts, still count as failed trials, and the report shows when retrieval
and use could not be observed. The command harness clears each trial’s
output directory before it runs.

Both the usage Markdown report and the joined report show target retrieval,
target use, success among trials that used the target, and the share of
scored trials that retrieved the target, used it, and passed.
An agent can use a tool it already knows without retrieving it. A trial
can also pass by choosing an alternative tool.
