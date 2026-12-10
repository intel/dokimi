### Fixed

- `repo reach --dry-run` and `repo skill-reach --dry-run` now refuse (exit 2) a `--work-dir` whose name is not valid UTF-8 when the profile's `config_files` use `{config_dir}`, as the run does.
