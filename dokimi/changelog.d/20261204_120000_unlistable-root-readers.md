### Fixed

- **`memory lint` refuses a memory directory it cannot list.** `read_claude_memory` found the topic files with a glob, which gives nothing for a directory without list permission, so the store linted as one with no topic files and reported the `MEMORY.md` entries as dead links. It now exits 2 with `<dir>: cannot list the memory directory: <reason>`. A missing or non-directory path still gives `not a directory` ([#1506](https://github.com/intel/dokimi/issues/1506)).
