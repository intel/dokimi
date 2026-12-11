<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill shorten` and `skill novelty analyze` exit 1 after a retention adjudication call that raised** (#1773) — `RetentionOracle` answered `absent` with method `error` and counted the call in `llm_errors` whether it raised or its reply named no verdict, and both commands exited 0. The verdict and `llm_errors` are unchanged; the oracle now also keeps the notes of the calls that raised in `failed_calls`, and the command writes its result, names `N retention call(s) failed` with the last error and exits 1. A reply that did not parse or named no verdict is not a failed call and exits 0 as before (`docs/skill-novelty.md`).
