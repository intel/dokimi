<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`guidance.instructions: all` no longer selects a `CLAUDE.local.md` below a skills directory** — the `?*.md` globs of `.claude/skills/`, `.codex/skills/` and `.agents/skills/` matched it, against the contract's "minus the local-private ones". The manifest now carries the base names those three globs leave out (`Rule.excluded_names`), and every reader of `guidance_globs` (`repo scan`, `repo run`, `repo reach`, the arms' guidance history) selects through one helper that applies them. A path a `guidance.globs` entry names stays selected. So `guidance:none`, `guidance:as-skill` and `guidance:rev:` arms now leave such a file in the workspace, and an arm that installs a skill of that name is refused as already shipped: `repo run` cells of a repository with one are not comparable with earlier runs (#1931).
