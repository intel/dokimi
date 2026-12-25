<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Author and measure {{skill_name}}

Work from this directory with the installed `dokimi` command. Read `brief.md` first. Keep the interview, evidence notes, eval prompts, answer keys, and run artifacts outside `skills/{{skill_name}}/`. That directory is the treatment.

If you have a Dokimi source checkout, the product skill intake in `data/skills/dokimi-design-evals/references/product-skill-intake.md` covers source discovery, review and export from scenario notes. Follow `docs/start/create-skill.md` for a worked example.

Use `dokimi skill status {{skill_name}} --root . --json` to resume. Read the stage, blockers and next step even on exit 0. Verify any recorded confirmation and saved run against the owner’s decision and the revision under review.

## Interview the product owner

To collect the initial answers through the CLI from this directory, run `dokimi skill create {{skill_name}} --resume-from brief.md --json`. Ask `data.question` and repeat the command with `--answer-for` followed by the exact `data.field` as one argument. Pipe one sanitized line on stdin and close it. The response gives the next question. If the field has changed, refresh the current question without submitting another answer. When `data.remaining` is zero, follow `data.agent_prompt` and review the evidence with the owner.

If the brief is empty, start by asking **“What is one real task you want an agent to do better with this product, and how would you tell it succeeded?”** Ask one focused follow-up at a time. Reuse what the owner already shared and inspect the sources they authorize before asking them to repeat details.

1. **Task and outcome.** If the answer is broad, ask for a recent example and the cheapest observable sign of success. Ask who does the work, what inputs they have, and what a usable answer or artifact looks like. If they describe a recurring mistake, ask what the agent did and what should have happened.
2. **Scope and limits.** Ask which product versions, environments, and prerequisites apply. If behavior varies, ask what the agent should check to choose a branch. Ask what the agent may read, run, change, or send, and when it must stop or ask. Identify a similar request where the advice would be irrelevant or unsafe.
3. **Evidence.** Ask for the smallest set of sources that can establish the workflow. Look for sanitized requests, support threads and fixed issues to learn how people describe the task and what broke. Mark scenarios inferred from docs as hypotheses until the owner confirms them. Use the docs, examples, tests or source the owner provides to verify behavior. Prefer release-matched primary evidence for product behavior and an owner-approved reproduction for workflow details. Record the link or path, section or lines, version or commit, and the claim each source supports. Record permissions for reading, quoting, publishing, and sending content to the model providers. Minimize sensitive data and use approved sanitized scenarios where possible.
4. **Uncertainty.** When sources conflict, check the version, environment, and date. Ask the owner which applies and record the decision and evidence. If a source is unavailable or a claim is still unsupported, mark the gap and ask what could resolve it. Omit unsupported instructions and checks, or explicitly limit them to verified conditions. Use actual evidence for commands, defaults, examples, and outcomes.
5. **Confirmation.** Summarize priority needs, scope, sources, candidate scenarios, and unresolved gaps. Agree which errors block a release and what improvement would justify the cost. Ask the owner to confirm or correct the summary before treating it as approved. Write the confirmed scope and date in the matching brief field only after approval. If you pause, record the current state and next question in `brief.md`. On resumption, start there and revisit only open items or changed facts.

## Choose what to improve before drafting

Ask the owner to show where the task first fails **without a skill**. With permission, reproduce it on a pinned build and a sanitized fixture. Write the inputs, expected outcome, actual effect and independent checker under Product baseline. A command can exit successfully and still produce the wrong result. Check the saved state or output.

Record one value on the `- Improvement target:` line and confirm it with the owner. Run `dokimi skill status {{skill_name}} --root . --json` again. When a target points away from the skill, leave the draft and skill evals alone.

| Target | Next action |
| --- | --- |
| `cli` or `mcp` | Inspect saved help with `dokimi tools inspect --cli help.txt` or a saved tools/list result with `dokimi tools inspect --mcp inventory.json`. Use `dokimi tools diagnose` on graded trials. Compare the original with one change using `dokimi tools compare`. |
| `library` | Call the API directly. Check outputs, errors and side effects on both versions. Validate the verifier with a known good and a plausible wrong implementation. Measure the same tasks without helpers. |
| `docs` | Reproduce the outdated example on a clean installation. Correct the example and verify it against the supported version. |
| `investigate` | Record the missing evidence and who can verify it. Pause until the owner can choose a change. |
| `skill` | Identify the remaining decision that needs guidance on a working product. Continue below. |

Check which interfaces your installed Dokimi accepts. Run this with the Python environment that provides `dokimi`.

```bash
python -c "import json, importlib.resources as r; print(json.loads(r.files('dokimi').joinpath('schemas', 'tool_study.v1.json').read_text(encoding='utf-8'))['properties']['interface']['enum'])"
```

Reserve unseen task families before testing. If the list includes `library`, supply externally graded trials from the verifier. Otherwise compare the verifier results directly. `dokimi tools collect` reads CLI and MCP traces only. For supported interfaces, use `dokimi tools optimize` to select among measured variants on training tasks and check the winner on the reserved families. Treat an inconclusive result as a reason to gather more evidence.

For a product or documentation fix, keep the original task, environment, checker and unrelated control fixed. Record the changed revision, wins, regressions and unknowns. Check an unseen task family before shipping. For an existing AI-Ready finding, keep its ID and preview the recheck with `dokimi recheck` and `--dry-run`. Get approval before executing code, changing a product or paying for sessions.

