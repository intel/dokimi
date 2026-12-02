### Fixed

- **`dokimi memory lint` no longer reads a code span before an angle destination as whitespace**, so the link check no longer takes ``[x]( `a` <y `b`>)`` for a link, in `prose_lines` and in the index targets `MemoryStore.index_targets()` returns (#1343). Whether a `[label]` uses a definition is read the same way, and a `](` inside a destination is not a second link.
