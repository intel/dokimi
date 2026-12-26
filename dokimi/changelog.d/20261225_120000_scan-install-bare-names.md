<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` fails a bare name an install command reads that no file has.** `pip install -r requirementsz` beside `requirements.txt` was `unresolved`, so `--fail-on fail` exited 0; it is `fail` now, also for `-c`, `-e pkgz`, the files of `uv pip sync` and `pip-sync`, `conda env create -f environment.yml`, and a name written `./reqs.txt` or `pkgz/`. A name that a `.gitignore` rule, a build rule or a declared dependency explains stays `unresolved`. Guidance that creates the file or the checkout before it installs it (`git clone`, then `pip install -e foo`) fails too: ignore that claim with an `[[ignore]]` entry of `scan.toml` (#2257).
