<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`report model-compare --pool-replicates` shows the priced replicates'
  cost when one replicate has no price** — a pooled `[n=k]` row in "Resource
  Usage" read `—` for Total Cost when any replicate's baseline arm had no
  dollar total, though one run of the same calls shows the priced part with
  its coverage. The pooled row now counts that replicate's calls as unpriced
  and shows the others' cost as `$X (priced/calls)`, as a
  single run's row does.
