# Author a product skill from user work

Use an owner-authorized
workspace for `brief.md`, `skills/NAME/SKILL.md`, `scenarios.md` and `evals.json`.
Read any existing files first and continue from the recorded state. For new work,
create the brief below. Keep evidence notes, prompts, keys and run outputs outside
`skills/NAME/`, which is the directory the skill arm receives.

## Interview and find evidence

Start with what the owner has already provided. If the task or outcome is
unknown, ask **“What is one real task you want an agent to do better with this
product, and how would you tell it succeeded?”** Investigate the evidence you
can already read while the owner supplies missing context. Ask one focused
question at a time and choose the next question from the previous answer and
what you found.

| If you learn | Follow up on |
|---|---|
| The goal is broad | A recent request in the user's words, their starting input, and the smallest sign the answer worked |
| The owner describes a failure | What the agent said or did, what should have happened, and any version or environment needed to reproduce it |
| The answer depends on state or version | What the agent can observe to select the right branch, and when it should stop or ask |
| A nearby task crosses the skill boundary | What a good answer does with the tools, permissions and information the user actually has |
| Sources disagree or a claim is unsupported | Which release and environment apply, who can resolve the gap, and which advice depends on it |

Search the authorized checkout and linked sources for the task, named APIs,
exact error text, and the target version. Start with its README or docs index
and locate the supported instructions, examples, release notes and relevant
tests. Use authorized issue, PR or support search for actual requests and fixed
failures. Open promising hits and read the relevant section, test or change
before using a claim. Search results and filenames are leads. If a source is
unreachable, record the gap and ask for an approved excerpt or substitute when
it affects the outcome.

Use user requests and reported failures for phrasing and relevance. Verify
each behavior against primary evidence for the supported release, such as docs,
examples, tests, code or an owner-approved reproduction. Record what each
source establishes, its version or revision, and permissions for reading,
quoting, redistribution and model use where they apply. Keep sensitive material
in its authorized location and use approved substitutes in cases. Mark inferred
requests as hypotheses, compare source scope when claims conflict, and record
what the owner confirms. Leave unsupported instructions and checks out of the
candidate and record the resulting gap.

## Keep a brief that another session can resume

