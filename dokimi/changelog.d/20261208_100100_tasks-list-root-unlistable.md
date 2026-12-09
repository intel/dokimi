### Fixed

- **`eval tasks list` refuses a `--tasks-root` it cannot list.** `cmd_tasks_list` caught only `ValueError`, so a root without list permission ended in a `PermissionError` traceback and exit 5. It now exits 2 with `Error:` and the `[Errno 13] Permission denied: '<dir>'` message, as `tasks run --all` does. `discover_tasks` still raises the `OSError` for its other callers ([#1631](https://github.com/intel/dokimi/issues/1631)).
