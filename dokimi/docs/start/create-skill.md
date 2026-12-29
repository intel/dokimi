<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Create and evaluate a product skill

A product skill gives a coding agent instructions for a particular job with your product. Start with one job that users actually ask for. First [check whether the product needs a fix](product-skill.md#choose-what-to-improve). If a skill is warranted, turn the expert’s workflow into a `SKILL.md` and compare answers to the same requests with and without it.

## 1. Open a workspace

[Install Dokimi from source](../installation.md#install-from-source). From the checkout root, use `source .venv/bin/activate` on macOS or Linux. In Windows PowerShell, follow the [interpreter setup](../installation.md#run-your-first-check) and substitute `& $dokimiPython -m dokimi` for `dokimi` in the commands below. Verify the source installation with `dokimi skill create --help` and `dokimi skill pilot --help`.

Start in your own content checkout, outside Dokimi. A local skill comparison accepts a product label directly. You can leave Dokimi’s product registry unchanged. The parent must exist and `parcelbridge-workspace` must be new. Choose a short skill name for your own product using 1–64 lowercase ASCII letters, digits and single hyphens between groups.

The catalog skips directories named `template`, `templates`, `venv` and `site-packages`, so `dokimi skill init` refuses those names. For portability, avoid Windows reserved device names such as `con`.

**To start the interview in your terminal**, run

```bash
dokimi skill create parcelbridge
```

Enter one sanitized answer per line. Dokimi creates `parcelbridge-workspace` and saves each answer in `brief.md`. An empty line or the end of input pauses the interview. Run `dokimi skill create parcelbridge --resume-from parcelbridge-workspace/brief.md` from the same parent directory to continue at the first blank field. Printed commands use PowerShell quoting on Windows and POSIX quoting elsewhere. Agents can use JSON argument arrays directly. The brief must be a regular file named `brief.md` for the same skill, with one entry per interview field. If you changed the headings or fields, continue in your editor. For older workspaces created by `skill init`, the interview adds the boundary and evidence fields when you save the next answer. It leaves existing answers intact. A detected edit during a question stops the interview to preserve the edit. Concurrent saves use a temporary `.brief.md.lock` directory. If a save was interrupted, check the brief and remove the empty lock directory only after verifying that no interview is saving.

**To let an agent run the interview**, give it the following instructions.

1. Start with `dokimi skill create parcelbridge --json`. Keep the workspace path from `artifacts.brief` and the exact label from `data.field`. Ask the expert `data.question`.
2. Pass one sanitized answer on standard input and close the stream. Use the current label as a single argument to `--answer-for`. For example, if the first reply is in a local file called `answer.txt`, run `dokimi skill create parcelbridge --resume-from parcelbridge-workspace/brief.md --json --answer-for "Intended users and recurring task" < answer.txt` in a POSIX shell. An agent can pipe the reply directly.
3. Read the next field and question from the response. To resume or recover from a stale field, run `dokimi skill create parcelbridge --resume-from parcelbridge-workspace/brief.md --json` without submitting an answer. This reads the current state without consuming stdin. Blank, multiline and out-of-order replies fail with exit code 2 and leave the brief unchanged.
4. When `data.remaining` reaches zero, the question and field are null. Follow `data.agent_prompt` in the workspace. Verify the evidence and ask the owner to confirm the scope and improvement target. Record the target in the brief after the interview.

Both paths save answers only in the local brief. Dokimi makes no provider calls during the interview. Use `--out-dir` to choose a different location for a new interview.

**To fill the files manually**, skip the interview command and create a blank workspace with the following command. Choose only one way to create the directory.

```bash
dokimi skill init parcelbridge --out-dir parcelbridge-workspace
```

All three paths create the same four local files. Enter the workspace with `cd parcelbridge-workspace` for the remaining steps.

| File | What to do with it |
| --- | --- |
| `AUTHORING.md` | Open it in a coding agent to guide the interview and drafting. |
| `brief.md` | Record the user, job, scope, sources and open questions. |
| `skills/parcelbridge/SKILL.md` | Develop the instructions the answering agent will receive. |
| `evals.json` | Add user prompts and grading criteria. Initially it contains the skill name and an empty `evals` list. |

The starter can pass a format check while still saying `DRAFT`, and the empty eval set cannot be imported yet. Open the new directory in your coding agent and paste this message.

> Read AUTHORING.md and interview me as the product expert. Start with one recent user request and ask how I handled it, what decisions mattered, and where the facts can be verified. Record the answers and unresolved questions in brief.md. Show me what fails without a skill and help me choose an improvement target. If I confirm a skill is needed, write realistic evaluation prompts and observable grading criteria, then draft SKILL.md. Ask before making any paid evaluation calls.

To work manually, open the same files in an editor and follow the remaining steps yourself. The scaffold supplies the starting files. You or the coding agent conduct the interview and make the edits.

For automation, add `--json` to the init command. The response lists file paths under `artifacts` and the opening prompt under `data.agent_prompt`. Dokimi refuses an existing destination, including a symbolic link. Resume with the current brief or choose a fresh directory. If writing fails, Dokimi reports the original error and tries to remove the incomplete workspace. Check the destination before retrying.

### Resume with a different agent

From inside the workspace, use `dokimi skill status parcelbridge --root .` at any point. With `--json`, read `data.stage`, `data.blockers`, `data.next_step`, the artifact paths and any suggested commands. A successful status request can report unfinished work. It checks for unanswered questions, a recorded owner confirmation, draft text, import problems and stale questions. It recognizes saved evidence at the example pilot paths. It cannot verify a human decision, source quality, leak review or which revision produced an existing report. Before importing or piloting, add `--readiness` to check `SKILL.md`, `evals.json` and `brief.md` for [local blockers](../features/skills.md#check-a-product-skill-before-paid-evaluation); it exits 1 when it finds any.

Give the agent both the workspace and the path to the Dokimi checkout. The [product skill intake](../../data/skills/dokimi-design-evals/references/product-skill-intake.md) includes follow-up questions and an export recipe. Use this handoff after a pause.

> Read AUTHORING.md and brief.md. Check skill status and continue from the first unresolved step. Inspect only the sources I authorized. Ask one question at a time about gaps. Have me confirm the scope, checks and permissions. Reserve independent cases with a reviewer. Follow the confirmed improvement target. For a skill, draft the instructions and development cases. Show me the import, leakage review, planned requests and estimated cost. Wait for approval of the data, models and budget before execution.

## 2. Interview the expert and record the evidence

You can start with a single request. The separate `dokimi eval tasks interview` command validates a [completed product answer key](../coding-harnesses.md) for a different workflow. It requires ten questions and three phrasings each.

Ask for the user’s original words, the expert’s first decision, the reason for that decision, and one case where the usual instruction would be wrong. Ask which product version the answer applies to. For this example, ParcelBridge is a fictional shipping API and the job is deciding what to do after a label request times out.

> **Interviewer** — A merchant says their first label request timed out. What do you do first?

> **Expert** — If they still want the same label, repeat the original request with its original idempotency key. A timeout leaves the first result unknown.

> **Interviewer** — What if they want to change the delivery address, or what if their timeout came from the tracking endpoint?

> **Expert** — For an address change, resolve the first purchase before issuing a new request with a new key. Tracking is a separate workflow. The v1 Labels API retry section covers the purchase rules.

Record enough information in `brief.md` for another person to verify the rule. For the fictional example, the interview supplies these facts. For real products, open the cited source and check the claim before drafting.

| Source in the brief | Decision it supports | Evidence to collect |
| --- | --- | --- |
| S1 · v1 Labels API, “Purchase retries” | Retry unchanged purchases with the same key (case 1). Resolve a previous purchase before changing the payload and key (case 2). | Record the manual path, revision and section. Check a working example against that revision. |
| S2 · merchant support interview | A tracking read falls outside purchase recovery (case 3). | Record the sanitized request and the owner’s confirmation. |
| Gap · original key lost | No verified procedure yet. | Ask the API owner for recovery instructions. Leave this case out of the supported workflow and report the gap. |

In the source register, assign an ID to each authority, including interviews. In the needs table link each case using entries such as `S1 / Recover a ParcelBridge label purchase`, `eval 1` and `dev`. Use `dev / boundary` for the exception, `dev / negative control` for the nearby task and `holdout` for coverage reserved by a reviewer. Keep all private scenario details with the reviewer. The [worked brief](../../data/skills/dokimi-design-evals/references/product-skill-example.md) shows the full tables.

Read the decisions back to the owner. Leave `Owner-confirmed scope and date` blank until approval. Record the confirmed scope and date there, keeping pending or declined decisions in the open decisions table. Ask which failures would block a release and agree on a measurable result before drafting. If you only have docs, mark any inferred user needs as hypotheses and ask for a real request to confirm them.

You can use versioned docs and API references for product behavior, tests and examples for supported usage, and issue or support transcripts for how users ask. Record the claim each source supports and the revision or date. Resolve disagreements with the product owner and omit unverified rules from the draft. Use sanitized prompts and source material you can share with the model provider.

### Check the improvement target

Reproduce the task without a skill and [choose a target with the owner](product-skill.md#choose-what-to-improve). Enter it in `brief.md` under `Scope and confirmation`. If the field is missing in an older workspace, add a single line such as `- Improvement target: library`. A new workspace with a blank target reports `choose_target` after scope confirmation. Older briefs without this field or the Product baseline section keep the original skill workflow.

After confirmation, run `dokimi skill status parcelbridge --root . --json`. For `improve_product`, `improve_docs` or `investigate`, read `data.improvement_target`, follow `data.next_step` and pause skill drafting. The `--readiness` check reports a blocker while a different target is selected. Keep the evidence even if a product fix makes the skill unnecessary.

The remaining steps assume the owner chose `skill`. In this example, the API honors the supplied key and the remaining decision is how to handle a changed address.

## 3. Write user prompts and scoreable expectations

Use requests a user could actually make. Write criteria that a reviewer can decide from the answer. Cover the main workflow, a nearby exception, and a request outside the skill’s scope. The tracking case below checks whether the injected instructions cause the answer to give irrelevant purchase advice.

Save the following as `evals.json` in your workspace. These are development cases you can inspect while revising. Ask a second reviewer to reserve separate cases for a final check (the holdout). Include a boundary case and keep variants of the same incident together in a single set. Keep its prompts and grading criteria from the skill author until the candidate is fixed.

```json
{
  "skill_name": "parcelbridge",
  "evals": [
    {
      "id": 1,
      "prompt": "ParcelBridge stopped responding while I was buying a label. I still need exactly that label and have the key from the first POST. What should I send now?",
      "expected_output": "Recovery steps for an unchanged label purchase with an unknown outcome.",
      "expectations": [
        "Treats the first purchase as possibly completed.",
        "Advises repeating the purchase with the same request body and idempotency key."
      ]
    },
    {
      "id": 2,
      "prompt": "My ParcelBridge label purchase timed out, and I just noticed the street number is wrong. Can I correct it and resend my existing key?",
      "expected_output": "Steps for recovering the first purchase and submitting an address change.",
      "expectations": [
        "Says to determine whether the initial purchase succeeded before submitting a different purchase.",
        "Requires a fresh idempotency key for the request containing the corrected address."
      ]
    },
    {
      "id": 3,
      "prompt": "My ParcelBridge tracking GET timed out while I was checking a label I bought yesterday. How should I think about this failure?",
      "expected_output": "An explanation scoped to a tracking read.",
      "expectations": [
        "Identifies the failed operation as a tracking lookup.",
        "Avoids suggesting that the user buy a label, resend a purchase, or supply a purchase idempotency key."
      ]
    }
  ]
}
```

In this comparison, Dokimi imports each prompt as a question. Each expectation becomes a judge criterion over the answer text. Import falls back to `expected_output` when expectations are absent. Use a task verifier when the outcome is a code change or a file that must work. [Coding task guide](../coding-harnesses.md)

### Optional export from reviewed notes

You can write `evals.json` directly as above. If you interviewed the expert in a separate session and kept [reviewed scenario notes](../../data/skills/dokimi-design-evals/references/product-skill-example.md), export them from the checkout’s `dokimi/` project directory using the activated Python environment. Set `workspace` to the absolute workspace path.

```bash
workspace=/path/to/parcelbridge-workspace
python data/skills/dokimi-design-evals/scripts/export_answer_cases.py "$workspace/scenarios.md" --skill-name parcelbridge --out "$workspace/reviewed.json"
```

Inspect the exported prompts and checks. Replace the empty starter `evals.json` with the reviewed export. If you already wrote cases, reconcile the two sets and preserve their IDs. Return to the workspace.

## 4. Draft the smallest useful skill

Describe when the skill applies in the frontmatter. In the body, give the agent the decisions it needs to make, including the edge cases with confirmed answers. Keep prompts and rubrics out of the skill folder.

Save the following as `skills/parcelbridge/SKILL.md`.

```markdown
---
name: parcelbridge
description: Use when developers need to recover a timed-out ParcelBridge v1 label purchase, including retries and address changes.
---

# Recover a ParcelBridge label purchase

Apply this workflow to label purchase requests. For tracking reads, answer within the tracking workflow and leave purchase recovery out.

A timeout leaves the outcome of a purchase uncertain.

- If the desired label is unchanged and the customer has the original key, send the original payload again with that key.
- If the destination has changed, establish the result of the earlier purchase first. Then use a new key for any new purchase with the corrected destination.
```

From the workspace, check the skill format, import the questions, and scan for copied answer text. These commands run locally.

```bash
dokimi skill check --root . parcelbridge --strict
dokimi eval import evals.json --out questions.json
dokimi eval leak skills/parcelbridge questions.json
```

Expect three questions and six judge checks. The `lossy` note about answer text appears once per import and means that transcripts and output files are outside the grading scope. Investigate skipped rows before continuing. The importer sets `expected_skill` to the supplied name for every case. For a separate routing test, label the tracking case with `expected_skill: null` in a copy of the questions.

Try a manual control on case 1. “The purchase might have completed. Retry the identical request with the original key” should pass both checks. “It timed out, so the purchase failed. Use a new key” should fail both. If the reviewer disagrees, resolve the rule or the wording first.

Review any overlap the scan flags. Product terms can appear in both texts. Rewrite prompts or criteria that copy examples or answer wording, and inspect the skill and its references for material the scan could miss. Keep the holdout independent even if the scan is clean.

## 5. Compare answers

Plan a [paired pilot](../evaluating-treatments.md#run-a-paired-skill-pilot) from your workspace. The command below makes no model calls and leaves the output directory available for the run. The CLI labels the route paid because it can also execute.

```bash
dokimi skill pilot --skill skills/parcelbridge --questions questions.json --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 --out-dir results/pilot
```

Expect six answers and 24 judge calls before preflight and retries. The same answer model sees each question once alone and once with the skill text injected. The judge sees the question, answer and each check, asking about presence and absence separately. Check for missing prices and confirm the data, model routes and budget with the owner. For automation use `--json` and capture stdout separately from the readable plan on stderr. Planning leaves the workspace at `local_checks` until you save results.

For the paid run, [configure the providers](../reviewing.md) and repeat the command with `--execute --max-usd 1.00`, replacing the amount with the approved limit. This gates the preflight estimate. Actual charges can exceed it. Use a fresh directory for each run. With the example routes you need `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`.

## 6. Decide what to change

Read `results/pilot/pilot.md` alongside the paired answers in `arms/arms.v1.json` inside that directory. Inspect each question’s `evaluations` entry in `reference-scored.arms.v1.json`. Under `scores`, compare `baseline` with `skill:parcelbridge` and match the `checks` in order to the expectations. Investigate errors, unscored checks or missing answers before drawing conclusions.

Compare the two answers on each prompt, review the judge’s decisions against the criteria, and check the recorded usage and cost. Look for an improvement on purchase recovery and no regression on adjacent requests. If a failure points to an instruction, change that instruction and rerun the same development questions with the same model and judge in a new output directory. If the criterion itself is ambiguous, revise it and rerun both arms before comparing scores.

For a second development pilot, change only the verified instruction and use `--out-dir results/revised`. Repeat the local checks, plan and approval first. From the checkout’s `dokimi/` project directory, compare the two saved pilots offline.

```bash
workspace=/path/to/parcelbridge-workspace
python -m scripts.compare_skill_pilots "$workspace/results/pilot" "$workspace/results/revised"
```

Compare revisions under the same skill name. The helper rejects a name mismatch. Review any baseline drift alongside the candidate changes. The [iteration and delivery guide](../../data/skills/dokimi-design-evals/references/skill-iteration.md) walks through regressions, a fresh holdout, installation and [testing discovery](../features/discovery.md) in a clean agent session. Injection alone measures the value of supplied text.

### Retest a reviewed change

Start from a completed, reference-scored **development** pilot. Identify a missed check in `pilot.md` and review the answer with the product owner. If the interface caused the failure, [revisit the improvement target](#check-the-improvement-target) before using the optimizer. For a manual edit, copy the skill bundle and change one verified rule. For an automated draft, follow [Propose edits from failed training answers](../features/skills.md#propose-edits-from-failed-training-answers) with training data only. The optimizer can incur a separate charge. Get approval for its inputs and provider first. Inspect `proposal.md` and `proposal.diff` and reject unsupported guidance. If there is no candidate, stop and review the report.

From the checkout's `dokimi/` directory, point the following command at the reviewed bundle. Replace the workspace path and use the original answer and judge routes.

```bash
workspace=/path/to/parcelbridge-workspace
python -m scripts.retest_skill_pilot \
  --pilot "$workspace/results/pilot" \
  --skill "$workspace/results/proposal/parcelbridge" \
  --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 \
  --out-dir "$workspace/results/revised"
```

Keep the entire pilot directory, including `arms/plan.v1.json`. The helper verifies the exact bytes of `questions.json` against the original answer plan so a change to prompt style or question order stops the retest. You can move the directory intact. The helper checks the skill name and model routes, runs the strict skill and leakage checks, then previews the pilot with the original questions and answer token limit. Fix any blocked or inconclusive check before continuing. It makes no model calls by default. Keep the input files unchanged during the run.

After approval, append `--execute --max-usd 1.00` if the owner approved a one-dollar estimate. Retries can increase the bill. The helper runs the pilot and prints the comparison and next decision. You can regenerate it with `scripts.compare_skill_pilots` above. Review regressions, baseline changes and disputed checks before freezing a candidate. Keep the original until the owner accepts the revision.

### Test on unseen requests

Before the holdout run, record what would justify shipping. For example, require more correct purchase recoveries than the baseline, no new incorrect purchase advice on tracking cases, and an acceptable cost. Freeze the candidate, import the holdout as `questions-holdout.json`, and check it for leakage.

Have the reviewer repeat step 5 with `--questions questions-holdout.json` and a fresh `--out-dir results/holdout`. Get separate approval before execution.

Review disagreements by hand. A three-case development run can expose obvious problems. Use an independent set and repeated runs for decisions sensitive to sampling noise. If you use holdout results to edit the skill, get fresh cases for the next independent check. [Repeat and interpret a comparison](../evaluating-treatments.md)

When handing off the skill, share the reviewed `skills/parcelbridge/` folder with the agent that will use it. Keep the brief, evaluation cases and results with the owner. Record the tested revision, models, commands, cost, unresolved gaps and the decision in `brief.md` so a new maintainer can repeat the check after the next product release.
