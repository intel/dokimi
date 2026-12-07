<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` counts the claims the gate cannot protect** (#1715) — `counts`, `by_file`, `by_kind`, `by_source` and `summary.claims` gain `basename` and `suffix`: how many of the `ok` claims are `ok_basename` (a bare name that matched a file elsewhere in the tree) and `ok_suffix` (a path found only below a directory the text does not name). `ok` still counts them, and each key is absent when none applies. The console line reads `ok 2 (1 by bare name)` (`ok 5 (3 by bare name, 2 by suffix)` with both) and `report summary` shows `claims.basename 1`. The job summary lists these claims (file, line, the claim and the file it matched) in a collapsed `<details>` block, and `report summary --format json` carries them as `by_name` on the check. Verdicts, exit codes and annotations do not change.
