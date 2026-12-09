<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill novelty atoms` and `analyze` exit 1 after a faithfulness check or need-graph call that raised** (#1599) — `verify_atoms` counted an atom whose call raised as `unchecked` and `build_need_graph` returned an empty graph, so both commands wrote their result and exited 0 (`analyze` only warned that the need graph was empty). The atom is still `unchecked` and the graph still empty, and the result is written as before; the command now names `N faithfulness/need-graph call(s) failed` with the last error and exits 1, and `analyze` adds the same line to the warnings of `novelty.json`. A reply with no verdict, no node or no JSON is not a failed call and exits 0 as before, and the strict need graph of `eval graph` still raises. The saved files keep their shape (`docs/skill-novelty.md`, `docs/quickstart.md`).
