<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`agent run --compare EDITED=ORIGINAL` measures an edited skill against its original in one run** (#98). Both `--helper` versions run on the same tasks, agents, models and repeats. `data.variants` gives, per agent route, the paired effect on rubric credit (checker points / 100, edited minus original, averaged over tasks), a Student-t 95% interval over the per-task effects (neither rounded, so rounding cannot move the interval across 0), and an outcome: `improved` or `regressed` when the interval excludes 0, `no_change` when it includes 0, and `inconclusive` with fewer than two paired tasks, under 70% paired cells, or a zero-width interval (every task the same effect) on fewer than six tasks. The arm credits are averaged per task, then over tasks. The outcome is reported only and sets no exit code. A pair that names an undeclared helper, or the same helper twice, is refused with exit 2 before any session.
- **`content novelty join` puts a novelty result beside the task effect of the same edit** (#98). It reads the `novelty.json` of `content novelty analyze` or the `probes.json` of `content novelty probe` (and optionally the original's) and an `agent-run.json` made with `--compare`, calls no model, and writes `join.json` (`novelty_task_join.v1`) and `join.md` with `--out-dir`. The conclusion and `improved_in_task_outcomes` read only the task effect, so a novelty gain alone is never reported as a task improvement. Exit 0 whatever the effect; 2 for an input it cannot use, including a novelty result with no paired probe.
