<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`catalog check` warns `evals-name-skill` when an eval set names its own skill** — when more than half of the prompts in a skill's `evals/evals.json` name the skill ("Use $my-skill to ..."), the set tests explicit invocation only, never whether the skill triggers; the warning gives the count. The new `dokimi eval triggers derive EVALS... --out PATH` writes the same prompts with the name and its lead-in stripped, labelled with their skill, as a skill-reach QuerySet or (`--format questions`) a questions set. A prompt whose invocation is negated ("Do not use $my-skill") or would leave an orphaned object ("First, run $my-skill on the log") is kept as written and counted in `still_named` for hand editing. Both are free: no model is called.
- **`catalog routing` reports boundaries between overlapping skills** — each arm's result gains `boundaries`: pairs where one skill took at least a quarter of the other's scored queries, with the picks each way and the content words both descriptions share. The console prints each after the attractors with the fix it suggests (a boundary sentence in one description, or `acceptable` alternatives for the shared queries). A pair needs two distinct crossed queries (repeats of one query count once), the quarter is compared unrounded, and a pick that is an `acceptable` name for its query is no crossing.
