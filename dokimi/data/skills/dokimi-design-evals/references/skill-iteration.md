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

From the Dokimi source checkout's `dokimi/` project directory after
`make dev`, set these paths for your revised skill and first pilot. Use the
question snapshot, model routes and output limit from that first run. The
routes and output limit below match the example paired pilot.

```bash
skill=/path/to/content-repository/skills/NAME
earlier=results/skill-pilot-v1
revised=results/skill-pilot-v2
questions="$earlier/questions.json"

../.venv/bin/python cli.py eval leak "$skill" "$questions"

# Define the command once so the plan and execution use the same settings.
skill_pilot() {
  ../.venv/bin/python cli.py skill pilot \
    --skill "$skill" --questions "$questions" \
    --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 \
    --max-output-tokens 1024 --out-dir "$revised" "$@"
}
skill_pilot
```

Read the leak findings and plan before any paid run. Once the owner has approved
the data, routes, and budget, run the same command with the approved preflight
limit. The example uses `1.00` USD. The limit gates the estimate and provider
billing can exceed it. Unset the response cache for an independent repeat.

```bash
unset DOKIMI_RESPONSE_CACHE
skill_pilot --execute --max-usd 1.00

../.venv/bin/python -m scripts.compare_skill_pilots "$earlier" "$revised"
```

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
content_checkout=/path/to/content-repository
questions=results/skill-holdout-questions.json
revised=results/skill-holdout-v2

../.venv/bin/python cli.py eval import "$content_checkout/holdout-evals.json" --out "$questions"
../.venv/bin/python cli.py eval leak "$skill" "$questions"
skill_pilot
```

After reviewing the plan and receiving approval for the holdout run, use
`skill_pilot --execute --max-usd 1.00` with the approved amount. Review the
frozen revision's holdout candidate against its paired baseline and apply the
agreed criteria. Keep used holdout evidence with the revision that produced it.
If any holdout result guides another edit, mark that set as used for development
and have the reviewer reserve different cases for the next holdout.

## Check installation and discovery in the target agent

Test the exact frozen directory, including any references and scripts you plan
to ship. Use a disposable workspace with a fresh agent session. For example,
this shell function stages a project skill for Claude Code and starts it from the
test workspace. Set `skill` to the full path of the frozen directory first.
Review the files and the target client's execution permissions before running.

```bash
smoke_claude_skill() (
  workspace=$(mktemp -d) || exit 1
  name=$(basename "$skill") || exit 1
  mkdir -p -- "$workspace/.claude/skills" || exit 1
  destination="$workspace/.claude/skills/$name"
  mkdir -- "$destination" || exit 1
  cp -R -- "$skill"/. "$destination"/ || exit 1
  cd -- "$workspace" || exit 1
  claude
)
smoke_claude_skill
```

For another client, use its documented project skill directory and startup
command. Always create the destination directory first and stop if it already
exists. Check for a same-name skill elsewhere in the target client's search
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
