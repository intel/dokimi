<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`expected_outcome: ask`: a question that expects the assistant to ask back is judged by its own rubric.**
  A question record may carry `expected_outcome` (`answer`, the default, or `ask`). An `ask` record is graded
  by the ask rubric (clarifying question, targets the ambiguity, avoids guessing) with its own prompt hash
  (`ASK_JUDGE_PROMPT_SHA256`); `JUDGE_PROMPT_SHA256` is unchanged. A reply that asks nothing
  scores 0 on the ask rubric, so a refusal does not outscore a guess. The value is stored on answers records
  and on every eval row. An arm summary's headline (means, deltas, significance) covers answer rows only; ask
  rows report their count and means in an `ask` block, and a run with ask rows stamps `ask_judge_prompt_sha256`.
  Every reader that pools evaluations leaves ask rows out of its statistics: the `arms run` console and
  Markdown report (`--out-md`), `report eval` (paired and knowledge pages), the `eval score pointwise` and
  `eval score panel` consoles, the plugin delta, the
  arms-to-binary bridge, `report model-compare`, the pipeline's step-5 summary, `baseline save` and the dashboard. The readers that print a
  count say how many ask rows were left out (`arms run`, `report eval`, `eval score pointwise`,
  `eval score panel`, the pipeline summary, `eval judge agreement --judges`, and the plugin delta, which warns); `report generate`, `baseline save`, `baseline compare`
  (its regression gate included) and the dashboard leave them out silently. The paths with no ask rubric (pairwise, checklist, degradation pairs,
  RAGAS, `eval score reference`; checklist and reference scoring also read the outcome from the matched question) refuse an `ask` record that has
  an answer to judge, before any judge call. See
  `docs/methodology.md` (questions that expect an ask). The eval report includes separate ask scores and
  preserves ask rows in its Q&A JSON sidecar.
