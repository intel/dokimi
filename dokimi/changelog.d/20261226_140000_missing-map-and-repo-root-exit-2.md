### Changed

- **`dokimi eval tasks propose` exits 2, not 0, for a `--map` that is not there.** A `--map` path that does not exist, a dangling link, a symlink loop or a path that cannot be looked up used to be read as an empty map, so the command wrote drafts and reported success when no eval needed the map. It now names `--map` and writes nothing. The default `coverage-map.json` beside the graph may still be absent.
