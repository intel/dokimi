<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `repo-eval.yml` scan no longer reports its checkout as dirty** — the setup action's checkout in `.dokimi-action/` was an untracked directory in the caller's tree, so every CI scan read `repo.dirty: true` and `head <sha>+dirty` for a tree no step had changed. Each job now adds the directory to the caller's `.git/info/exclude`, which no commit carries, so `repo.dirty` is true again only for a file a caller's own steps change or leave. The same untracked directory was also read by the scan: a bare `action.yml` or `actions/setup/action.yml` in a guidance file resolved to the checkout's file, and a word its `action.yml` files hold passed the identifier check, so a claim the caller's tree does not satisfy could pass `scan-fail-on: fail`. With the directory excluded, those claims are unresolved or fail as in the caller's tree.
