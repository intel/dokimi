<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`catalog trigger-probe` accepts a skill Claude Code lists under its directory's name** — a skill whose directory is not named after it (`vllm/skill/SKILL.md` with `name: vllm-xeon-cpu`) loads but is listed as `skill`; the run is no longer `invalid: skill not listed`. Only a top-level directory counts, and not one named like another catalog skill. A load under the directory's name is scored as a load of the skill. It is recorded in `listed_as_folder` with a warning, since users see the directory's name and a second such directory would collide.

### Changed

- **`catalog trigger-probe` defaults to `--max-turns 8` and marks a run cut short by the turn limit** — at 3 turns, 16 of 33 Haiku runs ended before loading any skill and scored as no load. When more than 10% of runs end at the limit with no skill loaded, the status is `suspect: turn limit` with a warning. Recall from a probe made at 3 turns is not comparable with one made at 8.
