<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo inspect` runs its detectors through one helper per family.** Internal refactor with no
  output change: the payload, findings, rule ids, order and `--index` section are byte-identical
  on the fixture and generated trees checked.
