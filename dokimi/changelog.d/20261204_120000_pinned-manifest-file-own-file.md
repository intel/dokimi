### Fixed

- **`repo scan <dir>@<rev> --manifest-file <dir>/<path>` no longer reads the manifest the commit holds as code** — the identifier check skipped the manifest of a work tree but not of a pinned tree, so a name only the manifest holds (`repo_manifest` from `schema: repo_manifest.v1`) was found and the claim in `AGENTS.md` was `ok`, not `unresolved_identifier`; the path the commit lists for `--manifest-file` (and the target of a link there) is now left out, as in a work tree. A `--manifest-file` the commit does not list leaves nothing out (#1530).
