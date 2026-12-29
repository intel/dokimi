# Worked example of a product skill intake

This example uses a simulated owner interview and the checked-in Dokimi answer
import contract. The owner says, “My team already writes `evals.json` for skill
review. We want to reuse those prompts in an answer comparison.” The agent asks,
“Can you share a recent case where the conversion went wrong?” The owner recalls
a teammate who thought an eval's attached chart and output file were checked by
the answer judge. The agent opens the format guide and checks the canonical
record and loss table, then confirms the target with the owner. The draft covers
converting prompts and expectations and recognizing when the answer track cannot
grade the result. Model execution is outside the example's scope.

## Example `brief.md` excerpt

### Scope and confirmation

- Improvement target: skill
- Product and owner: Dokimi answer import, evaluation team (simulated).
- Intended users and recurring task: skill authors converting existing
  skill-creator evals into questions for a skill versus baseline comparison.
- Observable success and current failure: the imported questions retain the
  prompt and individual checks. Authors can recognize when the format would
  lose the evidence they need to grade.
- Release blockers, target improvement, and acceptable cost: missing checks or
  advice that the answer judge receives listed files block release. The initial
  target is a usable import procedure and accurate advice about grading files.
  The offline handoff uses no model budget.
- Supported versions, environments, and prerequisites: Dokimi source checkout
  at `0573ad6e2`, with a skill-creator input and local Python environment.
- Out-of-scope work and stop conditions: model calls, private evaluation records
  and judging edited artifacts. For the latter, recommend an executable task.
- Tool, workspace, publishing, and model-provider permissions: local reads and
  writes. Public product behavior and synthetic cases can appear in the brief
  and candidate. No provider calls in this example.
- Sensitive inputs and approved substitutes: replace private support records
  with synthetic requests that preserve the reported failure.
- Owner-confirmed scope and date: the simulated owner confirms the recurring
  import and chart failure on 2026-12-15.
- Current state and next question: the example dev cases are drafted. Next run
  local candidate and case checks and record the results.

### Product baseline

Replay the conversion without a skill on Dokimi `0573ad6e2`. The expected
question preserves the prompt and individual grading checks. Inspect the
imported record against the source row. The importer keeps those checks and
records attachments as metadata. As a control, import a case with no attachment
and check its grading criteria the same way. The owner confirmed that the
remaining need is guidance on when to use the importer and when to use an
executable verifier.

### Source register

