### Changed

- **`eval skill-coverage` exits 1, not 5, when a transient error runs out of retries.** A rate limit, an outage or a timeout that outlasted the retries, at either of its two calls, ended the command with a traceback and exit 5. It now prints the error and `nothing was written` on stderr and exits 1, as for a permanent provider error; `--json` prints a `failed` document with the cost of the calls made.
