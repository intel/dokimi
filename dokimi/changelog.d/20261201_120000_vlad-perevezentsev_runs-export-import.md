### Added

- **`runs export` and `runs import`: a run directory moves to another machine
  as one checked bundle** (#94 §2.3, R3), so a baseline outlives the CI runner
  that made it. `runs export RUN|baseline:NAME > bundle.tgz` writes `run.json`,
  the plan, the result and the run's artifacts as a gzipped tar led by
  `bundle.json` (new schema `run_bundle.v1`), addressed by the plan's
  `plan_digest` and the result's sha256, which `bundle.json` gives the same
  on every machine. `runs import bundle.tgz` writes nothing until every member is a
  regular file at a path `bundle.json` lists with its sha256, under a 256 MiB
  cap, and the run passes its schemas and its plan digest; links, devices,
  FIFOs, absolute and `..` paths are refused. The run goes to
  `<runs root>/<name or run_id>/`; the same run already there is a no-op, and
  another run with its `run_id` exits 2. `--as NAME` points a baseline at it,
  with `--expect-previous` as in `runs baseline save` (exit 4 when it moved).
  See `docs/runs.md`.
