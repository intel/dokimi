<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks the type of every brace alternative of an install file or a `sphinx-build` source, and reads `docs/` and `./docs` as the bare name `docs`.** `pip install -r configs/{a,b}.txt` is `fail` when `configs/a.txt` is a directory, not only when the last alternative is; `sphinx-build -b html docsz/ _build` and `./docsz` are `fail` when no `docsz` exists and no `.gitignore` rule, build rule or declared dependency explains it, as `docsz` is (#2076).
