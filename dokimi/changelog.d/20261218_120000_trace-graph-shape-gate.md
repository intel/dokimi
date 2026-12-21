### Added

- **Trace graph.** `dokimi trace graph shape` prints each run's ordered steps (checkout, install, build, test, run, author, read, ...), its hops and loops, read from the normalized `events.jsonl`. No LLM call.
- **Trace gate.** `dokimi trace graph gate` compares a candidate arm with a baseline, paired by task. It accepts only when reward holds, the steps a task needs (and their order) are kept, and the path has fewer non-required hops. `--require` defaults to `test`, a policy step required even when the reward does not show it (`--require ''` drops it).
