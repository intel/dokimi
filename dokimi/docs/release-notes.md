<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Release notes and upgrades

Read the notes for the version you are installing to see what changed. Each GitHub Release links to its tag and release files. The changelog has the full entries by version, including breaking changes, changed defaults and removed commands. [GitHub Releases](https://github.com/intel/dokimi/releases) · [Changelog](https://github.com/intel/dokimi/blob/main/dokimi/CHANGELOG.md)

Upgrading can change command names, options, defaults and evaluation scores. Check the `Breaking`, `Changed` and `Removed` entries for every version you are skipping. Keep the same Dokimi version for saved runs you plan to compare.

To upgrade, run the following with the Python interpreter where Dokimi is installed.

```bash
python -m pip install --upgrade dokimi
python -m dokimi --version
```

The documentation is built from `main`. For commands in a specific release, use that installation's `python -m dokimi --help` and the documentation in its GitHub tag. [Installation](installation.md) · [Versioning policy](releasing.md)
