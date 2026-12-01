### Fixed

- **`docs compare` refuses a negative `docs` count.** A snapshot whose `summary.docs` is below zero is now refused with exit 2 and an `Invalid ... snapshot` message naming `docs`. Before, it was accepted and written as a negative count and delta, and two 4300-digit counts of opposite signs ended in a traceback with exit 5 when the diff was written.
