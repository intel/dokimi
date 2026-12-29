### Added

- **Trace graph.** `dokimi trace graph shape` prints each run's ordered steps (checkout, install, build, test, run, author, read, ...), its hops and loops, read from the normalized `events.jsonl`. No LLM call.
- **Trace gate.** `dokimi trace graph gate` compares a candidate arm with a baseline, paired by task. Acceptance requires reward and retention of required steps and orders to meet the configured margins, with fewer non-required hops. The default `--require test` marks testing as a policy step on tasks where every passing baseline run includes a test (`--require ''` drops that policy).
- **Trace policy coverage.** The gate reports which paired tasks each requested policy step does not apply to. The trace graph recognizes common test invocations through Maven, npm, Yarn, Bundle, Coverage, and tox, as well as Poetry and npx. Repository probes launched through `poetry run` are now recognized too.
- **Shell comparisons.** The shared command splitter keeps `[[ ... ]]` tests and `(( ... ))` arithmetic together. Trace labels distinguish comparisons from file redirects. Install detection skips heredoc text before reading the commands that follow it.
