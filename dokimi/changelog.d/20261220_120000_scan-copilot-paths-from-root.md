<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a relative path in `.github/copilot-instructions.md` or a `.github/instructions/**/*.instructions.md` from the root only.** Those files apply to the whole repository, yet a name both the root and `.github/` hold, such as `AGENTS.md`, resolved to the `.github/` file, so deleting the root file passed `--fail-on fail` and `--baseline`. The claim now names the root file, so once that file is gone `--baseline` fails the claim as `fail_regressed` (its baseline match left the tree), even though the bare name falls back to the `.github/` file. A name only `.github/` holds is `ok_suffix` (`workflows/ci.yml`) or `ok_basename` (`dependabot.yml`) instead of `ok` (#2073).
