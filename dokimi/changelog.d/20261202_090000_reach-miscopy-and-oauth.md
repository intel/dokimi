<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo reach` no longer reports a miscopied token as a truncated file** — a token the model copied with a space, a dropped, a wrong or two swapped characters, or with its first characters missing, is matched to the one token it fits; the record gets `misread` and the scenario `recovered`, and the printout lists them. On Haiku 5.5 every `truncated` cell in a seven-repository run was such a miscopy. Earlier `truncated` cells can now read `loaded`: do not compare a reach run with one made before this release.
- **`repo reach` with the `claude-code` profile runs with an OAuth token login** — `CLAUDE_CODE_OAUTH_TOKEN` is now passed to the agent, as the `claude-cli` provider already passed it; before, every scenario failed with "Not logged in".
- **Execution ids of the `claude-code` profile changed** — `CLAUDE_CODE_OAUTH_TOKEN` joined its `env_allow`, so every id moved: re-run an existing `repo run` batch with this profile in a new directory, as resuming it is refused or re-runs everything.
