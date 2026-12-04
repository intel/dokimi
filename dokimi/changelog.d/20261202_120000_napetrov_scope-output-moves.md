### Fixed

- **`--output-dir` and `--out-json` are offered only where they apply.** Their moved-flag hint named `--out-dir` or `--out` on every command, including ones that do not take that flag, so following the hint failed. Each now applies only to the commands that take the new flag. Elsewhere the old flag is an ordinary unrecognized-argument error.
