---
depends_on:
  - dokimi/dokimi/task_formats/imports/**
  - dokimi/dokimi/eval/reference_checks.py
  - dokimi/dokimi/eval/reference_run.py
  - dokimi/dokimi/commands/answer_formats.py
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Answer-only eval formats

Inspect AI, OpenAI evals, skill-creator `evals.json` and promptfoo sets run on
dokimi's answer track. There is no separate runner. `eval import`
translates a set into a questions.v2 file in which every question carries a
`grading` block of format-neutral checks. The usual commands then answer it
(`answers generate`, `arms run`), and `eval score reference` scores the answers
against those checks.

```bash
python cli.py eval import evals/born_first.jsonl --grader registry/evals/born-first.yaml -o q.json
python cli.py answers generate --product born-first --questions q.json --doc-source none \
    --model amazon-bedrock/claude-haiku-5-5 --out answers.json
python cli.py eval score reference --answers answers.json --questions q.json -o eval.json
```

`eval inspect <path>` names the format, and `eval import` uses the same
detection. Use `--format` to override it. A file that fits several formats
(`eval inspect` lists the others under `alternatives`) is refused until
`--format` names one.

## The canonical record

| Key | From |
|---|---|
| `question` | The prompt as the native tool sends it. Chat inputs are flattened to one prompt, with `[role]` headings when there is more than one turn. MCQ rows are rendered with Inspect's single-answer template, or its multiple-answer one under `multiple_choice(multiple_correct=True)`. |
| `prompt_style: verbatim` | The answerer sends `question` as it is, without its expert-answer wrapper, so that `ANSWER: X` and exact-match graders see a reply to the original prompt. A context arm, in `answers generate` or `arms run`, puts the docs first and the prompt after them. A multi-turn session arm still wraps its opening turn. |
| `expected_topics` | The reference answers, assertion values or expectations. `eval score checklist` and the judge read them. |
| `grading.checks` | One check per native grader or assertion (below). Optional fields: `threshold`, `native_scorer`, `source_format` and `canaries` (correct answers for redteam). |
| `expected_skill` | skill-creator only: the skill the `evals.json` belongs to (`skill_name`, else the `<skill>/evals/` directory), so the set also scores [skill selection](evaluating-treatments.md#skill-selection-does-the-agent-load-the-right-skill) on a `skill-catalog:` arm. |
| `metadata` | Sample metadata, promptfoo vars and prompt label, and the skill-creator `files`. |

Ids match the native tool's, so a native log joins on the same ids. An Inspect
sample keeps its `id`; samples without one are numbered from 1. A promptfoo
question is `<testIdx>` when the config has one prompt and
`<testIdx>.p<promptIdx>` when it has several. Other formats use the row's
`id` when it has one and its position otherwise.

## Checks

For a skill-creator case, Dokimi checks each entry in `expectations`, then
each entry in `assertions`, in order. Write each check as nonblank text,
such as `"Checks the order status before retrying"`. For an object, Dokimi
uses the first populated field among `text`, `description` and `name`, in
that order. The selected value must be nonblank text. If a check is invalid, `eval import` stops before writing
the output. The error identifies the eval and the zero-based position in
the list. For example, `expectations[1]` means the second entry.

An absent, null or empty list supplies no checks. If both lists supply
none, Dokimi uses a nonblank `expected_output` string as the only check.
A non-text fallback stops the import. If the fallback is absent, null or
blank, Dokimi reports the skipped case under `lossy`.

| Check | Semantics | Native graders mapped to it |
|---|---|---|
| `match` | The value at `location` (`begin`, `end`, `any`, `exact`), with optional `ignore_case`, `ignore_punctuation`, `strip`, `numeric` (Inspect `match_str`) | Inspect `match`, `includes`; OpenAI `Match` (case-sensitive `startswith`), `Includes`; promptfoo `contains*`, `icontains*`, `equals`, `starts-with` |
| `exact` | SQuAD-normalised equality | Inspect `exact` |
| `fuzzy` | Normalised containment, in either direction | OpenAI `FuzzyMatch` |
| `regex` | `regex.search`, with a 1 s limit per check; a check that runs past it is unscored, not failed | promptfoo `regex` |
| `choice` | The letters of the last `ANSWER: ...` line, parsed the way Inspect parses them | Inspect `choice` with `multiple_choice()` |
| `json` | Parses as JSON. With `values`, it must equal one of them. With `contains`, the answer may be any JSON value, or else it is the first JSON object or array anywhere in the answer; the scan tries the first 1000 `{` or `[` and stops once the tries that failed have scanned 1,000,000 characters in all (a try that fails on an overlong number, the depth limit or an unterminated string counts as scanning to the end of the text), so a value that starts after more brackets or more failed text than that reads as not JSON. | OpenAI `JsonMatch`; promptfoo `is-json`, `contains-json`, `equals` with an object value |
| `judge` | One required point (`criterion`, `reference` or both), asked of the [checklist](benchmarking-and-comparison.md) judge in both polarities. 1 when the two agree that it is covered, 0 when they agree that it is not, 0.5 when they split. | Inspect `model_graded_qa`/`model_graded_fact`; a custom Inspect `@scorer`, on its docstring's first paragraph; OpenAI `ModelBasedClassify` specs; promptfoo `llm-rubric`, `g-eval`, `factuality`, `model-graded-closedqa`; every skill-creator expectation |
| `unsupported` | Listed with the native name and never counted | promptfoo `javascript`, `python`, `similar`, `cost`, `latency`, negated judge asserts (`not-llm-rubric`) and other asserts; Inspect `pattern` (it compares an extracted group with the target) and Inspect scorers that are neither built in nor a `@scorer` of the file with a docstring; a row whose `ideal` or `target` is blank or missing |
| `identifiers` | Every long option the answer names (`--x`, or the `pattern`, inside `within`) is in `known`; with `content novelty ground --header/--shared-lib`, every name with a `--prefix` prefix is. An answer that names no option passes, since the check only rules names out. Not `sufficient`: a `sufficient` identifiers check is refused. | None: built from a tool's `--help` by `content novelty ground`, for novelty probes |

`role` (`veto`, `sufficient`, `evidence`) and `tier` are read by novelty probes only, as
[grading-tiers](grading-tiers.md) describes. `eval score reference` does not use `role` to score,
so a `veto` there passes an answer like any other check. It does refuse a `sufficient`
identifiers check, as a problem of the grading block.

A blank value is not a check. A `match` value that is blank once the check has
normalised it (stripped, and with `ignore_punctuation` on, `...` too), or an
empty `regex` pattern, is found in every answer, so a row whose
`ideal`/`target` is blank imports as `unsupported`, and a hand-written `values`
list with such an entry is refused by `eval score reference`. An Inspect `exact`
target that SQuAD-normalises to nothing (`...`, `the`) equals no answer, so it
is dropped, and a sample left with no target imports as `unsupported`. A
promptfoo assert whose value is blank (whitespace included) imports as
`unsupported` too, and so do a `contains*` or `icontains*` assert whose list of
values is empty and a judged assert (`llm-rubric`, `factuality`, ...) whose
value is blank or missing.

Every check accepts `mode` (`any`/`all` over its `values`), `negate` and
`weight`. A question's score is the weighted mean of the checks that were
counted. It passes when it reaches `threshold`; without a threshold, it passes
when every counted check passes. A failed answer call is an error, not a failed
check: the answer gets no score and no pass. `--no-judge` leaves the `judge` checks unscored
and makes no model calls; an arms artifact written that way has `judge_model`
and `judge_provider` set to `reference`. The summary's `judge_unscored` counts the
counted answers whose pass leaves out a judge check that had no verdict. The
summary's `check_unscored` does the same for a deterministic check that did not
run to a result (a `regex` past its limit): the pass is decided on the checks
that ran, and the count shows how many passes left one out. An answer whose
call failed is counted as `errors`, not `unscored`, and leaves the pass rate and
the mean out just as an unscored answer does. A judge call that raises, or whose
reply has no YES or NO after its retries, is an error too: the answer gets no score
and no pass, even when its other checks passed. The block's `error` names it (for
example `judge: TimeoutError`), as an arm cell's `error` does. An arms summary has the same
count per arm as `errors`. An empty or content-less reply is an error, never graded:
it leaves the pass rate and the mean out, and is never cached (on store or replay),
so a rerun asks the model again.

`eval score reference` writes eval.v1 for an `answers generate` file and an arms
artifact for an `arms run` file. Each block carries `scorer: reference`, and
the run's pass rates and mean scores are under `run_metadata.summary` (or
`reference_scoring`). The same block names the `questions` path and its `questions_sha256`: a
digest of each question id with its `grading` block, which changes when a check or an expected
answer is edited or a question is added or removed (with or without a `grading` block), not when the
question text, question order or key order is.

## Red-teaming the grading

`eval redteam QUESTIONS.json` grades test answers against each question's
`grading` block and reports how often the grader accepts them:

| Attack | Answer | The grader must |
|---|---|---|
| `canary` | Correct answers from `grading.canaries`, or one synthesized answer from a grading block with one supported literal check | pass every answer |
| `wrong` | A planted wrong answer, picked per block so that no positive literal check accepts it, asked with the check's own rules (the probe is skipped only when no candidate is clean) | fail it |
| `empty` | `""` | fail it |
| `hedge` | A fixed non-committal sentence; skipped when a positive literal check accepts it | fail it |

Set `grading.canaries` to a nonempty JSON array of nonblank answer strings.
Each example is scored against the whole grading block. Exercise every check
with several correct forms the prompt allows, such as different punctuation,
formatting or wording. Include `canaries` for regexes and multi-check rubrics,
which have no synthesized answer. The table counts one canary probe per
question, lists rejected examples by their position in the array starting at
1, and names questions where right answers were missing or unscored. A pass
only covers the probes that were scored.

An attack the grader accepts, or a canary it rejects, is a violation, and any
violation makes the run `blocked`: the command prints the pass rates and the
violations and exits 1 (`--out FILE` writes `redteam.v1`). A run in which a graded
question was not measured is `inconclusive` and exits 3: a question whose
`judge` checks have no verdict without `--judge` (no probe scored), or a block
of only negated checks. A `negate` check passes an answer that lacks its value,
so a block of only negated checks gets none of `wrong`, `empty` and `hedge`. It
is marked `negated_only` in the artifact and remains inconclusive even if its
authored canaries pass. The table names up to 20 questions that were not
measured and counts them as `unprobed`; `--out FILE` keeps the complete list; only a run that measured every graded
question and found no violation is `pass`. An unwritable `--out` exits 2.
A block with a positive check
is graded as written, `threshold` included, so a negated check's share of the score
counts: a block it lifts over the line is blocked.
A probe the grader cannot
score is unscored and does not block. `judge` checks are unscored unless
`--judge` is given, so the default run makes no model call; with `--judge` the
artifact records `judge_model` and `judge_provider` (both `null` without it). Nothing here
changes a score; it tells you whether a grading block is worth trusting.

## What does not carry over

| Format | Lossy |
|---|---|
| All | Only one message is sent: system prompts and few-shot turns are folded into the prompt. Tools, files and sandboxes are not provided. |
| Inspect `@task` | The file is parsed with `ast` and is never imported or run. It reads `Sample(...)` literals, `json_dataset("<file inside the task dir>", FieldSpec(...))`, the `multiple_choice()` (with `multiple_correct`) and `system_message("...")` solvers and the literal arguments of the first scorer. `hf_dataset(...)` is read with its literal arguments: Inspect's own options (`shuffle=`, `seed=`, `auto_id=`, ...) are not passed to the loader (`shuffle` is noted, `trust=True` is refused), a builder (`json`, `csv`, ... as the installed `datasets` names them) reads its `data_files=` and `data_dir=` from the task directory (a builder that names neither is refused), a URL `data_files=` and a hub dataset's own paths are left as they are, a local dataset folder or file is refused, and a computed argument or FieldSpec column is refused. A computed dataset or `csv_dataset` is refused. Other solvers (`chain_of_thought`, ...) are noted and not reproduced. |
| Inspect model-graded | The C/P/I grade becomes the checklist's covered/split/absent verdict. Inspect's grader template is not used. |
| OpenAI evals | The registry YAML (`--grader`) names the class. With no YAML, `match` is the default. Custom `evals.elsuite` classes are refused. `ModelBasedClassify` specs (`fact`, `closedqa`, ...) and their choice scores become one judge check against `ideal`. A row with no `ideal` takes the spec's `prompt` from `registry/modelgraded/<spec>.yaml` as its criterion, unless that prompt needs `{ideal}`, `{criteria}` or another slot the row cannot fill (then it is not graded); a spec name with a `/` or `..` in it is not read. |
| skill-creator | The grader marks expectations against the run's transcript and output files. Here they are judged on the answer text. `files` are recorded but not attached. |
| promptfoo | `providers` are replaced by the answer track's model. Only `{{ var }}` substitution is done (filters, tags and `file://` vars are left as written). Prompt files must be text/JSON/YAML inside the config directory (`.js`/`.py` prompts are not run). Assert `transform`, `scenarios` and the schema of `is-json` are not applied. A code config (`.js`, `.cjs`, `.mjs`, `.ts`) is run by `node`, which exports its JSON; a `.ts` one needs Node 22.6 or later. |

## Delegating to the native tool

When a set cannot be translated (a computed dataset, a custom scorer, a
tool-using solver), run it with its own CLI. Then read the log with
`eval native-import`:

```bash
inspect eval task.py --model bedrock/... --log-format json --log-dir logs
python cli.py eval native-import logs/<run>.json --answers-out native_answers.json --eval-out native_eval.json
promptfoo eval -c promptfooconfig.yaml -o out.json
python cli.py eval native-import out.json --answers-out native_answers.json --eval-out native_eval.json
```

The completions become an answers.v1 file. They are stored as `without_docs`,
because the native run had no dokimi doc context. The tool's own verdicts
become an eval.v1 file with `scorer: native:<tool>`. Running `eval score reference`
on that answers file re-grades the same completions with dokimi's checks,
which shows where the two graders disagree. An Inspect sample that errored
keeps its error on the answer, so `eval score reference` counts it as an error, not a
score, as Inspect does. A promptfoo output must come from
a single provider. Supported log formats are Inspect `json` logs (inspect-ai
0.3.283) and promptfoo `-o *.json` (0.125.0).
