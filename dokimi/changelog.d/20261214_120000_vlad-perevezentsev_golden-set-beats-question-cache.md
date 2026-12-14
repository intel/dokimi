<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`benchmark run`, `benchmark batch` and `evaluate` with `--questions-root` refuse a cached question set that is not the golden set, instead of answering it with a warning.** A `questions/<target>.json` left in the output directory is reused only while it holds the golden set's records, every field compared (a corrected `ground_truth_chunk` or `expected_outcome` makes it stale too; the `source_type` and `persona_id` a run adds do not); otherwise the run stops before any model call (exit 2; `benchmark batch` goes on to its next library and exits 1): `the cached question set <out>/questions/<target>.json (n=…, hash=…) differs from the golden set <root>/<target>_golden.json (n=…, hash=…); records that differ: …`, pointing to `--force` (answers the golden set and replaces the cache) or a fresh output directory. `benchmark preflight` refuses such a cache too (exit 2), instead of saying OK. A golden set that cannot be read is refused the same way when a cache exists, as it already was without one; it used to be skipped with a warning and the cache answered. Runs scored a set the golden one had replaced, under the golden run's name (#687).
