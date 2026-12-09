<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill novelty probe` and `analyze` exit 1 after an answer or grade call that raised** (#1598) — such a call was an errored run and nothing more: the command wrote its result and exited 0. The run is still errored and stays out of the 2×2, and the result is written as before; the command then names `N answer/grade call(s) failed` with the last error and exits 1, as for a failed wording call. A reply that names no verdict, is no JSON, is cut at the output ceiling or is an empty answer is not a failed call and exits 0 as before. The saved files are unchanged (`docs/skill-novelty.md`, `docs/quickstart.md`).
