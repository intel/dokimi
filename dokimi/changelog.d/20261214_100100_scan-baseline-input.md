<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo-eval.yml` takes a `scan-baseline` input, so a caller can fail a pull request only on the claims it brings** — with `scan-baseline: base` on a `pull_request` event, the `repo scan` job checks out two commits, scans the first parent of the test merge commit (the base) with no gate, and passes that report to the head scan as `--baseline`, so `scan-fail-on: fail` fails only on a failed claim the base does not fail too. The baseline report is uploaded beside the scan report as `repo-baseline.json`. Empty (the default) keeps the job as it was; on a `push`, `workflow_dispatch`, `schedule` or `merge_group` event `base` changes nothing, so a merge queue gets no baseline; a base commit with no manifest, or a failed base scan, gives a head scan without a baseline and a notice or warning; any other value is refused before dokimi runs. `report summary` shows a `baseline of `<source>`: <new> new fail, <known> known, <fixed> fixed` line under the Markdown table of a scan that ran with `--baseline`. The gate counts `fail` claims only.
