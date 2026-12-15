<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`report summary --format annotations` prints the claim counts of a `repo scan` document** — a `::notice title=repo scan::claims: 458 (ok 446, unresolved 12 (12 ignored), fail 0)` line comes first for that document, with `; baseline: <new> new fail, <known> known, <fixed> fixed` appended when the scan ran with `--baseline`, so the log of `repo-eval.yml`'s `repo scan` job holds the counts on every run, not only the artifact. A document of another kind, or a `repo scan` document with no `data.counts`, gets no such line; the other annotation lines are unchanged. The JSON summary's check row carries the two texts as `counts` and `baseline`.

### Changed

- **`repo-eval.yml` shows `repo-scan.json` and `validate.json` as the Source of its job summary rows** — the `validate` and `repo scan` jobs ran `report summary` on `$RUNNER_TEMP/<file>`, so the Source column held the runner's temporary path (`/home/runner/work/_temp/repo-scan.json`). They now run it from `$RUNNER_TEMP` and give the file name.
