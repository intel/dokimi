### Fixed

- **A `novelty_atoms.v1` file that `content novelty ground` wrote can be grounded again** — `ground` adds `meta` (`grading`, `key_status`) to an atom, and the schema did not declare it, so the second run, which now checks a stamped file against its schema, refused the file with exit 2 (`Additional properties are not allowed ('meta' was unexpected)`). The schema declares `meta` as an object.
