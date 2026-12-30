<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a path brace written with blanks.** `` `pkg/{a, b}.py` `` gave no claim, so the scan passed with `pkg/b.py` gone, while `` `pkg/{a,b}.py` `` failed. Blanks after the `{` or a comma and before a comma or the `}` are now dropped before the path is read, also in a bold name at the head of a list item (`**build.{sh, bat}**`), and the claim keeps its text as written. A blank anywhere else still makes the span no path. Guidance whose stale paths were unseen this way can fail `--fail-on fail` now (#2130).
