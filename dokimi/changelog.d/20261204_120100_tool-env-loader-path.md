### Fixed

- **`repo scan --typecheck` and `agent run` host sessions start a relocatable Python** — the
  allow-listed environment of the type-check tool (`mypy`, `--python-env`) and of the host session's
  venv, agent and checker dropped `LD_LIBRARY_PATH` and `DYLD_LIBRARY_PATH`, so an interpreter that
  finds its `libpython` through them (`actions/setup-python` on a CI runner) did not start:
  `libpython3.14.so.1.0: cannot open shared object file`, and the scan failed or the session was
  inconclusive with "could not create a clean Python environment". Both names are now passed on.
