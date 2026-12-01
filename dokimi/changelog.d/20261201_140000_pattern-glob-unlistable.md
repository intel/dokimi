<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A pattern a command expands over a tree refuses a directory it has to list and cannot** — `trace consistency --arm LABEL=GLOB`, the session paths of `trace prefilter` and `skill novelty ground --header` / `--shared-lib` expanded their pattern with `glob.glob(pattern, recursive=True)`, which skips a directory it cannot list (mode `0o111`) without a word, so a trace, session or header under it was missing and the command ran on the smaller set. They now expand with `dokimi.pattern_glob.expand`, which matches as `glob.glob` does (same matches, sorted, a wildcard skips dot names, `**` matches zero or more directories) but raises the `OSError` of a directory the pattern has to list, and the command refuses the input (exit 2) with `cannot list the directory <dir>: Permission denied`. A directory only a literal segment passes through is statted, not listed, so a pattern that reaches a file through it still matches. An `--arm` pattern that matches nothing is still read as the path itself.
