<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A document named by the last part of an include pattern is found on Python 3.11 and 3.12 also in a directory that cannot be listed.** `select_docs` looks that name up, as `Path.glob` does from Python 3.13, instead of leaving the document out and counting the smaller set against `min_docs`.
