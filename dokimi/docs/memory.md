<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Agent memory

`dokimi memory` treats an agent's memory store as a subject (tracking issue
[#728](https://github.com/intel/dokimi/issues/728)). The first reader is Claude Code auto memory,
`~/.claude/projects/<project>/memory/`: a `MEMORY.md` index whose first 200 lines or 25KB load at
every session start, and one topic file per memory with YAML frontmatter (`name`, `description`,
`type`: user, feedback, project or reference). The usage and grounding reports include
`archive/`. Lint counts archived notes and excludes them from its checks and index
expectations. A memory directory or its `archive/` directory that cannot be listed is an
input error (exit 2).

## Observe memory usage

```bash
dokimi memory usage before-dream session-a.jsonl session-b.jsonl --memory-root /original/memory --json
```

Use `--memory-root` to match paths from the logs when the snapshot is a copy.
The report matches absolute paths against the index and topic notes, including
`archive/`. It counts explicit `Read` requests, successful tool results for
those requests, and file paths from Claude Code `nested_memory` and
`relevant_memories` attachments.
It includes sibling subagent transcripts and folds overlapping resumed logs
with the same record IDs. `read_errors` counts lines and subagent logs that
could not be read. The JSON report contains paths and counts. A zero means no
observation in these logs. Implicit index loads, shell reads and attachment
formats without explicit paths are outside the counter.

`data.observed_paths` lists notes with a confirmed read or injection. Review
that list when choosing which paths to protect in the next consolidation.

## Check references in memory

```bash
dokimi memory ground before-dream --repo . --json
dokimi memory ground before-dream --repo . --gh --json
```

Mark repository-relative paths as `repo:docs/setup.md` and commit references
as `commit:abc1234` in note prose or link targets. Use an angle-bracket link
destination for a path with spaces, such as `[setup](<repo:docs/setup guide.md>)`.
With `--repo`, Dokimi
checks paths against the committed tree at `HEAD` and resolves commit IDs
locally. Reported paths name tree entries. A commit absent from a local
history, such as a shallow clone, is unverifiable.

With `--gh`, Dokimi calls GitHub through `gh` for explicit issue and pull
request URLs. Given a URL or Markdown link followed by `is open`, `is closed`
or `is merged`, it compares that exact assertion to the current state. A link
without an assertion checks that the target can be resolved and reports its
state. The report marks a missing tracked path or contradicted assertion as
`stale`. A note is `live` when every recognized reference resolves and its
assertions hold, and `unverifiable` when it has no checked references or some
references were unavailable and none were stale. The command reports evidence
and exits 0 when the input was valid. Exit 2 indicates an input error.

## Compare recall after Dream

For each task and repetition, use a fresh session with the same agent,
model, prompt, tool policy and starting workspace. Vary the installed memory
snapshot across three sessions. Start with the pre-Dream snapshot, then use
the result of Dream with full context, then the result with a scoped brief.
Include an archive path when the treatment is intended to let the agent
search the archive. Use a task that needs a specific fact and record the fact
the agent actually returned. Run the same task verifier on every arm.

Record the matched cells using the following shape. The values here are
synthetic. The third arm misses the fact and fails the task.

```json
{
  "schema_version": "memory_probe.v1",
  "model": "pinned-model-id",
  "trials": [
    {
      "case": "fallback-channel",
      "repeat": 1,
      "expected_fact": "teal",
      "before": {"fact": "teal", "task_passed": true, "input_tokens": 90, "output_tokens": 12},
      "after_full": {"fact": "teal", "task_passed": true, "input_tokens": 83, "output_tokens": 12},
      "after_brief": {"fact": null, "task_passed": false, "input_tokens": 58, "output_tokens": 8}
    }
  ]
}
```

```bash
dokimi memory probe recording.json --json
```

The probe scores exact, case-sensitive fact recall, aggregates verifier
outcomes and reported input and output tokens, and names trial arms that
regressed from `before`. Use `null` for a missing recalled fact. Supply all
three observations for each `(case, repeat)`. Record the token counts using the
same accounting in every arm and rerun incomplete sessions before recording
a match. The probe is an offline scorer. The caller runs Dream and the agent
sessions, and records their observations. Probe regressions are reported as
data. Invalid recordings exit 2.

Keep the snapshot identities or digests, the task prompt, the verifier, the
agent configuration and the run evidence alongside the recording so a later
run can reproduce the comparison.

## memory lint

```bash
dokimi memory lint ~/.claude/projects/<project>/memory
dokimi memory lint ~/.claude/projects/<project>/memory --json --fail-on warn
```

No model call. Each finding has a rule, a severity, a file and a line:

| rule | severity | what |
|---|---|---|
| `index-dead-link` | fail | the index links a file that does not exist, a directory, or a path outside the memory directory (code spans, fenced and indented code blocks and HTML comments hold no link; an escaped `\[` opens none; `tel:` and other URI schemes are not files; a reference definition that no link uses is not checked, but its file is not an orphan; a definition-shaped line directly under a prose line is still read as a definition, though Markdown would not render it as one) |
| `index-over-limit` | fail | the index is past the load limit (200 lines or 25KB, as Claude Code loads it) |
| `index-near-limit` | warn | over 80% of the limit |
| `index-missing` | warn | no `MEMORY.md` |
| `index-orphan` | warn | a top-level file the index never links |
| `frontmatter-missing`, `frontmatter-invalid`, `frontmatter-field` | warn | no frontmatter, not YAML, no `name`/`description`/`type` |
| `type-unknown` | warn | a type other than the four |
| `name-duplicate` | warn | two files share a `name` |
| `relative-date` | warn | "today", "next week", "вчера" on a line with no `YYYY-MM-DD` date (code spans, fenced blocks and HTML comments skipped) |
| `wikilink-dangling` | note | `[[x]]` matches no file stem or name (`-` and `_` fold) |
| `index-stray-separator` | note | `:,`, `,,` or a trailing `,` in an index line |

Exit 0 when there is no `fail` (no `warn` either with `--fail-on warn`), 1 otherwise, 2 when the path is
not a memory directory or its `MEMORY.md` cannot be read.
