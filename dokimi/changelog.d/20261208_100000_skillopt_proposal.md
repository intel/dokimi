<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- `skill propose --holdout-questions` checks a frozen draft from any engine against the original skill and a no-skill baseline, and saves paired scores and overlap checks without giving holdout cases to the optimizer.

- The `dokimi-fix-opportunities` workflow can use `dokimi skill propose` with an optional SkillOpt installation to draft a skill fix from judged training answers. Drafts preserve frontmatter and bundled files and record the training evidence used.

- With the optional `dokimi[gepa]` extra, `skill propose` can use native GEPA search or run GEPA with SkillOpt as its patch generator. Both search modes reuse judged Dokimi skill arms for training and validation.
