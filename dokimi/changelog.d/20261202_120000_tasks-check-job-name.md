<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A skipped `tasks-check` job of `repo-eval.yml` and a skipped `test-seeds` job of `ci.yml` are no longer listed with an unevaluated matrix expression** (#1532) — a job skipped by its `if:` never expands its matrix, and GitHub showed the raw expression in its name (`repo tasks check ${{ matrix.task }}`, `Tests (seed ${{ matrix.leg }})`). The jobs are now named `repo tasks check` and `Tests (seed)`: a skipped one is listed under that name, and a running one with the matrix value GitHub appends, as `repo tasks check (<task>)`. A caller whose branch protection requires a task's check by its old name (`repo tasks check <task>`), or a ruleset that requires `Tests (seed <leg>)`, must require the new form.
