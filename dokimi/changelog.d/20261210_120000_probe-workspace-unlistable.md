<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo reach` and `repo skill-reach` remove the probe workspace when the agent left an unlistable directory in it** — the probe base (`repo reach`, `repo skill-reach`) and the shadow directory (`repo reach`) were removed with `shutil.rmtree(..., onerror=retry_writable)`, which only sets the write bit of a file: a directory the agent left at mode `0o000`, `0o111` or `0o555` stayed on disk, and nothing was raised or logged. They now use the shared `remove_tree`, which makes each directory searchable and writable first and logs the path and the reason of a tree that still stays; it still never raises.
