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
comes from the supplied Choice scan when available and the build otherwise. Preserve
the linked records alongside each card. Pass earlier scan records with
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

A level is reached when every action through that level has passing evidence.
Coverage reports with invalid `needs` labels leave Action 5 OPEN.
A failing release action gives RED. Incomplete release evidence keeps the
release OPEN. When the release actions pass, Choice below 8.5 or unavailable
gives YELLOW, and a completed web Choice of at least 8.5 gives GREEN. The build exits 0
whenever it writes a card, including a RED card, and 2 for invalid inputs.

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
