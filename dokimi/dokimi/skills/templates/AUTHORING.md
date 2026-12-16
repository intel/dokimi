<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Author and measure {{skill_name}}

Work from this directory with the installed `dokimi` command. Read `brief.md` first. Keep the interview, evidence notes, eval prompts, answer keys, and run artifacts outside `skills/{{skill_name}}/`. That directory is the treatment.

## Interview the product owner

If the brief is empty, start by asking **“What is one real task you want an agent to do better with this product, and how would you tell it succeeded?”** Ask one focused follow-up at a time. Reuse what the owner already shared and inspect the sources they authorize before asking them to repeat details.

1. **Task and outcome.** If the answer is broad, ask for a recent example and the cheapest observable sign of success. Ask who does the work, what inputs they have, and what a usable answer or artifact looks like. If they describe a recurring mistake, ask what the agent did and what should have happened.
2. **Scope and limits.** Ask which product versions, environments, and prerequisites apply. If behavior varies, ask what the agent should check to choose a branch. Ask what the agent may read, run, change, or send, and when it must stop or ask. Identify a similar request where the advice would be irrelevant or unsafe.
3. **Evidence.** Ask for the smallest set of sources that can establish the workflow. Look for sanitized requests, support threads and fixed issues to learn how people describe the task and what broke. Mark scenarios inferred from docs as hypotheses until the owner confirms them. Use the docs, examples, tests or source the owner provides to verify behavior. Prefer release-matched primary evidence for product behavior and an owner-approved reproduction for workflow details. Record the link or path, section or lines, version or commit, and the claim each source supports. Record permissions for reading, quoting, publishing, and sending content to the model providers. Minimize sensitive data and use approved sanitized scenarios where possible.
4. **Uncertainty.** When sources conflict, check the version, environment, and date. Ask the owner which applies and record the decision and evidence. If a source is unavailable or a claim is still unsupported, mark the gap and ask what could resolve it. Omit unsupported instructions and checks, or explicitly limit them to verified conditions. Use actual evidence for commands, defaults, examples, and outcomes.
5. **Confirmation.** Summarize priority needs, scope, sources, candidate scenarios, and unresolved gaps. Agree which errors block a release and what improvement would justify the cost. Ask the owner to confirm or correct the summary before treating it as approved. If you pause, record the current state and next question in `brief.md`. On resumption, start there and revisit only open items or changed facts.

## Write the skill and its evals

Turn the confirmed needs into representative scenarios. Write the prompt as a user would, with enough approved input to answer it. Avoid cues from the skill description or answer key. Cover the common task, a meaningful boundary or failure, and a negative control with a nearby request where product guidance should add no value or would interfere. Use the brief to link each case to its need and evidence.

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

Use stable, unique IDs. Write each expectation from the product contract or an independent observation before comparing answers. Check one observable behavior at a time, accept equivalent solutions, and check the absence of a concrete harmful error when relevant. Check that a known good answer passes and a plausible wrong answer fails. Dokimi imports these expectations as judge criteria over the answer text. If expectations are absent, it uses `expected_output` as the criterion. Listed files are metadata in this import. Put any permitted inputs required by the question in the prompt. Use an executable task with a verifier when success depends on filesystem changes, commands running, or output artifacts.

Set aside scenarios before editing the skill against pilot results. Have an owner or independent reviewer retain the held-out prompts and keys until the candidate and evaluation setup are frozen. The skill-creator importer labels every row with the skill name for selection scoring. Use the negative control here to judge answer quality with injection, and use separately labeled cases if you later measure routing.

Replace the draft in `skills/{{skill_name}}/SKILL.md` with concise, verified guidance. Use a description that says what the skill does and when to use it. Give the agent the prerequisites, decisions, steps, checks, and recovery or escalation instructions it needs. Cite the relevant source or version where it changes the advice. Keep the body self-contained for the injection experiment and use only resources cleared for distribution.

## Run the free checks

Replace the draft and populate the empty eval list first. A format check can pass on the untouched template.

```bash
dokimi skill check --root . {{skill_name}} --strict
dokimi eval import evals.json --out questions.json
dokimi eval leak skills/{{skill_name}} questions.json
```

The answer-text-only note under `lossy` describes the import mode. Investigate any skipped rows. Read the checker findings and verify that every intended case and check was imported. Inspect leakage findings and remove case-specific material from the treatment. The leak scan detects text overlap and can report short checks as inconclusive. Inspect unchecked cases manually and review for paraphrased keys and near-duplicate scenarios. A reviewer can re-run the import and leak scan on the held-out cases once the candidate is frozen.

## Compare answers

Ask the owner to approve the data sent, model routes, and budget before the paid run. Use the product label for `--product` and a configured `provider/model` route for `--model`. Choose an independent judge and use its provider and model ID in both commands. Start with a small pilot. For each case, budget for two answers, two general scores and four judge calls per expectation across both arms, plus preflight and retries. These commands have no spending cap. Estimate cost from the provider rates and check actual usage before extending the run.

```bash
dokimi arms run --product "<Product name>" --questions questions.json --arm baseline --arm "skill:./skills/{{skill_name}}" --model openai/gpt-4.1-mini --judge --judge-context baseline --judge-provider anthropic --judge-model claude-sonnet-4-6 --out-dir results/pilot

dokimi eval score reference --answers results/pilot/arms.v1.json --questions questions.json --judge anthropic/claude-sonnet-4-6 --out results/pilot-reference.json
```

Both arms get the same questions and answer model. The skill arm injects the skill text into context. This tests the value of supplied guidance. Discovery, bundled file access, and tool execution require separate tests. `--judge` produces the general arm judge scores with a common judge context in this example. The separate reference-scoring command applies the imported expectations to the saved answers. Use the reference-scored copy for the per-case checks and keep the original.

Inspect the run for errors, missing or empty answers, and skill truncation before interpreting scores. Fix setup or provider failures and track the affected cases. For an interrupted single-run pilot with a usable `arms.v1.partial.json`, repeat the command with unchanged inputs and settings, `--resume-from results/pilot/arms.v1.partial.json`, and a fresh output directory. If the candidate or questions changed, start a fresh paired run.

## Decide and hand off

Read the paired answers and their check decisions by need. Examine gains, regressions, baseline ceiling cases, negative controls, and judge disagreements. Record costs, failed calls, and untested needs. A small pilot is diagnostic. Repeat independent paired runs when the stakes or observed variation warrant it.

For the holdout, freeze the settings, import the reserved cases as `questions-holdout.json`, and check it for leakage. Repeat both commands with `--questions questions-holdout.json` in each. Give `arms run` a new directory with `--out-dir results/holdout`. Score that run with `--answers results/holdout/arms.v1.json` and write to a fresh path with `--out results/holdout-reference.json`. If held-out feedback informs a revision, reserve fresh held-out cases for the next confirmation.

Give the owner the skill and its supported versions, the completed brief and source decisions, the eval and run paths, representative wins and failures, the cost, and any open gaps. Record the candidate revision, Dokimi version, model routes, and commands so the comparison can be repeated. Ask the owner to confirm the release or revision decision.
