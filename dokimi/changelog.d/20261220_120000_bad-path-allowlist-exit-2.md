### Fixed

- **`eval tasks generate --from replay` and `--from prs` exit 2, not 1, for a `--threads` or `--prs` file they cannot read or parse.** The line is unchanged (`✗ cannot read the threads file <path>: ...`, `✗ cannot read the pull request file <path>: ...`); only the exit status is `docs/quickstart.md`'s 2 for a missing, unreadable or malformed input file. A script that tested for exit 1 on such a file now gets 2. A file that parses but holds no pull request, a malformed pull request and every other refusal of the two sources still exit 1.
