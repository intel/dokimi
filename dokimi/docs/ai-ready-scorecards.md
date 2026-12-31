<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# AI-Ready scorecards

A card reports the checklist level and release gate for one delivery profile.
A profile fixes the release, package type, OS, architecture, device, and
starting state. Give each component its own card if the repository ships
multiple independently tested layers.

1. Run the [four free delivery checks](start/automation.md#ai-ready-release-checks).
2. [Validate the executable checkers and measure weighted coverage](coding-harnesses.md#validate-a-usage-checker-free).
3. [Run the same tasks across the coding agents](coding-harnesses.md#ai-ready-coding-agent-test)
   and [measure each shipping helper](coding-harnesses.md#measure-a-shipping-helper).
4. [Scan AI recommendations and record cited pages](start/experiments.md#ai-ready-visibility-scans).
5. Build the JSON and Markdown card with `dokimi scorecard build` [free].

```bash
dokimi scorecard build Example --profile '1.0 wheel Linux x64 CPU' \
  --release results/release-check.json --coverage results/coverage.json \
  --agents results/agents/agent-run.json --choice results/choice.json \
  --out-dir results/card --json
```

The Markdown card links all twelve actions to the available evidence. The
`ai_ready_scorecard.v1` artifact includes the profile, component, observation
time, action records and fixes for a store that retains prior cards. The time
comes from the supplied Choice scan when available and the build otherwise. Put
the card and its evidence under the same parent directory so their Markdown links
keep working when you move that directory. Pass earlier scan records with
`--previous-choice` to measure topical authority across consecutive quarters.
Action 12 links the current scan and the prior-quarter scan it selected.
For Action 12, list the product owner's URL prefixes in the Choice answer
key's `owner_sources` array, for example `["https://example.org/docs",
"https://github.com/example/project"]`. A citation matches the host or a
subdomain and the same path or its descendants. A live scan refuses invalid
prefixes before model calls. A saved scan without usable owner sources leaves
Action 12 OPEN.
If using `--component`, label Usage tasks with `metadata.component` and Choice
questions with `component`. The build rejects a component absent from both
the current agent and Choice evidence. Supply release and coverage files
scoped to that component. If the agent artifact names a profile, it must match
the card's profile.

## Publish findings and recheck a fix

Use `scorecard findings` [free] with the release and Choice records that
support a card. Start with a JSON object containing `product` and `profile`.
Include `component` for a component card and use a release record scoped to
that component.

```bash
dokimi scorecard findings ./observations.json --release results/release-check.json \
  --agents results/agents/agent-run.json --choice results/choice.json \
  --out-dir results/findings --issue-drafts --json
```

Failed release items become blockers. Inconclusive release and Choice
checks go to the harness and environment section. Findings from Choice group
answers by question, mode and failed check. Each finding shows the number of
affected draws, a sample answer where available, and the source record.
Keep that record with the findings. The Markdown report links to local evidence
relative to its output directory where possible. When a legacy record has no run date,
findings use the evidence file's modification date.

Add a `findings` array for observations from agent sessions or other evidence,
or to enrich an extracted finding using its recorded signature. Each observation
includes a stable `signature`, action, type, severity, symptom, location, cause,
owner, status, proposed `fix`, `done_when` and `badge_effect`. Supply `scope`
with the planned `total`, affected session IDs in `sessions`, `profiles` and
`agents`. For a published aggregate, provide `affected` and an empty `sessions`
list in one observation. Supply `evidence` with the `checker` record path, the `checked` date
and the `transcripts` links. `repro` and `retest` are arrays of command arguments.
The format for the resulting report is `findings.v1`.

```bash
dokimi scorecard findings ./observations.json --out-dir results/findings --issue-drafts --json
dokimi scorecard build Example --profile '1.0 wheel Linux x64 CPU' \
  --findings results/findings/findings.json --out-dir results/card
dokimi recheck F-0123456789AB --findings results/findings/findings.json --dry-run --json
```

The report groups observations with identical signatures and counts each
affected session once. Within one report, observations for the same signature
must agree on whether the finding is closed. Use `--previous` to compare against
the preceding report for the same product, profile and component. The scope
gives the profiles of the current observations. A fresh release or Choice record can verify a finding when
the release item or all affected model, phrasing and repeat combinations pass.
For hand-authored findings, provide an explicit `fixed` or `verified`
observation and its retest evidence. A matching recorded failure prevents
a closed observation from replacing the finding. Editing an open finding's
remediation retains the cells still pending a retest. An open blocker can
fail the corresponding card action. Harness and environment findings appear
in their own section and are excluded from the card gates.

Pass `--agents` with the `agent-run.json` used by the card to group agent
failures by task, arm and checker outcome. A profile named in an agent record
must match the findings profile, including when supplied to `recheck`. Each task,
agent, model, arm and repeat combination can appear only once in the selected
component or whole record. When the session includes a
supported transcript, the finding names the last file read in that trace.
To attach a more specific cause, add an observation with `agent_evidence`
with `tasks`, `verdict` and an optional exact `reason`. The result counts the
selected task sessions and uses up to three available transcripts. A `PASS`
selector on a fixed or verified observation requires evidence for every selected
task and a pass from every selected session. Ambiguous archived repeat slots
cannot verify a finding. An earlier open finding stays open
while re-test evidence is pending.

`--issue-drafts` writes local issue titles and bodies for open blockers and major
findings in a `cli_output.v1` record. For a finding with an evidence selector,
the report shows a dry-run command to run beside `findings.json` and names the
input for a live re-test. Use `--evidence` to check the finding against a fresh
artifact for free.
Use `--release-spec` [free] to execute all release items matching the finding's
action and item name. Use `--answer-key` and `--judge` [paid] to rerun the affected
Choice draws. For web draws supply the provider's `--web-route` and
`--web-key-env PROVIDER=ENV`. JSON live
Choice retests include the measured model and web request counts.
Run an agent finding [paid] with its original task catalog, runner mode and model route.
The command runs the task's checker controls and the recorded agent, model, arm
and repeat combinations. Supply the matching `--helper NAME=DIR` for a helper arm.
Use the resulting `agent-run.json` as evidence for the selected finding.

```bash
dokimi recheck F-0123456789AB --findings results/findings/findings.json \
  --tasks ./tasks --mode host --route bedrock --out-dir results/recheck --json
```

Run one delivery check against the current profile with the command below.

```bash
dokimi recheck F-0123456789AB --findings results/findings/findings.json \
  --release-spec ./release-spec.json --json
```

To run a trusted finding's stored retest, omit `--dry-run`. `--cwd`
sets its working directory and `--pass-env` passes a required environment
variable by name. Repeat `--pass-env` to pass multiple variables.
Exit 0 means the retest passed or printed a dry run, 1 means
the retest failed, 2 means invalid input and 3 means the retest was inconclusive.

Preview GitHub issues with `scorecard export-findings` [free].

```bash
dokimi scorecard export-findings --findings results/findings/findings.json \
  --repo organization/project --json
```

Issue bodies name local evidence as text relative to the directory holding
`findings.json` and keep web evidence as links.
Review the draft bodies and evidence links before passing `--publish` with an
authenticated GitHub CLI. Publication includes open product blockers and major
findings. A retry skips issues with the same finding ID in the title, including
closed issues. The command exits 3 if it cannot confirm publication.

## Release rules

A level is reached when every action through that level has passing evidence.
A coverage report without both-control evidence, or with no weighted coverage, leaves Action 5 OPEN.
A failing release action gives RED. Incomplete release evidence keeps the
release OPEN. When the release actions pass, Choice below 8.5 or unavailable
gives YELLOW, and a completed web Choice of at least 8.5 gives GREEN. The build exits 0
whenever it writes a card, including a RED card, and 2 for invalid inputs.
A Choice record with training answers and no web scan leaves Action 8 NOT RUN:
the row gives the training-only figure and links the record, and, except on a
pilot card, the badge says `Choice NOT RUN`.
For each helper comparison, the Action 7 row gives the Usage difference, the base
and helper Usage, and each arm's passes over the pairs scored in both, leaving out
what the record does not hold.

## Rebuild the November 2026 pilot

```bash
dokimi scorecard build --pilot /path/to/pilot --profile sklearnex \
  --out-dir results/sklearnex-r2
dokimi scorecard build --pilot /path/to/pilot --profile toolkit-manager \
  --out-dir results/toolkit-manager-r2
```

Pilot badges preserve the historical weighted checker-success Usage and
training-only Choice. The action table shows the v1.5 scoring evidence and
labels missing observations. The archived sklearnex export lacks raw Round 2
transcripts and answers. It preserves checker verdicts and rubric totals, and
the pilot report preserves the aggregate Choice counts. The toolkit-manager
archive contains sessions and training-only answers. Infrastructure gaps and
unavailable web search are recorded in the card.

Run `pytest tests/test_scorecard_build.py` after changing a scorecard gate.
Run `pytest tests/test_scorecard_findings.py` after changing findings or re-tests.

## Import a Sandbox v0.4 scan

Use `scorecard import-sandbox` [free] with the saved scanner JSON and the
manifest used for that scan. Both files must give the same product name as a
string. Run it once per delivery profile.

```bash
dokimi scorecard import-sandbox ./scorecard.json ./manifest.yaml \
  --profile ubuntu24-xeon-py312 --out results/release-check.json --json
```

Pass the resulting release record to `scorecard build` and `scorecard findings`.
It contains the selected profile's checks and the checks shared across profiles.
A failed check fails its action. Missing, inconclusive or unrun checks keep the
action open unless a check already failed. Warnings remain visible as minor
findings and can coexist with a passing action. If a failed check and a
warning share a name, each gets its own finding. A re-check returns exit 1
while the selected warning persists. Keep the source scan for the JSON pointers recorded on each imported item alongside its `source_verdict`
(`PASS`, `FAIL`, `WARN`, `NOT RUN`, or `INCONCLUSIVE`). The importer omits
diagnostic text and raw evidence because those fields can contain environment
details or secrets.

Profiles marked `badge: false` produce diagnostic cards with
`badge_eligible: false`. When present in a release record or card,
`badge_eligible` is a boolean. Usage and Choice still require their own evidence.
The command exits 0 when it writes the record and 2 on invalid input or write
failure.

Re-test with `pytest tests/test_scorecard_sandbox.py`.
