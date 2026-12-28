### Added

- **A start commit per cell.** By default the workspaces of two arms that differ in content start from two commits, one an arm, so a comparison of the arms does not tell the arm from its commit. `repo run --commit-per-cell` gives each cell a commit of its own: only the author and committer date differ, taken from the cell's name, and `meta.json` records `commit_per_cell: true`. Off by default; a batch cannot be resumed with the other setting (contract §3).
