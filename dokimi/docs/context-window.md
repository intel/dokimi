---
depends_on:
  - dokimi/dokimi/context/**
  - dokimi/dokimi/commands/context.py
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Context window of a run

The other tracks score what an agent produced. `trace inspect` reads what the
agent *held* while producing it: how big the prompt was at every model call,
what start-up loaded before the agent did anything, how fast the history grew,
whether the harness compacted it, and which tool results took the room. It
reads a trace file and calls no model.

To count explicit note reads and memory attachments by file, use
[`memory usage`](memory.md#observe-memory-usage) with the original Claude
Code session transcripts.

```bash
claude -p "<task>" --output-format stream-json --verbose > run.jsonl
python cli.py trace inspect run.jsonl --window 200000 --calls
```

```text
| trace | calls | first | peak | fill | growth | compact | tools | failed | repeat | result chars |
|---|---|---|---|---|---|---|---|---|---|---|
| run.jsonl | 2 | 21,390 | 21,673 | 11% | 283 | 0 | 1 | 0 | 0 | 165 |
run.jsonl: largest tool results (chars): Bash 165
run.jsonl: prompt tokens per call: 21390 21673
```

## What the columns mean

- **calls**: model calls on the main thread. Claude Code writes one assistant
  message per content block, and the blocks of one call share a message id, so
  a call is counted once. Calls a subagent made run in their own window and are
  counted apart (`subagent_calls` in `--json`).
- **first**: the prompt of the first call, `input + cache_creation +
  cache_read` tokens. It is everything start-up loaded (system prompt, tool
  schemas, memory and guidance files, the skill listing) plus the task. The
  blocks of one call add up, each contributing the counts it carries. A call
  whose usage reports none of the three counts (only `output_tokens`) has an
  unknown prompt: `first` shows a dash and `null` in `--json`, and the `--calls`
  series shows a dash for it. A call with no `usage` block at all is
  counted the same way, with an unknown prompt. **peak** reads the calls that have a prompt.
- **peak**, **growth**: the largest prompt, and how far it rose above
  **first**: what the history added. **fill** is peak over `--window` as a whole
  percent, shown only when you pass the window, because the trace does not say it.
- **compact**: `compact_boundary` events. After one the prompt can drop; the
  `--calls` series shows by how much, and `--json --calls` gives each event's
  trigger, `pre_tokens` and (on newer CLIs) `post_tokens` as
  `compaction_events`.
- **tools**, **failed**, **repeat**: tool calls, calls whose result came back
  as an error, and calls identical in name and input to an earlier call on the
  same thread that did not fail, with no `Bash`, `Edit`, `MultiEdit`,
  `NotebookEdit` or `Write` call in between. A retry after an error and a
  `Read` after an `Edit` are not repeats; what is left is an agent fetching
  again what it already had.
- **result chars**: the size of the text in tool results, in characters, since
  the trace gives no token count for them. Non-text blocks, such as an image
  a `Read` returns, add nothing. The line under the table names the
  tools whose results weighed most.

`--json` prints one `cli_output.v1` document (`kind` `trace inspect`) whose `data` is a list with one
object per trace, also for a single trace. A trace that cannot be read is reported on stderr and left
out; the others still print, the document has `status` `partial`, and the command exits 1. When no trace
reads, the command refuses the input: exit 2, and with `--json` an `input` error document.
A trace that reads with skipped lines (each named on stderr) is also `partial`, and the exit code stays 0.

For a compact view run `python cli.py trace inspect run.jsonl --summary --json`.
The summary keeps one row per path, including duplicates and invalid files.
Peak and total prompt tokens include cache reads and writes on the main thread.
Subagent calls are counted separately. A gap in main-thread usage or a parsing
warning leaves the total null. The peak covers known calls only. Row status is
`ok`, `invalid`, `partial` or `no_usage`. Any non-ok row gives exit 1 and a partial
document. The summary requires JSON and rejects the calls and window options.

## Comparing context layers

Several traces print as one table, so the layers of a context compare side by
side. Run the same task in each condition and pass the traces together:

| Condition | What differs | Read |
|---|---|---|
| Free | an empty workspace | **first** is the harness's own baseline |
| Loaded | + AGENTS.md / CLAUDE.md, skills, MCP servers | **first** minus the free run's is what the guidance costs on every call |
| Execution, without skill | the task, guidance loaded | **peak**, **growth**, **calls** |
| Execution, with skill | the same task, skill installed | the difference is what the skill cost or saved over the run |

Two things make a baseline wrong without looking wrong. Claude Code loads every
`CLAUDE.md` from the working directory up to `/`, so run the free condition in
a directory with no guidance file above it (the system temp dir usually
qualifies). And a user-level `~/.claude/CLAUDE.md` loads into every run;
point `CLAUDE_CONFIG_DIR` at an empty directory to leave it out. The
`surface` field of `--json` (the tool, skill and agent counts, and the names of
the MCP servers and loaded plugins) shows what start-up offered, so two runs
that differ there are not the same condition.

`repo run` records the size of each cell's **first prompt**, in tokens, as
`result.json` `agent.first_prompt_tokens`, and `repo compare` compares it between arms as
the descriptive measure `first_prompt_tokens`.
