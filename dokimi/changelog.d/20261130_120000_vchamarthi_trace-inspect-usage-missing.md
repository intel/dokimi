<!--
A changelog fragment. Created with scriv; see changelog.d/README.md.
-->

### Fixed

- **`trace inspect` counts a call whose usage is missing** — an assistant message with no `usage` block was left out of `calls`; it is now counted, its prompt size is unknown (a dash in the `--calls` series, `null` in `--json`) and `peak` still reads only the calls that have a prompt (#1278, #PR_NUMBER).
