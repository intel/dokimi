<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Revise, compare, and hand off a skill

## Review the first development pilot

Read each important case in `pilot.md`. Use its case ID to find the prompt and
grading checks in `questions.json`, and the two answers, scorer details, and
errors in `reference-scored.arms.v1.json`. If the run stopped before scoring,
check `arms/arms.v1.json` and `arms/run.json`.

- For an expectation that passes only without the skill, read both answers.
  Look for a conflicting instruction, a wrong assumption about the user's
  environment, or specific advice that the skill made harder to follow.
- For an expectation that fails in both arms, check that it expresses a real
  requirement and that the prompt supplies enough information. If the
  requirement is clear and in scope, add the smallest verified instruction or
  reference that addresses the recurring need.
- For a disputed grade, read the expectation and both answers, then check the
  judge's reasons against the source of truth. Fix an ambiguous expectation
  with the owner. When prompts or checks change, rerun both revisions on the
  corrected development set before making a like-for-like comparison.
- For missing or truncated answers, diagnose the recorded error before
  rerunning. If a new output limit is needed, use it for both revisions.
- Keep passing controls and record the examples that improved. Confirm that
  useful behavior survives the next edit.

Save the earlier skill revision and the development run. Make one focused
change to the skill, record the cases it should affect, and check the edited
skill for copied answers or near-duplicate cases.

## Rerun and compare development pilots

From the target workspace, use the installed Dokimi CLI. Replace `WORKSPACE`
and `NAME`. Use the question snapshot, routes
and output limit from the earlier run. These routes match the author guide.

```bash
dokimi eval leak WORKSPACE/skills/NAME WORKSPACE/results/pilot/questions.json
dokimi skill pilot --skill WORKSPACE/skills/NAME --questions WORKSPACE/results/pilot/questions.json --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 --max-output-tokens 1024 --out-dir WORKSPACE/results/revised
```

Review leak findings and the plan. After approval of the data, models and
budget, repeat the pilot with `--execute --max-usd 1.00`, substituting the
approved limit. The limit gates the estimate. Billing can exceed it. For an
independent repeat, unset `DOKIMI_RESPONSE_CACHE` first.

The pilot comparison helper lives in the Dokimi source checkout. From that
checkout's `dokimi/` project directory, run
`python -m scripts.compare_skill_pilots WORKSPACE/results/pilot WORKSPACE/results/revised`
with absolute workspace paths.

Use the same skill name for both revisions. The comparison reads the saved
artifacts locally and prints Markdown. It checks
that both runs use the same case IDs, prompts, prompt styles and grading, and
compares recorded model routes and answer settings where available. Its check
numbers follow the order in `questions.json` and the tables in `pilot.md`.

Candidate gains and regressions are observed pass/fail changes between the
two skill arms. Read those alongside the two no-skill verdicts. If the
baseline's verdict also changed, inspect both pairs and repeat the matched runs
when the release decision depends on the result. Check for cache replay,
sampling variation, and judge disagreement. Read unresolved checks before
counting an improvement. A pilot can point to a useful edit without establishing
how often it will help future requests.

## Evaluate a frozen revision on fresh cases

Agree with the owner on release criteria, including which failures block
delivery and which controls must stay intact. Once development evidence
supports those criteria, freeze the skill revision, the checks, and the
model settings. Have the reviewer import their reserved cases separately,
review the import report, run the leak check and plan a fresh paired pilot.

```bash
dokimi eval import PRIVATE/holdout-evals.json --out PRIVATE/questions.json
dokimi eval leak WORKSPACE/skills/NAME PRIVATE/questions.json
```

Repeat the pilot plan with `--questions PRIVATE/questions.json` and
`--out-dir PRIVATE/holdout` inside the reviewer's private directory.
Request separate approval for this run before executing it. Review the
frozen revision's holdout candidate against its paired baseline and apply the
agreed criteria. Keep used holdout evidence with the revision that produced it.
If any holdout result guides another edit, mark that set as used for development
and have the reviewer reserve different cases for the next holdout.

## Check installation and discovery in the target agent

Test the exact frozen directory, including any references and scripts you plan
to ship. Use a disposable workspace and the client’s documented project skill
directory. For Claude Code, for example, copy only the reviewed skill
directory into `.claude/skills/NAME/` so that it contains `SKILL.md`.
Stop if the destination already exists. Check permissions and launch the
client from the workspace. Check for a same-name skill elsewhere in the target client's search
paths so you can attribute discovery to the staged revision.

1. Verify the client lists the expected skill name and description.
2. In a fresh session, send a realistic in-scope request without naming the
   skill. Inspect the client's trace or visible activation and verify that the
   expected skill was loaded. For a case that needs a bundled reference or
   script, confirm the agent could use it and verify the resulting output.
3. Start another session in the same workspace and send a real out-of-scope
   request. Verify from client evidence that the skill stayed unloaded and
   check that the ordinary result still meets its expectation. If the client
   exposes no activation evidence, record discovery as unverified.

## Give the owner the evidence and a decision

Share the exact candidate revision and supported environments, the development
and holdout case provenance, the recorded routes and settings, original paired
reports and artifacts the owner is authorized to see, and observed costs. List
the improvements, regressions and unresolved cases that matter to the owner,
plus the installation and discovery evidence. Ask the owner to record the
decision to ship, revise or defer, the reason against the agreed criteria, and
who owns the next action. A text-injection pilot supports claims about answers
under the measured conditions. Use the staged client's evidence for discovery
and a task verifier for claims about executed work.
