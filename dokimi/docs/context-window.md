---
depends_on:
  - dokimi/dokimi/context/**
  - dokimi/dokimi/commands/context.py
  - dokimi/dokimi/schemas/context_trace_summary.v1.json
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

## Find the right command

`dokimi trace inspect --help` maps each task to a complete command and the
fields to read.

| Task | Command | Result fields |
|---|---|---|
| Compare peak and total | `dokimi trace inspect A.jsonl B.jsonl --summary --json` | `data.traces[].peak_prompt_tokens`, `total_prompt_tokens`, `status` |
| Measure window fill | `dokimi trace inspect A.jsonl --window 128000 --json` | `data[].peak_prompt_tokens`, `peak_fill` |
| Inspect calls around compaction | `dokimi trace inspect A.jsonl --calls --json` | `data[].per_call`, `compaction_events` |

Use the trace's window size in tokens. The resulting `peak_fill` is a fraction.
For a mixed batch, read stdout even when the summary exits 1.

## Compare prompt tokens across traces

```bash
dokimi trace inspect "before cache.jsonl" "after cache.jsonl" --summary --json
```

Stdout holds one `cli_output.v1` document with kind `trace inspect`. Its
`data` holds a `context_trace_summary.v1` object, with one row per argument
in order, including repeats and unreadable paths. A batch with one missing
file has `status: partial` and the following `data`:

```json
{
  "schema_version": "context_trace_summary.v1",
  "traces": [
    {
      "path": "before cache.jsonl",
      "status": "ok",
      "main_calls": 2,
      "peak_prompt_tokens": 5627,
      "total_prompt_tokens": 11137,
      "subagent_calls": 0,
      "compactions": 0
    },
    {
      "path": "missing.jsonl",
      "status": "invalid",
      "main_calls": null,
      "peak_prompt_tokens": null,
      "total_prompt_tokens": null,
      "subagent_calls": null,
      "compactions": null
    }
  ]
}
```

`main_calls` counts one call per assistant message ID on the main thread.
Peak and total use the reported `prompt_tokens` across compactions, including
fresh input, cache writes and cache reads. Subagents contribute only to
`subagent_calls`. A reported zero prompt counts as `0`. Both aggregates are
`null` when there are zero main-thread calls or any of them has unknown prompt
size. Negative prompt sizes are treated as unknown in the comparison. Those
calls still count toward `main_calls`. Detailed mode reports the largest known
prompt even when other calls have unknown sizes.

| Status | Meaning |
|---|---|
| `ok` | The parser found no errors and has a prompt size for every call in a nonempty main thread. |
| `no_usage` | The parser found no errors and counted zero main-thread calls. Subagent and compaction counts are still available. |
| `partial` | The parser skipped lines or at least one main-thread call had unknown prompt size. The row retains the counts. |
| `invalid` | The parser could not open or recognize the file. All five numeric fields are `null`. |

The exit code can gate a comparison on complete input. The command exits 0 if
every row is `ok` and 1 otherwise, with the complete
JSON in both cases. Read errors and parser warnings go to stderr. `--summary`
requires `--json` and conflicts with `--calls` and `--window`. Argument
errors exit 2 with an `input` error document on stdout under `--json`, or a
diagnostic on stderr in text mode.

### Capability entry for agent integrations

> Claude Code JSONL traces: compare peak and total main-thread prompt tokens,
> including cache. Use `dokimi trace inspect FILE [FILE ...] --summary --json`.
> For per-call evidence, use `--calls --json`. Add `--window N` for peak_fill.

## Inspect individual calls and window fill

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
reads, the command refuses the input with exit 2 and, with `--json`, an `input` error document.
Both modes use kind `trace inspect`. A comparison is identified by
`data.schema_version == "context_trace_summary.v1"`. The detailed result uses
an array under `data`.
A trace that reads with skipped lines (each named on stderr) is also `partial`, and the exit code stays 0.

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
