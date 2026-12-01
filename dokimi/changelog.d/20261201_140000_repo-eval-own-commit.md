<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **A caller of `repo-eval.yml` pins dokimi once, in `uses:`** — `dokimi-ref`, `dokimi-repository` and `dokimi-action-repository` are optional and default to the called workflow's own commit and repository, so a bot that bumps the `uses:` SHA bumps dokimi whole. An explicit value still wins. On GitHub Enterprise Server, which has no called-workflow commit, set `dokimi-ref`; the two repositories default to `intel/dokimi` there, as before.
