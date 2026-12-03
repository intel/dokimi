<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`skill novelty analyze|probe` and `catalog novelty` take `--cli-preset claude`, which sets every role in one flag** — on `claude-cli` the answerer is `haiku`, the extractor `opus` and the judge `sonnet`, three different models, in place of six provider and model flags. When `codex login status` reports a sign-in (no model call), the judge moves to `codex-cli` with the `model` set in Codex's own `config.toml`, a vendor other than the answerer's and the answer key's. The run prints the roles and each validity warning that remains, with its reason. Role flags beside the preset are refused.
