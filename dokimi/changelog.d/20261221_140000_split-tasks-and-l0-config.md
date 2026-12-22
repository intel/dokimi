### Changed

- **`harnesses/tasks.py` and `repos/l0/config.py` are split under the 800-line cap; no behaviour change.** The `task.md` reader moves to `harnesses/task_md.py` and the `scan.toml` settings parser to `repos/l0/config_settings.py`; every name stays importable from its old module.
