### Fixed

- Recording an awareness cell from a saved cell file that is cut short, or nested too deep to read, now stops with a named refusal (`<file> is not valid JSON: <reason>`) instead of a traceback, as the unreadable and non-UTF-8 cases already did. The `subjects run` path already refused a truncated cell file before this change; the fix covers the other callers. A device or socket given as the file is refused as not a file, not read. A run's plan file that cannot be re-read is treated as not the run's plan.
