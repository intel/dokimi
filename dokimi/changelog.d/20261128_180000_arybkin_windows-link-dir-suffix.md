### Fixed

- **On Windows, `repo scan`, `repo budget` and `repo inspect` no longer count a guidance link to a file that ends in a backslash** — a symlink in a directory whose target is `real.md\` or `real.md\.` (also absolute, or through a link outside the directory) is ENOTDIR as `real.md/` is, so it is reported as not scanned instead of read and counted as `real.md`. In a revision (`<dir>@<rev>`) a backslash stays a name character, as git stores it (#1327).
