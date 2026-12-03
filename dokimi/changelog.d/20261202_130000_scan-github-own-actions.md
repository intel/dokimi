<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` no longer fails a guidance file under `.github/` that names GitHub's own Action** — `actions/cache` in `.github/AGENTS.md` resolved to `.github/actions/cache`, and a repository with a local `.github/actions/` directory got a `fail`. A two-part `actions/<name>` that no workflow step uses is now `unresolved`, with a reason saying it may name GitHub's Action, or `ok` when a workflow configures it as a branch. A longer path below `.github/actions/` is still checked as a path.
