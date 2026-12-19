<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`arms plugin-delta` and `eval native-import` exit 2 on an input file with a value of the wrong type, before they write.** A `plugin_set`, `plugin_set_id` or `harness` that is not a string or null in the `--baseline` or `--plugin-json` file ended `arms plugin-delta` in a traceback (exit 5) at the write; it now prints `Error: cannot compute plugin delta: --baseline <file>: `plugin_set` is not a string or null (got int)`. An Inspect or promptfoo log whose fields have another type (`eval`, `eval.model`, `samples`, a sample, its `output`, `completion` or `scores`, `results.results`, a result's `provider`, `testIdx`, `promptIdx`, `prompt`, `response` or `success`) ended `eval native-import` in a traceback (exit 5) or in an artifact the write refused; it now prints `Error: <log>: samples[0].output.completion is not a string or null`. An Inspect `completion` that is not a string, which was written as it was, is refused too (#2038).
