### Fixed

- **`memory dream` and `memory recall` refuse an output they cannot save before the model call** — an `--out` whose nearest existing folder takes no new directory (a file in the path, or a read-only folder) now exits 2 before any paid call. Before, the model was called and paid for, and the save then failed.
