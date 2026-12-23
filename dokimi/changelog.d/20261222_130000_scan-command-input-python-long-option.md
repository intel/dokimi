<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads the script or module after `python --check-hash-based-pycs MODE`.** The long option takes its value as the next word, which was read as the script, so `python --check-hash-based-pycs always tools/gen.py`, `python --check-hash-based-pycs always -m pkg` and `python --check-hash-based-pycs always -m pip install -r env/a.txt` gave no claim and deleting the script, the entry point or the requirements file passed `--baseline --fail-on fail` (#2076).
