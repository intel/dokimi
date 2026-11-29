### Fixed

- **`repo inspect` no longer counts an instruction file that is a link it cannot follow.** A nested `sub/AGENTS.md` that loops (to itself or through another link), dangles or names a directory was counted in `N instruction files`, in a work tree and at `@HEAD`, with no note. It is now left out and a new warning, `instructions.unusable`, names the path and the reason (#1329, #PR_NUMBER).
