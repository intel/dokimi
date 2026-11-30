### Fixed

- **`catalog check` scans a long run of blank Braille patterns (U+2800) in one pass.** Each blank walked its whole run to find the characters beside it, so a line of 20000 of them, written literally or as YAML escapes, took about 20 seconds. The findings are unchanged.
