<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` says that a glob starts with a declared dependency, as it says for a path.** A glob that matches nothing and whose first part is a project `pyproject.toml` declares (`` `numpy/random/*.py` `` with `dependencies = ["numpy"]`) now ends its reason with `numpy is a dependency declared in pyproject.toml ([project].dependencies), so this is likely a path in that package` and carries the same `dependency` field as `` `numpy/random/` ``, so `dependencies = "ignore"` in `scan.toml` settles it too. A glob whose first part the tree holds, holds a wildcard, or a `.gitignore` or build rule explains keeps its reason (#1742).
