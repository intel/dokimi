### Fixed

- **A quoted or escaped `)` inside `$(...)` no longer ends the substitution** — `echo $(printf ')') > out.txt` masked to `echo SUBST') > out.txt`, so `tokens` fell back to `str.split` and the redirect was not found; the shell reader now counts only the parentheses outside quotes and backslashes (#1393).
- **A `case` pattern's `)` no longer ends a `$(...)` in `split_commands`, `_mask` and `parens`** — `echo $(case x in x) echo a;; esac) && rm y` was split at the pattern's `)`, so `esac)` became a command of its own; the three readers now end a `$(` at the same `)`, and `split_commands` reads a `$(...)` through `_substitution_end` instead of counting parentheses itself (#1379).
