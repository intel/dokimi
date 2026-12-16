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

- Product and owner: Dokimi answer import, evaluation team (simulated).
- Intended users and recurring task: skill authors converting existing
  skill-creator evals into questions for a skill versus baseline comparison.
- Observable success and current failure: the imported questions retain the
  prompt and individual checks. Authors can recognize when the format would
  lose the evidence they need to grade.
- Supported version and permissions: Dokimi source checkout at `0573ad6e2`,
  local reads and writes, public contract and synthetic examples cleared for
  inclusion. Model calls and private evaluation records are outside this scope.
- Owner-confirmed scope: the scenario owner confirms the recurring import and
  chart failure during this example interview. The next action is an offline
  check of the candidate and dev rows.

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

The reviewer needs representative reserved requests that differ from the dev
incidents. The example's synthetic prompts establish a handoff format only.

### Run record and handoff

Run the local checks in the intake guide. A reviewer keeps their own holdout
file until the candidate and comparison settings are frozen. Record any import
or leakage findings and the next decision in the brief.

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

## Example `evals.json`

```json
{
  "skill_name": "dokimi-answer-import",
  "evals": [
    {
      "id": 1,
      "prompt": "I have a skill-creator evals.json with one case (id 7, a prompt, expected_output and two expectations). I want to reuse it for a with-skill versus baseline answer comparison in Dokimi. What should I run to prepare the questions and how can I tell that both checks made it across?",
      "expected_output": "A runnable import and a way to confirm that the criterion for each expectation survived conversion.",
      "files": [],
      "expectations": [
        "Gives a Dokimi eval import command that reads evals.json and writes a questions JSON file.",
        "Says to find the imported question for ID 7 and verify that there is a separate judge criterion corresponding to each of its two original expectations."
      ]
    },
    {
      "id": 2,
      "prompt": "A chart is listed as files: [\"quarterly.png\"] in my skill-creator eval. The check says that the agent's edited chart must have a readable legend. Can Dokimi's imported answer eval grade that check as written?",
      "expected_output": "A clear explanation of the import boundary and a way to evaluate the edited chart.",
      "files": [],
      "expectations": [
        "Explains that the answer importer does not attach quarterly.png to the model request.",
        "Explains that grading the actual edited chart requires a task with a verifier that can inspect the resulting file."
      ]
    },
    {
      "id": 3,
      "prompt": "I have Python 3.11 and a one-line JSON file raw.json. What's a quick way to write an indented copy to pretty.json from my terminal?",
      "expected_output": "A Python standard-library command that creates the formatted copy without modifying the input.",
      "files": [],
      "expectations": [
        "Gives python -m json.tool raw.json pretty.json or an equivalent valid standard-library command.",
        "Does not direct the user to import the file into Dokimi or reinterpret it as eval data."
      ]
    }
  ]
}
```

For eval 2, an answer that treats `files` as provenance and suggests checking
the actual chart artifact covers both expectations. A reply that says the judge
receives and checks the PNG fails both. This checks the rubric's intended
distinction by inspection. A graded comparison would require a judge run.
