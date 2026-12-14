### Fixed

- **`repo scan` reads only the name a nested list item lists in the directory its parent item names.** A bare name in the description of such an item, such as `pyproject.toml` in ``- `ci.yml` — builds the `pyproject.toml` project`` under `.github/workflows/`, is read as outside a list, so a root file it names no longer fails.
