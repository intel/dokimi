<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a relative path in `.claude/CLAUDE.md`, `.claude/rules/`, the root `.cursor/rules/`, `.clinerules/`, `.roo/rules/`, `.roo/rules-<mode>/` and `.windsurf/rules/` from the root only, as it does for the Copilot instruction files.** A name both the root and the file's directory hold, such as `AGENTS.md`, resolved to the file beside it, so deleting the root file passed `--fail-on fail` and `--baseline`. The claim now names the root file and is `fail_regressed` under `--baseline` once that file is gone; record the baseline again, since an older one still holds the file beside. A name only the file's directory holds is still found (`ok_suffix` or `ok_basename`). New failures: a path that was relative to the file and whose first directory the root also has (`docs/guide.md` meant as `.claude/docs/guide.md`), a `../` path written relative to the file, and, against an older `--baseline`, a path or command that resolved only from the file's directory (after a `cd` into a directory beside it, or through a symlinked directory there). Write each path from the root (`.claude/docs/guide.md`) (#2207).
