<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` says that a dotted name starts with a declared dependency** (#1923) — a span such as `numpy.random.default_rng` gave no claim, so `dependencies = "ignore"` could not settle it and the settings hint did not count it. When the first segment is a project `pyproject.toml` declares and no file or directory of the tree, the span is an `unresolved` identifier claim with the `dependency` field and the note, as a path that starts with one is (its note says "a name in that package", where a path's says "a path"), so `dependencies = "ignore"` makes it `unresolved_ignored`. A tree package of that name is judged by the tree, and any other first segment (`os.path`, `github.head_ref`) still gives no claim. An import name that differs from the project name (`sklearn` for `scikit-learn`) is not matched.
