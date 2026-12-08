### Fixed

- **`python -m dokimi.coverage` and `python -m dokimi.config_check` refuse a `--tasks-root` they cannot list.** `_task_product_tags` listed the root with `iterdir()`, so a root without list permission ended in a `PermissionError` traceback (exit 1). Both now print `Error: cannot list <dir>: <reason>` and exit 2, the code of an input error; `config_check` keeps exit 1 for a registry or coverage drift. A missing `--tasks-root` still has no tasks ([#1630](https://github.com/intel/dokimi/issues/1630)).
