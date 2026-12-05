<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- `catalog check` skips a bare path explicitly described as a generated output or an absent bundled file. It still checks a separate instruction to read the same file.
- Catalog checks skip bare parent-directory notation and recognize an explicitly prohibited bare interactive install command.
