### Added

- **Trace graph.** `dokimi trace graph shape` prints each run's ordered steps (checkout, install, build, test, run, author, read, ...), its hops and loops, read from the normalized `events.jsonl`. No LLM call.
- **Trace gate.** `dokimi trace graph gate` compares a candidate arm with a baseline, paired by task. Acceptance requires reward and retention of required steps and orders to meet the configured margins, with fewer non-required hops. The default `--require test` marks testing as a policy step on tasks where every passing baseline run includes a test (`--require ''` drops that policy).
- **Trace policy coverage.** The gate reports policy labels that apply to no paired task. The trace graph recognizes tests launched through Poetry and `npx jest` or `npx vitest`.
