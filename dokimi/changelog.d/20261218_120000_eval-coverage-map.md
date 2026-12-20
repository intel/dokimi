### Changed

- **`eval coverage` maps evals to the need graph itself, with no `needs` field.** The mapper (one model call per
  eval row, `--extract-model`, default Amazon Bedrock Sonnet) reads each eval's prompt, expected output, expectations and files
  and picks the graph nodes it grades. The mapping is written to `coverage-map.json` beside the graph (or `--map FILE`),
  a dokimi-owned sidecar keyed by the eval's digest, the graph's digest, the model, the prompt version and the draws count. A rerun with
  the same inputs reuses it and makes no call. Only changed rows are mapped again. `--set ID=n1,n2` records a person's
  correction, kept while its eval and graph digests hold. `--draws 3|5` takes a majority vote and reports agreement.
  The default single draw was chosen on 60 labelled evals (LLM strict 0.76 precision and 0.85 recall; BM25 and
  embeddings thresholds were not competitive).
  - **Breaking:** new reports are `eval_coverage.v2`, which has no `problems`; `eval_coverage.v1` reports still load
    (superseded). The scorecard no longer reads `needs` labels from evals.json. Run `dokimi eval coverage` again
    to regenerate a report.
  - **`eval tasks propose --evals` reads the map** and refuses evals that are not mapped yet
    (`run dokimi eval coverage on the evals first`). It makes no call.
  - Output guards protect eval inputs and checker controls. Changing a task verifier invalidates its cached
    mapping. Stops retain usable paid replies, and partial mapping leaves the scorecard coverage action open.
