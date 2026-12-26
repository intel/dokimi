<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Reject dangling cache links.** Repository and build cache paths that name or pass through a dangling symbolic link now exit 2 and identify the link.
- **Keep canary values free of test markers.** Generated canary values are retried if they contain a word that identifies them as test data.
