<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: a typo in the first segment of a name relative to a nested guidance file is a claim, so `modle.Thing` in `pkg/sub/AGENTS.md` next to `pkg/sub/model.py` asks ``did you mean `model` in pkg/sub/?``.** Only the packages and modules at the root and the declared dependencies were compared before, so such a name gave no claim. The guards of a typo at the root hold: a later segment must bear the near name out, so `api.example` next to `app.py` still gives none. The claim is `unresolved_identifier` by default and `fail` with `identifiers = "fail"` (#2134).
