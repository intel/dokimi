### Added

- **`repo run --json`.** Prints one `cli_output.v1` document on stdout: the batch summary under `data`, the batch directory under `artifacts.batch_dir`, and a verdict from the exit code (`pass`, `inconclusive` for a batch budget stop, `fail`, `infra_error`, or `invalid` when the batch never started). The run's own lines go to stderr; the human output without `--json` is unchanged.
