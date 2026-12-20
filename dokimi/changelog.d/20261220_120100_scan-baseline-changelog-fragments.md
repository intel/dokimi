<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan --baseline` does not fail a release on the changelog fragments it deletes.** The fragment directory is read from the root `pyproject.toml` (`[tool.towncrier]` `directory`, `[tool.scriv]` `fragment_directory`) or `towncrier.toml`; a claim that resolved at the baseline to a file directly in it (not a README or the configured template) and resolves nowhere now stays `unresolved` with the note `a changelog fragment of changelog.d/ (pyproject.toml [tool.towncrier] directory), which a release deletes`, instead of `fail_regressed`, and `referenced_unscanned` no longer lists those fragments as docs to add under `guidance.also_scan`. With no explicit directory key nothing changes (#2112).
