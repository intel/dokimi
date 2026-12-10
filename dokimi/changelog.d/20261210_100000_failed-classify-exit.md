<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill novelty analyze` exits 1 after a value-judgment or conflict-check call that raised** (#1772) — `ask_in_batches` put the atoms of a batch whose call raised into `failed` with the last error, `analyze` warned that they got no verdict or were not checked, and the command exited 0. The atoms stay unjudged or unchecked and the warning in `novelty.json` stays; the command now writes its result, names `N value/conflict call(s) failed` with the last error and exits 1. A reply that did not parse, was empty or had no usable row is not a failed call and exits 0 as before (`docs/skill-novelty.md`).