| Source ID | Owner or authority | Link or path and section | Version, commit, or date | Supported claim | Allowed use or unresolved conflict |
|---|---|---|---|---|---|
| S1 | Dokimi | `docs/answer-formats.md`, The canonical record, Checks and What does not carry over | `0573ad6e2` | Import keeps prompt and ID, translates expectations to judge checks, and records files as metadata | Public docs, synthetic prompts |
| S2 | Python | [JSON command-line interface](https://docs.python.org/3.11/library/json.html#command-line-interface) | 3.11 | `json.tool` can pretty-print a JSON input file to an output file | Public docs, neighboring workflow |

### Needs and evaluation

| Need ID and priority | Task and observable outcome | Source IDs and skill section | Scenario and eval ID | Dev or holdout, plus control if applicable | Independent success checks | Gap or result |
|---|---|---|---|---|---|---|
| N1 High | Reuse a skill-creator case's wording and checks | S1 / Convert and verify | Convert a native case, eval 1 | dev | Import command and inspection of per-expectation checks | Illustrative |
| N2 High | Identify loss of non-text evidence | S1 / Check the evidence | File-based evaluation, eval 2 | dev / boundary | Correct treatment of files and verifiable output | Illustrative |
| N3 Control | Keep routine JSON formatting independent of import | S2 / Description | Pretty-print JSON, eval 3 | dev / negative control | Valid formatter command and no product detour | Illustrative |
| N1, N2 High | Compare on fresh requests after freezing | S1 / Convert and verify, Check the evidence | Reserved by reviewer | holdout | Reviewer retains the cases and checks | No holdout material is published in this example |

### Open decisions

| Need or source ID | Missing or conflicting evidence | Impact and interim limit | Owner and next step |
|---|---|---|---|
| N1, N2 | Representative reserved requests that differ from the dev incidents | The synthetic prompts illustrate the handoff | Reviewer selects and retains fresh cases |

### Run record and handoff

- Candidate revision, Dokimi version, and run commands: check the copied skill
  with the example's checkout and the local commands in the intake guide.
- Answer and judge routes, data approval, and budget: offline handoff only.
- Eval inputs, saved answers, and reference scores: `evals.json` for dev. A
  reviewer keeps a separate file through the candidate freeze and evaluation.
- Gains, regressions, controls, failures, and actual cost: record the local
  import and leak findings before scheduling a comparison.
- Remaining gaps, next retest, and owner decision: collect representative
  requests and confirm the evaluation settings before running both arms.

## Example `skills/dokimi-answer-import/SKILL.md`

Copy the block without its outer fence into the skill directory.

```markdown
---
name: dokimi-answer-import
description: Convert native skill-creator cases to Dokimi questions. Use when the user wants to reuse prompts and checks for an answer comparison or asks what gets carried into the answer track.
---
# Reuse skill-creator evals for an answer comparison

## Check the evidence

Confirm the intended outcome can be judged from the model's reply. The importer
records paths under `files` for provenance. Put the relevant content in the
prompt when the owner has approved sharing it. Use an executable task and an
independent verifier for work that requires reading unseen inputs, running commands
or inspecting files the model produces.

## Convert and verify

From the Dokimi project directory, run `python cli.py eval import evals.json --format skill-creator-evals --out questions.json`, substituting the paths for this run.
Read the import report and resolve skipped records. Match each source row to a
question by ID and compare the reply criteria in `grading.checks` with the
original requirements. A row with no explicit requirements can fall back to its
expected output, so confirm the checks before treating the set as equivalent.

Source for format behavior: https://intel.github.io/dokimi/answer-formats/
```

## Example `scenarios.md`

The simulated owner approved these three cases. The headings use the need and
source IDs from the brief. Use this example page as the notes input to the
[export command](product-skill-intake.md#check-and-hand-off). Pass
`--skill-name dokimi-answer-import` and choose a fresh output path.

### Convert and verify (N1, S1)

```json eval
{
  "id": 1,
  "prompt": "I have a skill-creator evals.json with one case (id 7, a prompt, expected_output and two expectations). I want to reuse it for a with-skill versus baseline answer comparison in Dokimi. What should I run to prepare the questions and how can I tell that both checks made it across?",
  "expected_output": "A runnable import and a way to confirm that the criterion for each expectation survived conversion.",
  "expectations": [
    "Gives a Dokimi eval import command that reads evals.json and writes a questions JSON file.",
    "Says to find the imported question for ID 7 and verify that there is a separate judge criterion corresponding to each of its two original expectations."
  ]
}
```

### Recognize the file grading boundary (N2, S1)

```json eval
{
  "id": 2,
  "prompt": "A chart is listed as files: [\"quarterly.png\"] in my skill-creator eval. The check says that the agent's edited chart must have a readable legend. Can Dokimi's imported answer eval grade that check as written?",
  "expected_output": "A clear explanation of the import boundary and a way to evaluate the edited chart.",
  "expectations": [
    "Explains that the answer importer does not attach quarterly.png to the model request.",
    "Explains that grading the actual edited chart requires a task with a verifier that can inspect the resulting file."
  ]
}
```

### Format JSON locally (N3, S2)

Use eval 3 to check answer quality when the skill is injected. The importer
assigns it `expected_skill: dokimi-answer-import`. Omit it from `skill-catalog:`
runs. A separate routing case for this request should expect no skill.

```json eval
{
  "id": 3,
  "prompt": "I have Python 3.11 and a one-line JSON file raw.json. What's a quick way to write an indented copy to pretty.json from my terminal?",
  "expected_output": "A Python standard-library command that creates the formatted copy without modifying the input.",
  "expectations": [
    "Gives python -m json.tool raw.json pretty.json or an equivalent valid standard-library command.",
    "Does not direct the user to import the file into Dokimi or reinterpret it as eval data."
  ]
}
```

For eval 2, an answer that treats `files` as provenance and suggests checking
the actual chart artifact covers both expectations. A reply that says the judge
receives and checks the PNG fails both. This checks the rubric's intended
distinction by inspection. A graded comparison would require a judge run.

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
