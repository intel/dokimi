### Fixed

- **`repo scan --baseline` fails a claim that stopped resolving** — a claim that resolved at the baseline (`ok`, `ok_basename`, `ok_suffix`, ...) and is `unresolved` now, a path under a renamed or deleted directory or a bare name whose file was renamed or deleted, becomes the new failure `fail_regressed`, so `--fail-on fail` exits 1 and the `baseline` block counts it under `new`. Claims that are `unresolved_*`, settled by a `.gitignore` rule, a build rule or a declared dependency, or `unresolved` at the baseline keep their status; without `--baseline` nothing changes.
