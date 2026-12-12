### Fixed

- **`data import docling` refuses a bad `--input` with exit 2 before the install check.** A missing path, a dangling link or an unreadable one now says `--input <path>: no such file or directory` or `permission denied`, with or without the `ocr` extra installed; before, it was `No supported documents found` with exit 1, or the install hint. An input with no supported document is also refused with exit 2 (`--input <path>: no supported documents`), as an empty input file is elsewhere; a script that read exit 1 as "nothing to convert" now sees 2.
