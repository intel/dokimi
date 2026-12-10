### Fixed

- **`repo-eval.yml` with `allow-unsupported: true` passes a task job whose only task this runner misses** — the per-task job of `tasks-check` failed with `✗ incomplete: no task passed the self-check` even though the input was set, so a host-gated task (`host` in `task.json`) had to be listed in `exclude-tasks`. Such a job now passes with a `::notice` and a summary line naming the reason. A new `tasks-gate` job fails the run when no selected task was checked at all. Local `eval check` is unchanged.
