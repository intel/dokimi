<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- `skill propose --holdout-questions` checks a frozen draft from any engine against the original skill and a no-skill baseline, and saves paired scores and overlap checks without giving holdout cases to the optimizer.

- The `dokimi-fix-opportunities` workflow can use `dokimi skill propose` with an optional SkillOpt installation to draft a skill fix from judged training answers. Drafts preserve frontmatter and bundled files and record the training evidence used.

- With the optional `dokimi[gepa]` extra, `skill propose` can use native GEPA search or run GEPA with SkillOpt as its patch generator. Both search modes reuse judged Dokimi skill arms for training and validation.

- `skill propose` gives optimizers the skill body size limit, checks changed fenced Python examples before judging a draft, and records rejection reasons and proposal usage in the report and JSON output. Search and holdout runs warn when the optimizer model is also the judge.

- GEPA and hybrid search retain the report and recorded usage when the answerer stops the run. The command exits 1 and skips holdout evaluation.

- Search reports optimizer failures as rejected proposals and hybrid mode refuses a missing SkillOpt interpreter before evaluating the seed.
  A run-wide optimizer error or a SkillOpt setup error stops the search with exit 1 and no further evaluation.

- An answerer stop during holdout evaluation is reported as holdout status `stopped` with the reason, and the command exits 1.
