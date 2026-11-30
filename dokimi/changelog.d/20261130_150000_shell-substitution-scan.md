### Fixed

- **A quoted or escaped `)` inside `$(...)` no longer ends the substitution** — `echo $(printf ')') > out.txt` masked to `echo SUBST') > out.txt`, so `tokens` fell back to `str.split` and the redirect was not found; the shell reader now counts only the parentheses outside quotes and backslashes (#1393).
