<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A skill folder that cannot be listed is refused by the skill arm's link check, not left unchecked** — `check_skill` walked the skill without an `onerror`, so a link out of the skill inside a hidden or vendored folder, or any folder under `__pycache__`, it could not list (mode `0o111`, non-root) went unchecked, and `build_plugin` then failed in the copy with a `shutil.Error`. `check_skill` and `build_plugin` now raise a `ValueError` naming the folder before the copy, from the link check and from the loop check. A folder `load_skill` already refuses keeps its error (#1479).
