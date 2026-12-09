### Fixed

- **A cell is no longer refused because its previous run left an unlistable directory in the run dir.** `clear_run_dir`, which the `command` and BenchFlow harnesses call before a run, left a directory at mode `0o111`, `0o555` or `0o000` (and what was under it) in place and raised `could not clear`, so the operator had to delete the tree by hand. It now makes each directory below the run dir searchable and writable, without following a link, and removes the tree. It still raises when the tree stays, since a stale `reward.txt` would be read as this run's.