Use these headings in `brief.md` and fill them as you work. You can start with
the [worked brief](product-skill-example.md#example-briefmd-excerpt) and replace
its example values. Keep the field labels when editing an existing brief.

- **Scope and confirmation** records the product and owner, intended users and
  recurring task, observable success and failure, supported versions and
  prerequisites, limits, permissions, and what would justify releasing the
  skill. Include the owner-confirmed scope and date, current state and next
  question.
- **Source register** links evidence to the particular claims it supports.

  | Source ID | Owner or authority | Link or path and section | Version, commit, or date | Supported claim | Allowed use or unresolved conflict |
  |---|---|---|---|---|---|

- **Needs and evaluation** records the coverage, reviewer and gaps. Use stable
  source and need IDs. Write `S1, S2 / Recovery` for two sources supporting
  the Recovery section. Put the case ID in the scenario cell as `eval 1`, for
  example. Mark the split and role as `dev`, `dev / boundary`,
  `dev / negative control`, or `holdout` as applicable.

  | Need ID and priority | Task and observable outcome | Source IDs and skill section | Scenario and eval ID | Dev or holdout, plus control if applicable | Independent success checks | Gap or result |
  |---|---|---|---|---|---|---|

- **Open decisions** records unresolved or conflicting evidence, its effect on
  the draft, and who can resolve it.
- **Run record and handoff** records the candidate revision, commands and outputs
  of checks, the holdout custodian and freeze point, and what the owner should
  decide next.

Summarize the priorities, supported scope, draft scenarios and gaps for the
owner to confirm or correct. Distinguish draft from confirmed needs in the
brief. When pausing, write the current state, the next question or action and
any sources you still need to inspect. On resumption, read the brief and
artifacts first, update affected claims from new evidence, and continue from the
open decision. Avoid repeating resolved interview questions.

## Draft the skill and cases

Write `skills/NAME/SKILL.md` with a matching `name` and a description that
names the real request and when to use the skill. Give the agent the supported
workflow, prerequisites, observable branch conditions, success checks, recovery
and escalation. Cite the relevant version or source when it affects advice.
Make the body self-contained for injection and include only material approved
for distribution. Generalize at the level of the product behavior. Keep case
wording, keys and identifying incidents in the evidence or eval workspace.

For each priority need, draft a case from inspected evidence. Use the voice
and context of the real request, with authorized inputs, observable symptoms,
and a clear deliverable. Preserve meaningful ambiguity when the right answer is
to ask or check a prerequisite. Avoid phrasing that hands the answer to the
model. Start with the common workflow, an applicable version boundary or
failure branch, and a nearby request where injecting the skill should add no
benefit. In the negative control, check that the model answers the real request
without steering it into the product workflow. This tests answer quality under
injection. Use the exported set with `baseline` and `skill:` arms. The
skill-creator importer assigns the skill name to every question's
`expected_skill`, including these controls. Omit these controls from
`skill-catalog:` runs and use a separately labeled routing set that marks
requests where no skill should load.

Write the expected output as a short description of a usable answer. Write
each expectation as a single observable property grounded in a source or
independent observation. Accept equivalent valid answers. To catch a known
failure, include a check for the concrete wrong advice or missing safeguard.
Read the checks against a known good answer and a plausible wrong answer before
review. Ask the owner or reviewer to confirm that the task is representative,
answerable and scoped, and that the checks discriminate the intended mistake.
Link each case to its need and source in `brief.md`.

Put the approved dev cases and controls in `scenarios.md`. Use one JSON object
per fence. Open it at the top level with unindented, lowercase
`` ```json eval ``. Close it with at least three backticks and up to three
leading spaces, as in the [worked scenario notes](product-skill-example.md#example-scenariosmd).
Give each case a stable, unique integer `id`, a nonblank `prompt` and
`expected_output`, and a nonempty list of nonblank `expectations`. Add a `files`
list of nonblank paths if you need to record input provenance. The export
defaults it to `[]`. Use prose outside the fences for source notes and review
decisions. The answer importer records `files` as metadata. Put all necessary
inputs directly in the prompt. If success depends on running commands, making
changes or producing artifacts, write an executable task with a verifier.

### Reserve holdout before tuning

Have the owner or an independent reviewer choose separate source requests for
the same priority needs before dev feedback informs the skill. Give them the
scope, evidence permissions and expected coverage. They can use this case
recipe in a separate session to draft and export their own `evals.json` with
distinct IDs. Reserve whole incidents or scenarios when splitting source work,
so a paraphrase of a dev case cannot count as a fresh scenario. Keep held-out
sources, prompts and checks accessible to the reviewer only. In `brief.md`,
record the reserved need coverage, case IDs if safe, and the reviewer, without
revealing specifics that could guide the skill. If nobody can hold the set
independently, record the gap and treat all visible cases as dev.

## Connect each prompt to a verified need

For each source, record what you inspected, its version, the specific claim
and allowed uses. Keep raw tickets in their original system. For example,
replace a customer identifier with a synthetic value and retain the state
that made the operation fail. Ask the owner to verify that the substitution
preserves the decision. Permission to read a ticket does not imply permission
to send it to a model or publish it.

Trace one row through the brief before expanding coverage. For example,
source S1 documents a retry rule, need N1 calls for recovering after a timeout,
and dev case 1 asks for help after an interrupted request. Put only the
observable situation in the prompt. Keep the required retry behavior in the
checks and the supporting citation in the brief. Give the reviewer a separate
incident to test the same rule. If the supported version changes, revisit
all needs linked to S1 and rerun their cases.

## Check and hand off

From the Dokimi project directory in a source checkout, use the Dokimi Python
environment and substitute the actual `WORKSPACE` path and skill `NAME`. Use the
bundled [offline exporter](../scripts/export_answer_cases.py)
to collect reviewed cases into skill-creator `evals.json`.

`python data/skills/dokimi-design-evals/scripts/export_answer_cases.py WORKSPACE/scenarios.md --skill-name NAME --out WORKSPACE/evals.json`

The exporter reads UTF-8 notes and a nonblank skill name. It requires at least
one complete case fence. It reports misplaced or malformed case fences,
invalid JSON, duplicate JSON keys, unknown case fields, invalid field values,
and duplicate IDs or prompts with exit code 2.
Unreadable input, invalid UTF-8 and output errors also exit 2 and name the path.
It compares prompts after folding case and collapsing whitespace. On success
it prints the case count and destination. The exporter refuses an existing
destination and requires its parent directory to exist. If the workspace already
contains an empty starter `evals.json`, export to
`WORKSPACE/evals.reviewed.json`, inspect it and replace the placeholder with
the reviewed export. Use the same fresh-path workflow for later revisions.

The reviewer can export from private notes to a private destination and pass
`--against WORKSPACE/evals.json`. The dev set must contain the same `skill_name`
and a nonempty `evals` list with unique integer IDs and nonblank, distinct
prompts. The exporter reports any shared ID or normalized prompt before writing
the held-out file. Once the candidate and dev set are frozen, have the
reviewer repeat the export to a fresh private path against the final dev
file. Replace overlapping cases before the holdout run. Review scenario
independence, answerability and the quality of the expectations by hand.

```bash
python cli.py skill check --root WORKSPACE NAME --strict
python cli.py eval import WORKSPACE/evals.json --format skill-creator-evals --out WORKSPACE/questions.json
python cli.py eval leak WORKSPACE/skills/NAME WORKSPACE/questions.json
```

Check the import report for skipped rows. Compare the questions, IDs and judge
criteria with the reviewed cases. Inspect leak findings and manually check
short criteria, paraphrased keys and near-duplicate scenarios. Fix the draft or
record why an overlap is intrinsic to the workflow. Once the candidate and
comparison setup are frozen, the reviewer imports their reserved file to a
separate questions path and inspects it for leakage. Keep the set
private through the evaluation. If holdout feedback is used for an edit,
reserve fresh scenarios for the next confirmation.

Deliver the draft skill, completed brief, reviewed scenario notes, exported dev
cases, imported questions and check findings, with the unresolved needs and
holdout status. The [worked product skill example](product-skill-example.md)
shows what those files contain. For a subsequent run, compare the same answer
model and questions in `baseline` and `skill:` arms and score saved answers against the
imported checks. Apply the owner's data and budget permissions before model
calls. The offline checks establish the input handoff. A paired run supplies
the evidence about answer improvement.

Use the [iteration and delivery guide](skill-iteration.md) to interpret the
paired evidence, compare revisions and check discovery in the target agent.
