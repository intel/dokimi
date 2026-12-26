### Fixed

- **`answers generate`, `evaluate`, `benchmark run` and `benchmark batch` exit 1, not 0, when a model call was lost and the run went on.** They printed their success line and exited 0 even when every answer or judge call had failed. They save the same files as before, then exit 1 with the count of lost calls and the report's path on stderr. `benchmark batch` lists a library that lost calls apart from one that raised, and exits 1 for either.
