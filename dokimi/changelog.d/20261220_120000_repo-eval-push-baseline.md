<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo-eval.yml`'s `scan-baseline: base` gives a `push` a baseline: the commit the branch held before it** — a push ran with no baseline, so a claim that resolved before the push and resolves nowhere after it stayed `unresolved`, which `scan-fail-on: fail` does not count. Two pull requests that each passed against the same base (one adds `helpers.py` to the guidance, the other renames the file) left the stale name on the default branch with every check green. On a `push` event the `repo scan` job now checks out the whole history, scans `github.event.before` with no gate, and with `scan-fail-on: fail` gates the head twice: without that baseline, so every failed claim of the tree still fails the push, and with it, so a claim the push turned from resolved to missing fails as `fail_regressed`. The summary, the annotations and `repo-scan.json` are those of the scan with the baseline; the scan without it is uploaded as `repo-scan-no-baseline.json` and `repo-readiness-no-baseline.json`, and its annotations follow when only it fails. A `before` of all zeros (a new branch), one not in the clone (a force push) or one without the manifest gives one head scan without a baseline and a notice. `workflow_dispatch`, `schedule` and `merge_group` still get no baseline.
