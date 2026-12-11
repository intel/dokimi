### Fixed

- **Markdown report tables keep a backslash before a pipe, a backtick and a carriage return in an arm name or a cell.** In the arms, task-run and matrix-rollup tables a `\` right before a `|` is printed as written (it was dropped). An arm name in a backtick code span that holds a backtick (`` ` ``) ended the span early; the span now takes a longer fence, so the backtick stays inside it. A carriage return (`\r`) is a space in these tables' cells and in `fmt.cell`, as a line feed already was: those reports held their own cell escape, which missed it. Other values print as before.
