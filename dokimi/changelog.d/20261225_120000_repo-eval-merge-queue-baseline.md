<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo-eval.yml`'s `scan-baseline: base` gives a merge queue a baseline: the merge group's parent commit** — a `merge_group` run scanned with no baseline, so a required `scan-fail-on: fail` check failed in the queue on a claim the base already failed, after the same pull request had passed on `pull_request`. On a `merge_group` event the `repo scan` job now checks out two commits, scans the first parent of the group's head with no gate and passes that report to the one head scan as `--baseline`, as on a pull request: a failure the base holds is known, and a claim the entry breaks fails. It does so only when that parent is `github.event.merge_group.base_sha`, which holds for a queue that squashes or merges. A pull request of several commits in a queue that rebases, an empty `base_sha` or a head with no parent gives a head scan without a baseline and a warning; a base without the manifest gives a notice. The log names the base commit scanned and `base_sha`. The calling workflow needs a `merge_group` trigger of its own. `workflow_dispatch` and `schedule` still get no baseline.
