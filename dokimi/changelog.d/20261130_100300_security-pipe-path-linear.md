### Fixed

- **`repo security` reads a pipe to a long path of `/` in linear time.** The `pipe-to-shell` rule tried every slash of a word like `////...` or `a/a/a/...` after the pipe twice over, once for the path before `env` and once for the path after it. It now reads the word one component at a time, and finds the same lines (#1352).
