<!--
A changelog fragment. See changelog.d/README.md.
-->

### Changed

- **A `--json` command's input error names its `--help`** — an input error raised during a run (a bad value, a source that is refused) now prints a `next` step, the command's own `--help`, which is free and shows the accepted syntax. Before, only usage errors caught by the parser had one. Scripts that read an empty `next` on exit 2 as "no step" now see the `--help` step; nothing else changes.
