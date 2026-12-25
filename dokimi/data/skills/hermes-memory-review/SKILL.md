---
name: hermes-memory-review
description: Use an owner's correction or changed Hermes notes to draft a reviewable edit to profile or wiki memory. Preview the cost, protect named pages, and skip the model call when there is no new evidence.
platforms: [linux, macos]
metadata:
  hermes:
    tags: [memory, dreaming, cost, dokimi]
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Preview changes to Hermes memory

Set `HELPER` to the installed [scripts/dream.py](scripts/dream.py). Use POSIX and
Python 3.11+ with Dokimi on PATH, or set `DOKIMI_CLI` to its checkout's cli.py.
Use a private working directory (`RUN`) outside the profile. Snapshots and
proposals contain memory contents.

**Capture the active backend.** For built-in file memory, run
`python "$HELPER" freeze hermes "$PROFILE/memories" "$RUN/before"`.
For the community dreaming provider, use
`python "$HELPER" freeze hermes-wiki "$PROFILE/dreaming" "$RUN/before"`.
The first layout reads MEMORY.md and USER.md. The second reads index.md and
Markdown under notes/ and wiki/. It excludes transcripts. Capture again into
a fresh `$RUN/current` directory when comparing observations.

**Select evidence.** Put the owner's correction in a UTF-8 note. Pass host-relative
paths to `--scope`, including any pages needed to resolve references. Omit
`--scope` for full context when dependencies are uncertain. Preview and propose reject an
explicit scope containing an unknown path. `--protect` checks
byte retention independently of what the model sees.

**Price and propose.** This example updates a wiki routing page using a backup
desk reference and protects the glass exception. Choose the model and spend cap
for this run. Keep the same inputs and output token limit in both commands.

```console
python "$HELPER" preview "$RUN/before" "$RUN/current" --if-changed --scope wiki/routing.md wiki/backup.md --protect wiki/glass.md --note-file "$RUN/event.txt" --model "$MODEL" --max-output-tokens 1024
python "$HELPER" propose "$RUN/before" "$RUN/current" --if-changed --scope wiki/routing.md wiki/backup.md --protect wiki/glass.md --note-file "$RUN/event.txt" --model "$MODEL" --max-output-tokens 1024 --max-usd "$CAP" --out "$RUN/plan.json"
```

An unchanged snapshot **with fresh evidence** still calls the model on propose.
For a check with no new evidence, omit `--note-file`. With identical snapshots,
`--if-changed` then returns zero calls and creates no plan. This on-demand
workflow leaves the provider's background schedule independent.

**Review in host paths.** Read `data.source_operations` in the propose output.
Each operation includes its `source_path` when either snapshot maps the topic
to a host page, including pages a proposal would restore.
A null source path means the generated MEMORY.md or a new topic without a
known destination. Review those operations before choosing where they belong.
Report the cost, verdict and changed host paths. For a requested live edit,
check that each destination still matches the current snapshot, including that
a page to be restored is still absent. On drift, recapture and re-evaluate.
Apply reviewed edits through the active Hermes memory tool, keeping USER and
MEMORY entries distinct. A proposal by itself changes no live files.
