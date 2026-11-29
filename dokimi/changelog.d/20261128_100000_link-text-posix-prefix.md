### Fixed

- **A POSIX symlink whose target starts with `\\?\` is read as written by the guidance overlay arm and the held-guidance accounting** — the guidance overlay arm and the held-guidance accounting stripped the Windows long-path prefix on every OS, so `AGENTS.claude.md -> \\?\x` on Linux named the file `x` and could remove an overlay `x`, while the repository link walk read the same text as written. Both now read the link text through the walk's one helper, which strips the prefix only on Windows; Windows behaviour is unchanged.
