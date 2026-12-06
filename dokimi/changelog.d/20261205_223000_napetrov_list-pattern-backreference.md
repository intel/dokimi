### Fixed

- **A list-valued contract pattern refuses a backreference** — a list such as `command: ['(x)', '(a)\1']` joins its elements into one alternation, and a group number shifts when they are joined, so `\1` then named the `(x)` group and the action missed a call it should have matched. `contract` now refuses a `\1`-`\99`, a `(?P=name)` or a `(?(1)...)` in a list element with `a backreference is refused in a list pattern`. A single-string pattern keeps its backreferences and matches as before.
