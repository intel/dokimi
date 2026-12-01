### Fixed

- **`repo inspect` no longer counts an instruction file that is a link it cannot follow.** A `sub/AGENTS.md` that loops (to itself or through another link), dangles, leaves the tree or names a directory was counted in `N instruction files`, in a work tree and at `@HEAD`, with no note. It is now left out and a new warning, `instructions.unusable`, names the path and the reason. A root `AGENTS.md` that is such a link is left out too, so `instructions.missing` is raised as well (#1329, #1425).
