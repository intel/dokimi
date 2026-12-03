<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` no longer reads `.dokimi/`, the manifest or a `repo_readiness.v1` report as code when it looks up an identifier** — a name an `[[ignore]]` rule or a baseline report holds used to resolve its own claim as `ok`, so a literal-name ignore reported `hits: 0` and a baseline counted its failures as `fixed`. Such a claim is now `unresolved_ignored` or stays `fail` and `baselined`. In a working tree, the manifest is skipped however it is named (`./.github/dokimi/repo.yaml`, a link to the file that holds it, or a file in the tree passed with `--manifest-file`, also by a path with `..` after a link); with `--manifest-file`, the `--manifest` path is only a name and what lies at it, or behind a link there, stays code, and a report is recognised when its `schema_version` is written with a JSON `\u` escape. A JSON file with another `schema_version` still counts, and so does one nested too deeply for the JSON parser. A pinned `<dir>@<rev>` reads its manifest as code only when `--manifest-file` names it, and skips it without that flag.
