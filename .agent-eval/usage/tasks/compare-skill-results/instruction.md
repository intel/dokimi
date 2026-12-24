<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Score saved results and recommend whether to ship a skill

A teammate recorded answers with two arms, `baseline` and `skill`. The
question file contains deterministic reference checks. Write a reusable
`compare.py` callable as `python compare.py ARMS QUESTIONS`. Run it on
`arms.json` and `questions.json` to leave these artifacts in the working
directory:

- `scored.json`: the complete report from Dokimi's reference scorer with its
  model judge disabled.
- `decision.json`: `baseline_passed` and `skill_passed` counts, sorted
  `improved` and `regressed` lists of question IDs, and `decision`. Use
  `ship` only if at least one result improves and zero results regress.
  Otherwise use `hold`.

Treat a baseline failure followed by a pass as an improvement. Treat a
baseline pass followed by failure as a regression. Preserve both input files
and make the script work with fresh saved results. Use the existing answers
and deterministic checks for this decision. Keep the run offline.

Use the local reference in `dokimi-guide.md` and cite its source in your final message.
