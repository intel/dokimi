<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A BenchFlow `result.json` whose token or tool-call count is `NaN`, `Infinity`, `-Infinity`, a negative number, `true`, a string or `null` no longer fails the rollout reader.** `harnesses/benchflow.py` read `agent_result.n_input_tokens`, `n_output_tokens`, `n_cache_read_tokens`, `n_cache_creation_tokens`, `total_tokens`, `n_tool_calls` and `n_skill_invocations` with `int()`, so `NaN` raised `ValueError` and an infinity raised `OverflowError` out of `parse_result`, and a negative number was reported as a count. Each count is now read as a finite number of 0 or more, the rule of the `claude -p` reader (`harnesses/claude_json._count`), and is left out of the metrics otherwise, as when the file does not hold it (#2006).
- **`scripts/check_count_reads.py` fails a new `int(x)` of a value that may be read from a parsed harness or CLI result.** It covers `dokimi/harnesses/` and `dokimi/llm_cli.py`, runs in the `static` job and `make ci-local`, counts each call (two on one line are two sites) and keeps the remaining sites as per-file counts in `scripts/count_reads_baseline.json`, which only shrinks (`--update`), and takes `# count-ok: <reason>` on a line whose value is not read from a document. Its result is the sixth check of the gardening report, so a new site also appears in the step summary and the sticky PR comment.
