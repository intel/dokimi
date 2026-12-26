### Added

- **`tasks run`, `agent run` and `explore run` write a run directory** — with
  `--out-dir DIR` (always for `agent run`, where the flag is required), `DIR`
  gets `run.json`, a plan of the run's cells and a `result.v1.json` status per
  cell (a verifier's or checker's verdict, an explore arm's score) beside the
  files the command wrote there before, so `runs list`, `runs show`, `runs export`
  and `runs rm` take it as one run, and a Ctrl-C, a signal or an `agent run`
  `--max-usd`/`--max-calls` stop leaves it `incomplete` with the cells left
  `not_run`. `--out-dir` must now be new or
  empty; `--out` and `--out-md` get copies once the run ends. Without `--out-dir`,
  and with `tasks run --resume`, the output goes where it went before, but not
  into a run directory: an output directory, `--out` or `--out-md` in one is
  refused (exit 2). An `explore run --out-dir` whose `--repo-root` tree has a part
  that cannot be read is refused (exit 2) before the run directory is made.
