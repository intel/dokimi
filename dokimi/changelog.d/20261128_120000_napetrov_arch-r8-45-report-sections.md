### Changed

- **Internal: the eval and task-run Markdown reports are built one section at a time.** `generate_report` in `report/eval_report.py` and `render_task_runs_report` in `report/task_runs_report.py` call a helper per section instead of one long body. The reports and the Q&A sidecar are byte-identical, so this has no user-visible effect.
