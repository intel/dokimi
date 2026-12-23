<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` checks a script a command runs by its path.** In `` `ci/build.py --system wheel` ``, `` `./ci/check.sh` `` after a `cd`, or a shell fence line `bash -e ci/check.sh` or `sh ci/test.sh`, the script is a `script_path` claim, resolved as the one of `python X.py` is, and `fail` once the file is gone from a directory that exists. It gave no claim, so deleting the script passed. A first word with no `/`, a directory, a glob, an absolute path, a virtualenv's executable (`.venv/bin/python`), an expansion and `bash -c`, `bash -s` and `bash -` (which read a command or stdin, so the word after them is an argument) give none, and the value of `-o`, `-O`, `--rcfile` or `--init-file` is skipped (`bash -O extglob ci/build.sh` claims `ci/build.sh`), and `bash -e ci/check.sh` in a code span is a claim as it is in a fence, and a code span of one word stays a `path` claim (#2076).
