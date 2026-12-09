### Added

- **`--container-prefix PREFIX` and `--cpus N` for `repo run` and `eval check`.** The prefix replaces `dokimi` at the start of each generated container name so callers can identify their containers. `--cpus` sets the CPU limit on each container. Before building the image, Dokimi checks the prefix syntax and requires any CPU limit to be finite and at least `0.01`. Docker checks the maximum against the daemon's available CPUs when a container starts.
