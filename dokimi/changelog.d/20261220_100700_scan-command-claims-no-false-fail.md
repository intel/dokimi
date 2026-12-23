<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` no longer fails guidance that still works because of a command claim.** A module that changes form (`pkg/tool.py` to `pkg/tool/__main__.py`, also for `pytest --pyargs`) is the same module for `--baseline`, not a `fail_regressed` claim. In a shell fence with `$ ` prompts, a line after the first prompt that has none is pasted output, not a command (`tests/test_old.py .... [100%]` after `$ pytest`). A path of a command that leaves the tree (`pip install -e ../dpctl`, `bash ../other/setup.sh`) and a script by its path with no extension (`./build/app`) are `unresolved`, not `fail`. `python -u gen.py in.txt` and `python -mtools.gen` are read, and `-f` of `mamba` and `micromamba` `install` and `create` is a file (#2076).
