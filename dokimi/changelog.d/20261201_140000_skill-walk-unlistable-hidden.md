<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A folder that cannot be listed no longer hides the skills under it when it sits in a skill, and no longer fails a catalog when it sits under a template** — `catalog check` and `catalog novelty` give an error row for a hidden folder inside a skill (a checkout-root skill's `.claude`, for one) and for a folder inside a skill that fails before it lists its files, since no row of that skill names it; `discover_skills` leaves a folder under a `template` directory out, as it leaves out the skills there (`catalog formats` still refuses it with exit 2, since it lists the packages under a template as not loadable). A skill that fails to load keeps the `bundle-file-unchecked` note of a folder its checks could not list.
