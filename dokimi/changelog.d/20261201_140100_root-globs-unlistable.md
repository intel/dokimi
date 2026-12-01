<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A root directory that cannot be listed no longer reads as empty in the benchflow pack check, plugin skill counts, `report summary`, agent profiles and `catalog list --kind subject`** — each expanded a `*` pattern straight under the directory with `Path.glob`, which gives nothing for a directory it cannot list (mode `0o111`). The benchflow arm's pack check blamed a missing pack, a plugin or extension manifest counted 0 skills (and a declared skills path outside the scanned root recorded no problem), `report summary` summarised the directory itself as one input, and `catalog list --kind subject` printed nothing. They now list the one directory and raise its `OSError`: `report summary` and `catalog list --kind subject` exit 2 naming the directory and the reason, `catalog formats` exits 2 as it does for any directory it cannot list, the benchflow pack check says `cannot list <dir>`, and `discover_agent_profiles` and `treatment_names` raise the `OSError`. A directory that can be listed gives the same names in the same order, a missing directory still has no entries, and a pack in a child directory of mode `0o111` is still found, while a pack in a child of mode `0` (which cannot be searched) raises its `PermissionError` on every Python version rather than being left out.
