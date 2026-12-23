<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` reads the files a `python script.py` command is given.** In `` `python tools/show.py data/config.yaml` `` the config is a `path` claim, resolved as the script is (also after a `cd`); it gave no claim, so deleting it passed `--fail-on fail`, with `--baseline` too. A word that starts with `-`, directly follows an option (`--event pr`, `--output /tmp/out`), is absolute, a URL, an expansion or a placeholder gives none. A file the tree lacks is `unresolved`, not `fail`, since the command may write it, and `--baseline` fails one that resolved there and is gone as `fail_regressed` (#2076).