If the fix solves the task, record the outcome and stop. If a workflow gap remains, agree on a new scope with the owner, set the target to `skill` and use the fixed version as the baseline. [Product comparison guide](https://intel.github.io/dokimi/start/product-skill/#choose-what-to-improve)

## Write the skill and its evals

Turn the confirmed needs into representative scenarios. Write the prompt as a user would, with enough approved input to answer it. Avoid cues from the skill description or answer key. Cover the common task, a meaningful boundary or failure, and a negative control with a nearby request where product guidance should add no value or would interfere. Use the brief to link each case to its need and evidence.

In the source register give each authority, including the owner interview, an ID. In the needs table cite registered source IDs followed by a slash and the skill section, for example `S1, S2 / Recover a timed-out purchase`. In the scenario column write `eval 1` using the matching integer ID. Label the cases `dev`, `dev / boundary`, `dev / negative control` or `holdout`. For hidden coverage write `Reserved by reviewer` in the scenario column.

Fill `evals.json` with skill-creator rows. The following illustrates the syntax. Replace all example text with your own verified scenario and checks.

```json
{
  "skill_name": "{{skill_name}}",
  "evals": [
    {
      "id": 1,
      "prompt": "<A realistic user request with the necessary input>",
      "expected_output": "<A short description of the usable answer>",
      "files": [],
      "expectations": [
        "<One observable property of a correct answer>",
        "<A second independently checkable property>"
      ]
    }
  ]
}
```

Use stable, unique IDs. Write each expectation from the product contract or an independent observation before comparing answers. Check one observable behavior at a time, accept equivalent solutions, and check the absence of a concrete harmful error when relevant. Check that a known good answer passes and a plausible wrong answer fails. Dokimi imports these expectations as judge criteria over the answer text. The importer combines `expectations` and `assertions` in that order. Only when neither supplies a check does it use `expected_output` as the criterion. For new cases, keep all checks in `expectations`. When adapting an existing suite, move assertions there after existing expectations and remove the original assertions list. Listed files are metadata in this import. Use workspace-relative paths to real approved files, or keep `files` empty for synthetic prompts. Put any permitted inputs required by the question in the prompt. Use an executable task with a verifier when success depends on filesystem changes, commands running, or output artifacts.

Set aside scenarios before editing the skill against pilot results. Have an owner or independent reviewer retain the held-out prompts and keys until the candidate and evaluation setup are frozen. The skill-creator importer labels every row with the skill name for selection scoring. Use the negative control here to judge answer quality with injection, and use separately labeled cases if you later measure routing.

Replace the draft in `skills/{{skill_name}}/SKILL.md` with concise, verified guidance. Describe the intended task with a concrete trigger such as “Use when a merchant needs to recover a timed-out label purchase.” Give the agent the prerequisites, decisions, steps, checks, and recovery or escalation instructions it needs. Cite the relevant source or version where it changes the advice. Keep the body self-contained for the injection experiment and use only resources cleared for distribution.

## Run the free checks

Replace the draft and populate the empty eval list first. A format check can pass on the untouched template.

```bash
dokimi skill check --root . {{skill_name}} --strict
dokimi eval import evals.json --out questions.json
dokimi eval leak skills/{{skill_name}} questions.json
```

The answer-text-only note under `lossy` describes the import mode. Investigate any skipped rows. Read the checker findings and verify that every intended case and check was imported. Inspect leakage findings and remove case-specific material from the treatment. The leak scan detects text overlap and can report short checks as inconclusive. Inspect unchecked cases manually and review for paraphrased keys and near-duplicate scenarios. A reviewer can re-run the import and leak scan on the held-out cases once the candidate is frozen.

## Compare answers

Plan a paired pilot. Choose an answer model and an independent judge. This command estimates the work locally.

```bash
dokimi skill pilot --skill skills/{{skill_name}} --questions questions.json --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 --out-dir results/pilot
```

Check the routes, estimate and permissions with the owner. Allow for two answers per prompt and four judge calls per expectation across the two arms, plus preflight and retries. After explicit approval, repeat with `--execute --max-usd 1.00`, using the approved amount. The limit applies to the estimate. Actual billing can exceed it. Use a fresh directory for each run.

## Decide and hand off

Read `results/pilot/pilot.md` and compare the paired answers with each check. Examine gains, regressions, controls, errors and judge disagreements. Resolve missing evidence before drawing conclusions. If both arms fail, recheck the product before asking an optimizer to rewrite the skill. For a focused revision, rerun the checks and pilot with unchanged questions and model settings. If the evaluation changes, rerun both revisions. In a Dokimi checkout, follow `data/skills/dokimi-design-evals/references/skill-iteration.md` to compare saved pilots and test installation.

Freeze the candidate. Have the reviewer import the reserved cases separately and check for leakage. Repeat planning and approval with the new questions and a fresh output directory for the holdout. If those results guide another edit, reserve fresh cases. Test discovery on in-scope and unrelated requests in fresh sessions with the intended agent. The pilot injects text directly.

Give the owner the skill and its supported versions, the completed brief and source decisions, the eval and run paths, representative wins and failures, the cost, and any open gaps. Record the candidate revision, Dokimi version, model routes, and commands so the comparison can be repeated. Ask the owner to confirm the release or revision decision.
