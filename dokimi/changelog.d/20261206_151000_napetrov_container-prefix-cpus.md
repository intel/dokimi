### Added

- **`--container-prefix PREFIX` and `--cpus N` for `repo run` and `eval check`.** The prefix replaces `dokimi` at the start of each generated container name so callers can identify their containers. `--cpus` sets the CPU limit on each container. Both are checked when the command line is parsed, before the source is opened: a prefix Docker would refuse or a CPU limit that is not finite and at least `0.01` is a usage error (exit 2). Docker checks the maximum against the daemon's available CPUs when a container starts.
