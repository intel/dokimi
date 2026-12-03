<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **Five shared helpers are public** — `clip_ground_truth` (`eval.judge`), `answer_pool` (`eval.degrade`), `resolve_skill_file` (`skills.loader`), `manifest_tasks` (`external.catalog`) and `task_from_data` (`explore.tasks`) lose their leading underscore because other packages import them. Behaviour is unchanged. Code that imported the underscore names directly must switch to the new names.
