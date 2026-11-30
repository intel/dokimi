### Fixed

- **`trace consistency` reports a Stop hook that could not run** as a failed `Hook:Stop-error` step. Before, a hook whose command did not start (typically a relative path such as `sh .claude/hooks/stop.sh` after the agent ran `cd` into a subdirectory) left no step, so the run read as if the check had passed. Write hook commands with `"$CLAUDE_PROJECT_DIR"`; `docs/run-consistency.md` has the example.
