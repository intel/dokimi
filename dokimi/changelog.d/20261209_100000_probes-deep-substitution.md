### Fixed

- **`repo` probes no longer raise `RecursionError` on a deeply nested `$(`.** A command with thousands of nested `$(`, `"$(` or `$((` made the probe that reads a command's substitutions recurse once per level. It now keeps its own stack and returns what the recursive code returned for any nesting it could read (#1476).
