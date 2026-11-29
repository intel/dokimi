<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`expected_outcome: ask`: a question that expects the assistant to ask back is judged by its own rubric.**
  A question record may carry `expected_outcome` (`answer`, the default, or `ask`). An `ask` record is graded
  by the ask rubric (clarifying question, targets the ambiguity, avoids guessing) with its own prompt hash
  (`ASK_JUDGE_PROMPT_SHA256`); `JUDGE_PROMPT_SHA256` is unchanged. The value is stored on answers records
  and on every eval row. An arm summary's headline (means, deltas, significance) covers answer rows only; ask
  rows report their count and means in an `ask` block, and a run with ask rows stamps `ask_judge_prompt_sha256`. The readers that pool evaluations (`arms report`, `arms run` console, `eval report`, `report generate`, `report model-compare`, the plugin delta, the arms-to-binary bridge) leave ask rows out of their statistics; `arms report` and `eval report` say how many were left out. The paths with no ask rubric (pairwise, checklist, cross-judge, degradation pairs,
  RAGAS) refuse an `ask` record that has an answer to judge, before any judge call. See
  `docs/methodology.md` (questions that expect an ask).
