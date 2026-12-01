### Fixed

- **`repo` probes read a long flag word after `bash` or `sh` in linear time.** The check for `-c`, `-lc` and the like gave back the letters of a word like `-ccc...c1` one by one to find its `c`. It now looks for the `c` once and takes the word whole, and accepts the same words (#1431).
