<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Eval report Q&A with a null difficulty no longer crashes** — questions without a difficulty now sort first, ahead of text or integer levels (both allowed by `questions.v1.json`), instead of failing the report.
