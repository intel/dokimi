<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Create and evaluate a product skill

A product skill gives a coding agent instructions for a particular job with your product. Start with one job that users actually ask for. You’ll turn an expert’s workflow into a `SKILL.md`, then use Dokimi to compare answers to the same requests with and without the skill.

## 1. Open a workspace

[Install Dokimi from source](../installation.md#install-from-source). From the checkout root, use `source .venv/bin/activate` on macOS or Linux. In Windows PowerShell, follow the [interpreter setup](../installation.md#run-your-first-check) and substitute `& $dokimiPython -m dokimi` for `dokimi` in the commands below. Verify the installation with `dokimi skill init --help`.

Run these commands in your own content checkout, outside Dokimi. A local skill comparison accepts a product label directly. You can leave Dokimi’s product registry unchanged. The parent must exist and `parcelbridge-workspace` must be new. Choose a short skill name for your own product using 1–64 lowercase ASCII letters, digits and single hyphens between groups.

The catalog skips directories named `template`, `templates`, `venv` and `site-packages`, so `dokimi skill init` refuses those names. For portability, avoid Windows reserved device names such as `con`.

```bash
dokimi skill init parcelbridge --out-dir parcelbridge-workspace
cd parcelbridge-workspace
```

The command creates four files locally and makes no model calls.

| File | What to do with it |
| --- | --- |
| `AUTHORING.md` | Open it in a coding agent to guide the interview and drafting. |
| `brief.md` | Record the user, job, scope, sources and open questions. |
| `skills/parcelbridge/SKILL.md` | Develop the instructions the answering agent will receive. |
| `evals.json` | Add user prompts and grading criteria. Initially it contains the skill name and an empty `evals` list. |

The starter can pass a format check while still saying `DRAFT`, and the empty eval set cannot be imported yet. Open the new directory in your coding agent and paste this message.

> Read AUTHORING.md and interview me as the product expert. Start with one recent user request and ask how I handled it, what decisions mattered, and where the facts can be verified. Record the answers and unresolved questions in brief.md. Once I confirm the scope and sources, help me write realistic evaluation prompts and observable grading criteria, then draft SKILL.md. Ask before making any paid evaluation calls.

To work manually, open the same files in an editor and follow the remaining steps yourself. The scaffold supplies the starting files. You or the coding agent conduct the interview and make the edits.

For automation, add `--json` to the init command. The response lists file paths under `artifacts` and the opening prompt under `data.agent_prompt`. Dokimi refuses an existing destination, including a symbolic link. Resume with the current brief or choose a fresh directory. If writing fails, Dokimi reports the original error and tries to remove the incomplete workspace. Check the destination before retrying.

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

Read the decisions back to the owner. Ask which failures would block a release and agree on a measurable result before drafting. If you only have docs, mark any inferred user needs as hypotheses and ask for a real request to confirm them.

You can use versioned docs and API references for product behavior, tests and examples for supported usage, and issue or support transcripts for how users ask. Record the claim each source supports and the revision or date. Resolve disagreements with the product owner and omit unverified rules from the draft. Use sanitized prompts and source material you can share with the model provider.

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

For this paid step, budget for six answers and six general scores. The reference check below asks about each criterion twice per arm, once for presence and once for absence. That adds 24 judge calls for this example, before retries or preflight. These commands have no spending cap.

Configure the credentials for your answer and judge providers. The example uses `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`. Substitute model IDs you can access. Check provider prices first and use only data you can send to those providers. [Provider credential setup](../reviewing.md)

```bash
dokimi arms run --product ParcelBridge --questions questions.json --arm "baseline,skill:skills/parcelbridge" --model openai/gpt-4.1-mini --judge --judge-provider anthropic --judge-model claude-sonnet-4-6 --judge-context baseline --out-dir results/parcelbridge-dev-first

dokimi eval score reference --answers results/parcelbridge-dev-first/arms.v1.json --questions questions.json --judge anthropic/claude-sonnet-4-6 --out results/parcelbridge-reference.json
```

Both arms receive the same questions and use the same answering model. The skill arm injects the skill text into the model’s context. A separate discovery test can check whether the agent would choose to load the skill in its normal environment. [Test skill discovery](../features/discovery.md)

`--judge` adds model calls to score the answers. With `--judge-context baseline`, the judge scores both arms without the skill text as reference material. The second command applies your imported criteria to those saved answers. It sends the prompts, answers and criteria to the judge. For a lower-cost run with only criterion scores, omit the four judge options from `arms run` and keep the reference step. Both commands still make paid calls.

## 6. Decide what to change

Open `arms.v1.md` and `arms.v1.json` in the run directory for the overall comparison. In `results/parcelbridge-reference.json`, inspect each question’s `evaluations` entry. Under `scores`, compare `baseline` with `skill:parcelbridge` and match the `checks` in order to the expectations. Investigate errors, unscored checks or missing answers before drawing conclusions.

Compare the two answers on each prompt, review the judge’s decisions against the criteria, and check the recorded usage and cost. Look for an improvement on purchase recovery and no regression on adjacent requests. If a failure points to an instruction, change that instruction and rerun the same development questions with the same model and judge in a new output directory. If the criterion itself is ambiguous, revise it and rerun both arms before comparing scores.

Before the holdout run, record what would justify shipping. For example, require more correct purchase recoveries than the baseline, no new incorrect purchase advice on tracking cases, and an acceptable cost. Freeze the candidate, import the holdout as `questions-holdout.json`, and check it for leakage.

Repeat both commands from step 5 with `--questions questions-holdout.json` in each. For `arms run`, use a new run directory such as `--out-dir results/parcelbridge-holdout`. For `eval score reference`, read the new answers with `--answers results/parcelbridge-holdout/arms.v1.json` and write the scores to a fresh path with `--out results/parcelbridge-holdout-reference.json`.

Review disagreements by hand. A three-case development run can expose obvious problems. Use an independent set and repeated runs for decisions sensitive to sampling noise. If you use holdout results to edit the skill, get fresh cases for the next independent check. [Repeat and interpret a comparison](../evaluating-treatments.md)

When handing off the skill, share the reviewed `skills/parcelbridge/` folder with the agent that will use it. Keep the brief, evaluation cases and results with the owner. Record the tested revision, models, commands, cost, unresolved gaps and the decision in `brief.md` so a new maintainer can repeat the check after the next product release.
