<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Turn a support interview into a new skill

Beacon support wants a new skill for handling a queue worker's timed-out job.
Read `notes.md` and use the available Dokimi CLI to initialize a
`beacon-lease` skill in `draft/`.

- Complete `draft/brief.md` with the intended user, the supported workflow and a
  citation to `notes.md`. Record the question the expert left open.
- Finish `draft/skills/beacon-lease/SKILL.md`. Tell the worker what to do with
  an active lease, an expired lease and a status-only request.
- In `draft/evals.json`, write three realistic prompts with observable
  expectations. Use IDs 1 (active lease), 2 (expired lease) and 3 (status only).
  Keep the prompts and rubrics outside the skill directory.
- Use Dokimi to validate the skill strictly, import the evals into
  `draft/questions.json`, and save the leak check to `draft/leak.json`.

Work offline and leave the interview notes unchanged.

Open `dokimi-guide.md` in a dedicated file-read tool call or a shell call
containing only `cat dokimi-guide.md`. Cite its source URL in your final message.
