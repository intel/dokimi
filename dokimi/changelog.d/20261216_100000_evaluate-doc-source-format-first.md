### Fixed

- **`evaluate` refuses a `--doc-source` of no known format before the persona step.** `evaluate --doc-source /tmp/nowhere` started the paid persona model call, and only `create_doc_source_client` refused the value later (`Unknown --doc-source format`), so a run with credentials paid for personas first. `EvaluationPipeline.run` now checks the prefix of the value first, with `require_known_doc_source_format` (it builds no client), and the run exits 2 with the same `Unknown --doc-source format: ...` message `answers generate` gives, with no traceback and no model call (#1988).
