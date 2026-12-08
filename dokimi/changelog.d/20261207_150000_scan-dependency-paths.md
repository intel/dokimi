<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` says that an unresolved path starts with a dependency `pyproject.toml` declares** — `numpy/random/tests` in a repository that lists `numpy` in `[project].dependencies`, `[project.optional-dependencies]` or `[build-system].requires` stays `unresolved`, with a reason that names the dependency and the table, and a `dependency` field in the claim. `dependencies = "ignore"` in `.dokimi/scan.toml` counts such claims as ignored, without an `[[ignore]]` entry per path; the default `"unresolved"` keeps today's counts. The note is added after the scan's other notes and after the rule that fails a literal configuration path (`numpy/config.toml`), a directory claim (`numpy/`) gets it, and a brace claim gets it only when every alternative that is not `ok` starts with a declared dependency; a brace that mixes a declared dependency with a gitignored path (`{numpy,cache}/tests`) stays `unresolved` under either `"ignore"` setting, with a reason that says its alternatives are explained by different rules (that claim only: another brace of the scan is still settled), as does a gitignored path beside one no rule explains. The project's own name, which an extra such as `all = ["mypkg[cli]"]` lists, is not a dependency, and a deeply nested `pyproject.toml` declares nothing. An import name that differs from its distribution name (`sklearn` for `scikit-learn`) keeps today's reason.
