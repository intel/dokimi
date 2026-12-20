<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` checks the files an install command reads.** In `` `pip install -r environments/towncrier.txt` `` and `` `conda env create -f environments/dev.yml` `` the file is a `path` claim, also for `-c`/`--constraint`, a local `-e`/`--editable` path other than `.`, `python -m pip install`, `uv pip install`, the files of `uv pip sync` and `pip-sync`, and `mamba` and `micromamba`; `-f`/`--file` of `env create` and `env update` and `--file` of `install` and `create` for conda. Renaming such a file gave no claim, so it passed `--fail-on fail`; now it is `fail`, and `fail_regressed` with `--baseline`. A bare name in these positions (`pip install -e pkg`, `pip install -r requirements`) is a claim too. A URL, `$VAR`, `<placeholder>` and an absolute path give none, and so does the value of an option of `uv pip sync` or `pip-sync` such as `--python 3.12` or `--refresh-package numpy`, while a flag before the file (`pip-sync --dry-run env/a.txt`) does not hide it (#2076).
