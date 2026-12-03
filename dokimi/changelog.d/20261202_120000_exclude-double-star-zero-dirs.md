<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **An exclude pattern's `**` now matches zero directories in a golden manifest** — `docs/**/draft.md` was matched as `docs/*/draft.md`, which needs a directory between `docs/` and `draft.md`, while the include side already matches zero. So `docs/draft.md` was selected by the include and kept by the exclude. It is now excluded, as is `**/draft.md` for a file at the root. A `*` in an exclude pattern still crosses `/` as before, and a pattern with no `**` selects the same documents as before.
