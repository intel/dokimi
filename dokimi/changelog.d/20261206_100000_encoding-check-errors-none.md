### Fixed

- **`scripts/check_encoding_errors.py` flags `errors=None` on a UTF-8 `write_text` or write-mode `open`**, which selects strict encoding like an omitted handler. `dokimi eval tasks propose` writes its drafts (`README.md`, `instruction.md`, `task.toml`, `check.py`) with `errors="replace"`, so a lone surrogate in a need's text is written as `?`. A node id or `--group` holding a lone surrogate is refused (`cannot draft Usage tasks: ... is not valid UTF-8 text`, exit 2) before anything is written, since `?` in `task.toml`'s `needs` would name another node.
