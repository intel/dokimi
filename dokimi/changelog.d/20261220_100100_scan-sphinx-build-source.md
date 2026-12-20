<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` reads the source directory of a `sphinx-build` command.** In `` `sphinx-build -M html docs/source docs/build` `` (a code span or a shell fence) `docs/source` is a `path` claim, `fail` when the tree lacks it, since the command only reads it; the output directory `docs/build` gives none. Changing `docs/source` to `docs/sourcez` in the guidance gave no claim, so it passed `--fail-on fail`. The long options that take a value (`--builder html`, `--conf-dir`, `--jobs`) are skipped as `-b` is, and a bare name such as `docs` is the source directory too (#2076).
