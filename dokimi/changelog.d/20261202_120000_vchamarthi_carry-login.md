<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo reach`, `repo skill-reach` and `repo run` `--carry-login`: probe with your own sign-in, and nothing else of yours.**
  The probe gives the harness a fresh config dir, so a Codex signed in with `codex login` had no bearer there and
  every scenario failed 401 "Missing bearer". `--carry-login` copies only the login file (`auth.json`, from
  `$CODEX_HOME` or `~/.codex`) into the run's own CODEX_HOME, owner-readable; config, skills, memory and guidance
  stay out. For Claude Code it forwards `CLAUDE_CODE_OAUTH_TOKEN`. A missing or unreadable login, or a credential that wins over it (`CODEX_API_KEY`,
  `ANTHROPIC_API_KEY`) set in the shell or in the profile's `env_set`, is a usage error before any run. A Codex token refresh that lands in the
  run's copy is written back to the original (0600, atomic, under a file lock shared with other `dokimi` runs, so two runs refreshing the same login do not overwrite each other) before the copy is removed. The output's `harness.isolation` records `login: isolated` (the default) or `login: carried` with the
  note "login carried, settings not"; the default note says only that the config dir is fresh and the profile's
  `env_allow` variables are passed.
  In `repo run` the token goes to the agent's container by name only, the copied file is removed from the cell's
  kept config dir once the agent exits, and each cell's `meta.json` carries the same `isolation` record.
  A carried login is part of a batch's execution id, so resuming a batch with the flag switched does not reuse
  the other mode's cells. The probes remove the copied file from a kept fixture (`--keep`), and a carried reach
  run gets a fixture HOME so your own `~/.agents/skills` stay out.
  The sign-in preflights (probe and `repo run`) drop the copy too, and a refresh they cause is written back; the
  write-back never follows a link planted in the config dir, and a failed write-back after the agent ran is noted in
  the cell's `trace_errors` instead of losing its grade and charge.
