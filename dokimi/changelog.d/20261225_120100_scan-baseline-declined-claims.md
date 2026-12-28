<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan --baseline` fails when the module `python -m NAME` runs is deleted and the guidance still names it.** The scan gives that claim only while the tree holds the module, so deleting `tool.py` or a whole package took the claim out of the report and `--fail-on fail` exited 0. The claim now comes back as `fail_regressed`, a new failure, with `resolved at the baseline to tool.py, which the tree no longer holds; no import root holds tool now`. So do the other claims that go with their file: a path shaped like an Action reference (`data/set@v2`), a pair such as `lib32/64`, a path given to `pytest --pyargs`, and the `pytest` and `cmake -S` paths of a detected adapter whose last file is gone. One that an `[[ignore]]` entry, a `.gitignore` rule, a build rule, a declared dependency or Python's standard library explains does not fail (the standard library explains only a whole name `python -m` can run from it, so deleting a repository's `http/repo_tool.py` fails), and a scan without `--baseline` is unchanged. A `python -m` command that no longer gives a claim also keeps its place among the mentions of the same text, so deleting the file of one of several such mentions does not fail the claim after it, and a mention omitted in both scans takes no baseline claim from another on its line (#2201). The comparison with the baseline also no longer takes quadratic time over many mentions of one name that resolves.
