### Fixed

- **`repo security` reads a chain of `git -C push`, `-C reset` or `-C commit` after a newline in linear time.** For `git`, a newline and then a chain, the `history-rewrite` and `hook-bypass` rules read the rest of the line again for each `push`, `reset` or `commit` word of the chain. They now read it from the first end of each stretch between newlines, `;`, `&` and `|` only, and find the same lines (#1349).
