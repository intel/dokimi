<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Build a skill for your product

Bring one real request and someone who can verify the outcome. [Choose what to improve](#choose-what-to-improve) before writing a skill. A clearer command, a safer API or a corrected example may solve the whole problem.

You can start in an empty folder with no Dokimi account, product registration, fork or pull request. Your work stays in your own directory. Dokimi can check a draft and estimate a comparison without model credentials. Your coding agent may have its own costs and data policy.

- **Have an agent?** [Give it the assignment](#give-your-agent-the-assignment) and let it interview you.
- **Want to see the result first?** [Set up Dokimi](#set-up-dokimi), then [try a fictional example](#try-the-example).
- **Already have a draft?** [Set up the tools](#set-up-dokimi) and [check your inputs](#check-the-draft-and-preview-cost) with your own skill path and development cases.

## Give your agent the assignment

Open a folder where you can keep private working notes. Give your coding agent [this page as Markdown](https://intel.github.io/dokimi/start/product-skill.md) or its contents, then paste this request. The agent needs file and terminal access.

```text
Help me improve one task in my product. Use the interview at
https://intel.github.io/dokimi/start/create-skill.md
and the setup and offline preview on this page.
Start by asking for one recent user request. Then ask what went wrong
and how I would recognize success. Ask one question at a time.
Agree on a workspace and allowed sources with me. Use the public Dokimi
main checkout for the tools. Keep my materials outside that checkout.
If a brief exists, read it and use dokimi skill status to find the next step.
Start the interview with dokimi skill create in JSON mode. Resume it the
same way if there are unanswered interview questions. Use each question
returned by Dokimi and save the sanitized reply using the exact field
label. Read AUTHORING.md and brief.md in the workspace.
Fill brief.md in place. Keep its exact headings, field names and table
headers. Follow the row examples on this page.
Record each verified rule, source revision, permission and uncertainty.
Use an approved fixture to reproduce the task without a skill. If you
cannot verify the failure, tell me which evidence is missing.
Show me the first failing step and ask me to confirm the scope and
Improvement target in brief.md. Check dokimi skill status again.
For a product or docs issue, propose one fix and a matched retest.
If we have an AI-Ready finding, include its ID and recheck plan.
For an investigation, list the next check and who can verify it.
Only for a skill, write realistic prompts and observable checks for
the normal case, a boundary and an unrelated control. Save them in
evals.json outside the skill folder. Draft SKILL.md, run the local
checks and show the offline cost preview from dokimi skill pilot.
Stop there. Report the files, open questions and next decision. Do not
send my inputs to evaluation providers or publish anything without
my explicit approval.
```

The product owner decides which evidence applies and what counts as success. If the agent cannot access a source, give it an approved excerpt or leave the claim open. Use sanitized examples even during the interview.

## Set up Dokimi

Use Git and Python 3.11 or newer. Start in an empty parent folder. These commands install from public `main` and keep the source, environment and workspace side by side. Installation needs internet access. Choose one shell and stay in it.

**Linux or macOS**

```bash
git clone --depth 1 --branch main https://github.com/intel/dokimi.git dokimi-source
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./dokimi-source/dokimi
dokimi skill create --help
dokimi skill status --help
dokimi skill pilot --help
```

**Windows PowerShell**

```powershell
git clone --depth 1 --branch main https://github.com/intel/dokimi.git dokimi-source
py -3 -m venv .venv
$env:Path = (Resolve-Path .\.venv\Scripts).Path + ";" + $env:Path
python -m pip install -e ./dokimi-source/dokimi
dokimi skill create --help
dokimi skill status --help
dokimi skill pilot --help
```

If any command is missing, confirm that `python -m pip show dokimi` points at this checkout and reopen the environment in your current shell. [Installation help](../installation.md#install-from-source)

## Try the example

[Download the ParcelBridge example ZIP](https://intel.github.io/dokimi/assets/parcelbridge-example.zip). The archive contains a fictional shipping skill, its three development prompts and a README.

If the download is unavailable, [start your own workspace](#start-your-own-product) with the example name, copy the two example blocks from the [walkthrough](create-skill.md) and run the checks from that workspace. Skip the extraction steps in that case.

Save the ZIP beside `dokimi-source`. It already contains the top-level directory. Make sure `parcelbridge-example` does not exist before extracting. Use these commands in either shell.

```bash
python -m zipfile -e parcelbridge-example.zip .
cd parcelbridge-example
```

You should see `evals.json` in this directory. Go straight to [the local checks](#check-the-draft-and-preview-cost). To start your own product afterwards, return to the parent folder and create a separate workspace.

## Start your own product

From the parent folder, choose a short lowercase name such as `parcelbridge`. Substitute your name for `parcelbridge` throughout the commands. Use a new destination for a new workspace.

```bash
dokimi skill create parcelbridge
```

Enter one sanitized answer per line. Each answer is saved to `brief.md`. An empty line or end of input pauses the interview. If you are copying the fictional example, pause at the first question and copy the example files into the scaffold.

Enter the workspace and check progress before deciding what to do next. If you already have a workspace, start here.

```bash
cd parcelbridge-workspace
dokimi skill status parcelbridge --root .
```

If the interview is unfinished, resume it from inside the workspace.

```bash
dokimi skill create parcelbridge --resume-from brief.md
```

Open the workspace in your agent or editor. Start with the interview and verification. The last two steps apply only if the owner chooses a skill.

| Step | Who does what | What to keep |
| --- | --- | --- |
| Interview | The owner describes a real request, the first decision, a failure and a similar task outside scope. The agent follows `AUTHORING.md`. | In `brief.md`, record the user, outcome, version, sources, permissions and next question. |
| Verify | Check each claim against approved product docs, examples or tests. Ask the owner to resolve conflicts and confirm scope. | A source and revision per decision, gaps and the owner's confirmation. |
| Choose a target | [Reproduce the task without a skill](#choose-what-to-improve) and agree on the first change to test. | The target, evidence and owner decision in `brief.md`. |
| Design skill cases if needed | Write prompts in users’ words. Give each an observable pass condition. Keep a separate set of unseen cases with an independent reviewer. | Development prompts and checks in `evals.json`. Keep the answer key outside the skill. |
| Draft a skill if needed | Explain when to use the skill, the decisions to make and when to stop. | `skills/parcelbridge/SKILL.md`. Share only the reviewed skill folder with the answering agent. |

Fill the scaffold `brief.md` in place. Keep its exact headings, field names and table headers so the evidence can be checked. Under `Owner-confirmed scope and date`, record who confirmed which scope and give the date as `YYYY-MM-DD`. For example, “ParcelBridge product owner confirmed v1 label purchase recovery on 2026-12-19.”

Here are example rows for the fictional ParcelBridge workspace. Replace the empty rows with your own verified evidence and case mappings.

**Source register**

| Source ID | Owner or authority | Link or path and section | Version, commit, or date | Supported claim | Allowed use or unresolved conflict |
|---|---|---|---|---|---|
| S1 | ParcelBridge API team | api-guide.md, Label purchase retries | v1 | An unchanged purchase can be retried with the original payload and key | Owner approved summarizing in the skill |

**Needs and evaluation**

| Need ID and priority | Task and observable outcome | Source IDs and skill section | Scenario and eval ID | Dev or holdout, plus control if applicable | Independent success checks | Gap or result |
|---|---|---|---|---|---|---|
| N1 / high | Recover an unchanged label purchase after a timeout | S1 / Recover a ParcelBridge label purchase | eval 1 | dev | Says the first purchase may have succeeded and requires the original payload and key for a retry | Awaiting pilot |

Map each development case to its numeric ID in `evals.json`. For the boundary and unrelated control, use `dev / boundary` and `dev / negative control` respectively. For held-out coverage, record the need with `Reserved by reviewer` in the scenario column and `holdout` in the case column. The reviewer keeps the held-out prompts and answer keys outside the authoring workspace and development evals.

For an agent-driven interview, [follow the JSON interview steps](create-skill.md). Read `artifacts.brief`, `data.field` and `data.question` from `skill create --json`. For progress, `skill status --json` reports `data.stage`, `data.blockers` and `data.next_step`.

## Choose what to improve

With the owner, replay the request on the current product **without a skill**. Use an approved test environment and an independent check of the result. Ask where the first failure occurs. Record the original build, expected and actual results, independent check and control under `Product baseline`. Record one value on the `- Improvement target:` line in `brief.md` and the reason under `Current state and next question`. For example, enter `- Improvement target: cli`.

| What did you observe? | Target | First change to test |
| --- | --- | --- |
| A command hides the next step or returns an ambiguous error | `cli` | Clarify help, exit status or output. |
| A tool hides a required argument or result field | `mcp` | Correct the tool description or schema. |
| A valid API call fails or an SDK default produces the wrong effect | `library` | Fix the implementation or API contract. |
| The operation works and a published example misleads users | `docs` | Correct the example and replay it from a clean installation. |
| The product works and users still need a recurring decision across steps | `skill` | Compare guidance against the working product alone. |
| The failure is unclear or evidence conflicts | `investigate` | Request a sanitized reproduction or resolve the source conflict. |

**ParcelBridge example.** Simulate a timeout after the server accepts a label purchase. If the CLI reports “failed”, try changing the output to “outcome unknown” with instructions to recover the original key. Check the purchase ledger after a retry. There should be exactly one purchase. Also try a changed address and an unrelated tracking request. If the SDK silently generates a new key even when given the original, fix the SDK first.

For a CLI, inspect saved UTF-8 help. For MCP, inspect a saved `tools/list` result. Run the applicable command.

```bash
dokimi tools inspect --cli help.txt --json
dokimi tools inspect --mcp inventory.json --json
```

Inspection highlights possible issues. To measure outcomes, [collect graded CLI or MCP trials](../tool-study.md#inspect-the-interface-and-collect-evidence) for the original and one edit as `base.json` and `edit.json`. Keep the tasks, model, repeats, budget and verifier fixed.

```bash
dokimi tools compare --baseline base.json --candidate edit.json --check --json
```

Check `data.gains`, `data.losses` and `data.new_overcalls`. Exit 0 can include a tie. Review regressions on exit 1 and incomplete evidence on exit 3.

For a **library**, [run an executable task](../coding-harnesses.md#plan-one-run-from-a-source-checkout) against each pinned revision with the same inputs and independent verifier. Check return values, errors and resulting state. [Record runtime evidence](../product-experiment-replay.md) when a specific backend matters. A successful import alone leaves the behavior untested.

Check which interfaces your installed Dokimi accepts. Run this with the Python environment that provides `dokimi`.

```bash
python -c "import json, importlib.resources as r; print(json.loads(r.files('dokimi').joinpath('schemas', 'tool_study.v1.json').read_text(encoding='utf-8'))['properties']['interface']['enum'])"
```

If the list includes `library`, [supply externally graded rows](../tool-study.md#supply-an-external-study) from the verifier. `tools collect` reads CLI and MCP traces only. Otherwise, compare the task results directly.

Reserve whole task families for the holdout before gathering evidence. For supported interfaces with several measured variants, use [`dokimi tools optimize`](../tool-study.md#decide-what-to-test-next) to select on training cases and review the winner on the holdout. If you revise it again, reserve fresh families.

### Verify a product fix with AI-Ready

1. For setup or delivery problems, [run `dokimi release check`](automation.md#ai-ready-release-checks) for the affected package and platform. Use a disposable environment for trusted quickstart commands.
2. For a library Usage task, [validate the checker](../coding-harnesses.md#validate-a-usage-checker-free) with `dokimi eval check ./evals --controls --mode host --json` on trusted host fixtures. The correct implementation must pass and a plausible mistake must fail. Run the approved task without a helper on each revision.
3. [Group the evidence and recheck the fix](../ai-ready-scorecards.md#publish-findings-and-recheck-a-fix). Run `dokimi scorecard findings` with the matching product, profile and records. Keep the finding ID, preview with `dokimi recheck` and `--dry-run`, then verify with fresh evidence. Get approval before any paid agent runs.

Save both revisions and results in the brief. If the fix resolves the need, stop. If a workflow decision remains, confirm it with the owner, set the target to `skill` and use the fixed product as the new baseline. To [measure a shipping helper](../coding-harnesses.md#measure-a-shipping-helper), compare the same tasks with `dokimi agent run` using `--arms base,assets` and `--helper NAME=DIR`. Keep the baseline workspace free of the helper.

## Check the draft and preview cost

Run these commands inside the workspace. Use your skill name in place of `parcelbridge`. Review each result before moving on.

**Existing draft** — Start in the directory containing your development `evals.json`. Use the skill’s declared name for the strict check and set `--root` to the directory containing the skill folder. In both the leak check and the pilot, pass the actual directory containing `SKILL.md`. For example, if the file is `parcelbridge/SKILL.md` beside your evals, replace `skills/parcelbridge` with `./parcelbridge` in those two commands. Quote paths with spaces. Keep the questions and results outside the skill folder.

Use an explicit `Use when` trigger in the frontmatter description for the strict check. Here is the example description.

```yaml
description: Use when developers need to recover a timed-out ParcelBridge v1 label purchase, including retries and address changes.
```

```bash
dokimi skill check --root . parcelbridge --strict
dokimi eval import evals.json --out questions.json
dokimi eval leak skills/parcelbridge questions.json
```

For the example, expect one skill, three imported questions, six judge checks and no flagged overlaps. The `lossy` note means the judge sees answer text alone. It does not indicate a dropped question. Investigate skipped cases or copied answers. A format check can pass on an unfinished draft. Review the content too.

```bash
dokimi skill pilot --skill skills/parcelbridge --questions questions.json --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 --out-dir results/pilot
```

The example plans six answers and 24 judge requests. Look for `Plan only`. No models are called and no result directory is created. This is a cost estimate. You still need a comparison to learn whether the skill helps. If you have a completed brief, [check the draft against its evidence and eval cases](../features/skills.md#check-a-product-skill-before-paid-evaluation) before requesting approval.

## Verify the handoff

Before connecting a provider, ask a second person or a fresh agent session to open the workspace with no chat history. Keep the review local. Try these checks.

| Scenario | What a reviewer should see |
| --- | --- |
| Resume the interview | The reviewer runs `skill status` and can name the next open question from `brief.md`, identify the owner and find a versioned source for each rule. Completed answers survive the handoff. |
| Check the grading | Pick one prompt. Score a correct answer and a plausible mistake by hand against each criterion. If both pass, tighten the check or ask the owner to clarify the rule. |
| Check the boundary and control | The boundary calls for a different decision. The unrelated request can succeed without product instructions. The skill folder contains neither the prompts nor the answer key. |
| Preview twice | The same inputs give the same request counts. Both previews stop at `Plan only` and leave the output path available. |

Record the revision, commands, counts, failures and next decision in the brief. If a step fails, fix that step and repeat it before requesting approval.

## Decide whether to run and what to ship

1. Show the owner the data that would leave the workspace, the two model routes and the estimate. If permission or budget is missing, save the next decision in the brief and stop.
2. Only after approval, follow [Run a paired skill pilot](../evaluating-treatments.md#run-a-paired-skill-pilot). Configure the approved provider credentials. For an approved estimate limit of one US dollar, append `--execute --max-usd 1.00` to the preview command. The budget check gates the estimate. Retries can increase the bill.
3. Read `results/pilot/pilot.md` with the owner. Check gains and losses against the actual answers, resolve disputed scores, and keep the control passing. Save the revision and decision in the brief. [Revisit the target](#choose-what-to-improve) if both answers expose a product issue. For a skill issue, change one instruction and repeat with the same cases and a fresh output directory.
4. Before distributing the skill, evaluate the chosen draft on unseen cases and [check whether the target agent selects it](../features/discovery.md). The pilot supplies skill text directly. Keep private notes, evals and reports out of the distribution.

For help, [search or open a public issue](https://github.com/intel/dokimi/issues) with a sanitized reproduction, your OS, the checkout revision and the failing step. Keep private inputs and credentials out of the issue.
