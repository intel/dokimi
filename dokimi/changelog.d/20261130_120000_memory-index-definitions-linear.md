<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`memory lint` of an index with thousands of reference definitions no longer takes minutes** — it joined the lines of the paragraph for every definition to look for a closing title, and walked back to the start of the paragraph for every line: an index of 2000 lines `[li]: fi.md` took 14.5 s, 8 times what 1000 took. Each title is now read line by line and the paragraph start is tracked down the text, so the time doubles when the index does. The links and definitions found are unchanged.
