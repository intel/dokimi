---
name: dokimi-hermes-dream
description: Use when updating Hermes memory from new evidence or estimating the cost of a Dream pass with Dokimi.
---
<!-- Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0 -->

Use the active profile's memory backend. For Hermes file memory use layout `hermes` and its `memories/` directory (MEMORY.md and USER.md). For the community `dreaming` wiki provider use `hermes-wiki` and its `dreaming/` directory (index.md, notes/ and wiki/). These are different stores. The wiki export excludes session transcripts. A journal from the separate `dreamer` plugin requires its own adapter.

Locate `scripts/dream.py` under this installed skill. Run the following with the Python environment that can run Dokimi. The helper uses `dokimi` on PATH or `DOKIMI_CLI=/absolute/path/to/cli.py`. Choose a private experiment directory outside the profile.

```console
python "$HELPER" freeze hermes "$PROFILE/memories" "$RUN/before"
# At the next observation, or after the user-requested native memory change
python "$HELPER" freeze hermes "$PROFILE/memories" "$RUN/current"
python "$HELPER" brief "$RUN/before" "$RUN/current" --scope MEMORY.md
python "$HELPER" diff "$RUN/before" "$RUN/current" --protect USER.md
```

Use scope only when the dependencies are known. Include USER.md if the decision depends on a user preference. Wiki scope uses the provider's original paths, such as `wiki/routing.md`. A missing scope selects full context. The brief reports selected and full payload bytes locally. Skipping unchanged files can reduce input; the provider's cache and output tokens determine the price.

To preview a proposal, replace `brief` with `preview` and add `--model "$MODEL"`. To request a paid run, use `propose` with that model, the user's budget `--max-usd "$CAP"`, a new `--out "$RUN/plan.json"`, and any `--note-file` or `--protect` flags used for the preview. Preview and propose require Dokimi with `memory dream` (#1935). They operate on a generated Markdown index and frozen topic copies. The plan contains private memory. To compare full and scoped plans use identical snapshots, evidence, protected paths and model, and omit `--scope` for full.

Report the evidence for the proposed edit, any protected-path failure and the actual run cost if supplied. Map topics back through current/manifest.json. For a requested live update, use the active Hermes memory tool with the exact original entry, keeping USER and MEMORY targets distinct. A proposal on the generated index has no corresponding edit to the host's index. The skill runs on demand; the community provider schedules its own background Dream passes.

For an incremental pass, add `--if-changed`. The helper checks a byte-level diff locally and returns `skipped`, zero calls and zero spend when both snapshots match and there is no new evidence. An explicit request to consolidate existing notes can still proceed. For long rewrites, pass the same `--max-output-tokens` to both previews and proposals.
