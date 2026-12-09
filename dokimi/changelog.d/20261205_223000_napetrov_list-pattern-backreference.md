### Fixed

- **A list-valued contract pattern refuses a backreference** — a list such as `command: ['(x)', '(a)\1']` joins its elements into one alternation, and a group number shifts when they are joined, so `\1` then named the `(x)` group and the action missed a call it should have matched. `contract` now refuses numbered backreferences (`\1`–`\99`) and numbered conditionals (`(?(1)...)`) in list elements. Use a single-string pattern for those references. A named backreference can still refer to a group in its own list element.
