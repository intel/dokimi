### Added

- **`--container-prefix PREFIX` and `--cpus N` for `repo run` and `eval check`.** The prefix replaces `dokimi` as the first part of every container name, so a wrapper's `--name` is no longer overridden by dokimi's; `--cpus` passes `docker --cpus` to each container the command starts, so a shared host can cap them. Both are refused before any container starts when docker would refuse them.
