<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` no longer reads `.dokimi/`, the manifest or a `repo_readiness.v1` report as code when it looks up an identifier** — a name an `[[ignore]]` rule or a baseline report holds used to resolve its own claim as `ok`, so a literal-name ignore reported `hits: 0` and a baseline counted its failures as `fixed`. Such a claim is now `unresolved_ignored` or stays `fail` and `baselined`. The manifest is skipped however it is named (`./.github/dokimi/repo.yaml`, or a file in the tree passed with `--manifest-file`). A JSON file with another `schema_version` still counts, and so does one nested too deeply for the JSON parser.
