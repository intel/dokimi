<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`dokimi memory` reads a paragraph of many lines in time linear in its lines** — the memory lint joined the blanked paragraph above for every line and scanned it again, so `"word `a` word\n" * 2000` took 0.49 s, 3.7 times what 1000 lines took. It now keeps the start of the paragraph and the offsets it needs as it goes, with the same output.
