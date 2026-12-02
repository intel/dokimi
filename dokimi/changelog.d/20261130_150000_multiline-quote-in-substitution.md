<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A double-quoted string that runs over lines inside `$(...)` in a string is no separator** — `shell.split_commands` read the `"` inside `"$(echo "a\nb")"` as closing the outer string, so the newline in `a\nb` split the command in two (`echo "$(echo "a` and `b")" <<EOF`) and the heredoc after it was read as a command's. The walk now reads the quotes inside the substitution as its own and returns to the outer string at the `)` that closes it, so `echo "$(echo "a\nb")" <<EOF` is one command and the heredoc body is dropped, as for the single-line form. A `(` in a `${...}` inside `$(...)` (`${v:-(}`, `${v:-$'\'('}`; a `}` in a `$(...)` or backticks in its default does not close it, `${v:-$(printf })}`, and a quoted or escaped parenthesis in that `$(...)` is no nesting level, `${v:-$(printf '(')}`), and inside a string a `[[` argument and a comment after a continued line, no longer change what follows the substitution (outside a string an unclosed `[[` argument still swallows what follows, #1457), and a heredoc delimiter word of several pieces (`<<E"$("`) is read whole. A newline in a plain string, and one in `$(...)` outside a string, read as before.
