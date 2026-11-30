### Fixed

- **A memory index with many links no longer takes quadratic time to lint** — `memory lint` found the `[` of each link by scanning back to the start of its paragraph, and tested each link against every definition title; it now walks the text once and looks a title up by bisection, with the same links found (#1262).
