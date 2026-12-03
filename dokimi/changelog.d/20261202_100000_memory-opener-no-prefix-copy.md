### Fixed

- **`memory lint` no longer copies the text before each `]` to look up its opener** — the backward scan for a link's `[` sliced the row up to the `]` for every link, so a row of many links copied a growing prefix each time; it now reads the row in place up to an end offset, with the same openers found (#1520).
