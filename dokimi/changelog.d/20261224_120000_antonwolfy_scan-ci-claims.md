<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` checks a GitHub Actions job the guidance names, as a `job` claim, so renaming the job fails the scan.** A line such as ``The `Agent guidance` job of `.github/workflows/ci.yml` is required`` gave a claim for the workflow's path only. The job is now `ok` with the line of its id or its `name:` (`job name in .github/workflows/ci.yml:5`), and `fail` once the workflow has no job of that name (`.github/workflows/ci.yml has no job named Agent guidance`), or `unresolved` when the workflow cannot be read, builds a job name from an expression, or another workflow has the job. Only a code span right before or right after the word `job` can fail so; any other span of the line is a claim only when it names a job. On a line that names no workflow, a job's name of more than one word, or its name or id next to the word `job`, is `ok`, and a miss is no claim. `--baseline` fails a job name that resolved there and matches no job now (`fail_regressed`), on such a line too. A scan of an unchanged repository can find more claims than before, and a job name that was already stale fails a `--fail-on fail` run: correct it in the guidance, or add an `[[ignore]]` entry with `kind = "job"` (#2089).
