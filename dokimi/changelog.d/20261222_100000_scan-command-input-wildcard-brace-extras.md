<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` still checks the type of each brace alternative of an install file, a script or a `sphinx-build` source when another alternative is a wildcard that matches nothing, and strips `[extras]` only from the operand of `-e` and `--editable`.** `pip install -r configs/{a,b*}.txt` is `fail` when `configs/a.txt` is a directory, as `configs/{a,b}.txt` is; `pip install -r 'env/requirements[dev]'` reads no `env/requirements`, so a tracked file of that name no longer fails for the missing one (#2076).
