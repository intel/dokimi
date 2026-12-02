<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A skipped `tasks-check` job of `repo-eval.yml` is no longer listed as `repo tasks check ${{ matrix.task }}`** (#1532) — when `validate` selects no task, the job is skipped before its matrix expands and GitHub showed the unevaluated expression in its name. The job is now named `repo tasks check`: a skipped one is listed under that name, and a running one with the matrix value GitHub appends, as `repo tasks check (<task>)`. A caller whose branch protection requires a task's check by its old name (`repo tasks check <task>`) must require the new one.
