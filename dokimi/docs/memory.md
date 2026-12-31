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

## Measure the memory budget

```bash
dokimi memory budget before-dream session-a.jsonl session-b.jsonl --memory-root /original/memory --json
dokimi memory budget after-dream --json
```

The budget is an offline, read-only size report. `data.files` maps snapshot
paths to their on-disk byte sizes, including archived Markdown. Startup
uses only `MEMORY.md`. `startup_bytes_per_session` counts its raw prefix up
to 200 LF-delimited lines or 25 KiB, whichever comes first. An absent index
has zero startup bytes. The report gives the full index size and the bytes
beyond the limit so you can see which part of a reduction affects startup.

With logs, `data.observed.sessions` counts top-level session groups after
merging overlapping logs. `startup_bytes` projects one index load per such
group. Standalone subagent transcripts contribute confirmed on-demand
accesses even when their top-level session log is absent. `on_demand_full_file_bytes` sums one
current full-file size for each confirmed read and each recorded injection.
`on_demand_by_path` gives that estimate per file, including any explicit
access to the index. With logs, the text report shows that estimate next to
each file size. Failed or unconfirmed reads do not contribute.
`accesses_without_snapshot_size` counts confirmed reads and injections
under the memory root with no file size in the snapshot. Those accesses
contribute only to this count.
`read_errors` reports skipped evidence. The log projection uses the current
snapshot, even when a historical access read a different version or only part
of a file. These sizes exclude prompt framing and are independent of model
tokenization. Without logs, `observed` is null. `--memory-root` requires logs.
Invalid snapshot or log paths exit 2. This includes empty directories and
repository roots without a memory index.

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

## Prepare and check a Dream pass

Use frozen copies of the memory directory. Compare your previous snapshot to the
current copy before Dream. Supply the resulting brief to your consolidation
process and save its result as a separate snapshot.

```bash
printf '%s\n' '{"note":"Use the default channel for fallback.","scope":["defaults.md"]}' > event.json
dokimi memory brief last-snapshot pre-dream --event event.json --json > brief.json
# Run Dream with the brief and save the resulting memory as post-dream.
printf '%s\n' '["defaults.md"]' > protect.json
dokimi memory diff pre-dream post-dream --protect protect.json --json > retention.json
```

### Derive an event from Claude Code sessions

With frozen baseline and target snapshots, pass the JSONL logs from the
sessions that belong to that interval. If the target is a copy, pass the
original absolute memory directory to match the logged tool paths. Without
that directory, an unmapped confirmed read ending in a target note's relative
path makes the scope unknown.

```bash
set -o pipefail
dokimi memory event last-snapshot pre-dream session.jsonl \
  --memory-root /original/memory --json | jq '.data' > event.json
dokimi memory brief last-snapshot pre-dream --event event.json --json > brief.json
```

The free, offline command emits `memory_event.v1` under `data`. It records
confirmed `Read` calls, explicit memory injections, user references written
as `` `memory:defaults.md` ``, and new, changed or exactly moved notes. It
follows rendered relative Markdown links to other notes and wikilinks that
match a path, unique filename, or unique frontmatter name. It treats `MEMORY.md` as a catalog.
The event's `paths` lists the signals for each selected path. The generated
`note` contains the selected filenames and signal labels. Grep and Glob calls with
explicit in-store paths, and Glob patterns or shell commands naming the
store, cause an unresolved-access fallback. Use a hand-written event when
a session depends on evidence the logs do not identify by path.

Session read errors, unconfirmed in-store reads, unresolved memory paths or
note links, unpaired removals, or no path evidence leave `scope` null with
`fallback_reasons`. Brief then reads the full target. A generated event also
falls back to a full brief if the target's Markdown bytes or paths have
changed since generation. An unreadable input log or invalid snapshot is an
input error (exit 2). Use `set -o pipefail` in Bash to propagate errors from
`memory event` through the pipeline.

### memory brief

The caller supplies the session evidence in the optional string field `note`
and determines whether `scope` names every dependency needed to interpret it.
With a complete scope, the brief includes the evidence, new or modified note
text and every named dependency in the target snapshot, including unchanged
files. An exact move is listed with its possible destination paths. Its text
is already present in the baseline and is included if the scope requests the
destination. Every disappeared path is listed for review, including move
sources.

An explicit empty scope (`[]`) selects file changes only and keeps any supplied
evidence. A missing event, omitted or null scope, or a dependency missing from
the target selects the entire target. The output gives the mode, the reason,
the number of included files and the UTF-8 byte total of their contents plus
any evidence text. The byte total excludes paths and formatting. With
`--json`, the `cli_output.v1` document holds the brief under `data`, including
the evidence under `event` and the selected file contents under `notes`.

### memory diff

The diff lists `added`, `modified` and `removed` paths. It also maps each
disappeared path with matching bytes at new or modified paths to all of those
move candidates under `moved`. A copy of a note that stays at its original path
is an addition. Move candidates describe observed bytes and paths.

With `--protect`, supply a JSON array of paths from the baseline. The
`protected` map reports `unchanged` when the same bytes are still at the
original path, `relocated` when the bytes occur elsewhere, and `review` when
there is no exact match. `paths` lists the matching locations used for that
outcome. Exit 0 means the diff ran successfully and, when protection was
requested, all protected contents survived. Exit 1 means at least one
protected note requires review. Exit 2 means invalid input, including an
unknown protected path. The diff and the protection verdict are under
`data` and `verdict` respectively with `--json`.

Byte-for-byte preservation checks what survived. An agent's ability to find
the content in its next session depends on its index, links and retrieval.
An exact move to `archive/` can change that behavior.

Both commands are offline and read-only. They read regular Markdown files
recursively, including `MEMORY.md` and `archive/`. Unreadable inputs and
symbolic links within or at the root of a snapshot are input errors. Brief
requires UTF-8 text for selected notes. Paths in the scope and protection
files use snapshot-relative names with `/` separators. Absolute paths and
`.` or `..` segments are invalid. A drive-like prefix or a backslash is valid
only as a literal part of a filename present in the snapshot. Equal inputs
produce the same report data.
Set `DOKIMI_RUN_ID` to a fixed value when comparing entire JSON envelopes.

## Import a frozen snapshot

```bash
dokimi memory ingest claude-code before-dream --out baseline.json
dokimi memory ingest openclaw workspace --out openclaw.json
dokimi memory ingest letta blocks.json --out letta.json
```

The local adapters write `memory_snapshot.v1` with the note paths, UTF-8 text
and a SHA-256 digest of the sorted note map. Claude Code includes recursive
Markdown, including the index and archive. OpenClaw includes `MEMORY.md`
and `memory/YYYY-MM-DD.md`. For Letta, pass a JSON array of exported core
memory blocks with string fields `id`, `label` and `value`. IDs become filenames
under `blocks/`. The adapters read local files and leave their inputs in place.
The digest covers the imported text, including its line endings. Dream uses
Claude Code's layout and its index rules.

## Propose, test and apply a Dream pass

Keep proposal artifacts in a private directory outside the snapshots on a
filesystem that supports hard links. A Dream
call sends the selected notes and event evidence to the chosen model. The saved
`memory_dream.v1` includes both complete snapshots so rollback has the original
bytes. The patch printed to stdout may also contain private text.

```bash
dokimi memory ingest claude-code before-session --out baseline.json
printf '%s\n' '{"note":"The green channel is now retired.","scope":["router.md","defaults.md"]}' > event.json
printf '%s\n' '["defaults.md"]' > protect.json
MODEL=amazon-bedrock/claude-opus-5-5
dokimi memory dream memory-dir --previous baseline.json --event event.json \
  --protect protect.json --model "$MODEL" --dry-run
dokimi memory dream memory-dir --previous baseline.json --event event.json \
  --protect protect.json --model "$MODEL" --max-usd 1 --out scoped.json
```

The caller supplies the scope. Dream adds the index when it builds a scoped
brief and falls back to the full snapshot when scope or dependencies are
unknown. The previous snapshot helps select changed notes. An explicit empty
scope selects file changes and the index. Repeat `--log` to protect notes
observed in Claude Code sessions as well as paths named by `--protect`.
Dream refuses a log with read errors before the model call.
The index is still editable unless explicitly protected. A protected topic
keeps its bytes at the original path or moves unchanged to `archive/`.
Dokimi checks the proposal on a copy using diff, lint and grounding, and saves a reviewable
proposal even when a check fails. Create a new proposal after resolving a failed check. `--repo` checks Git references. `--gh`
enables GitHub lookups. `--max-usd` compares a price estimate with the cap before
the Dream call. The default reply budget is 4,096 tokens for the complete operations JSON,
including the full text of every rewritten note. A long index can exceed this even within
the lint size limit. Set `--max-output-tokens` to a larger value supported by your model
(for example `8192`) and run `--dry-run` to price that same budget. This ceiling applies to API providers. CLI-backed models
use their own output limit. Change the example model to an API model available to you.

To test recall, make a full-context proposal from the same current snapshot
using the same baseline, protection, Dream model and flags, setting the event scope to `null` to keep the same evidence, and save it as
`full.json`. Give each case a prompt, the exact fact it should recall and
the exact task output it should return. For example, save this as `cases.json`.

```json
[
  {"case":"fallback","prompt":"Find the fallback channel in memory and return its name in uppercase.",
   "expected_fact":"teal","expected_output":"TEAL"}
]
```

```bash
dokimi memory recall full.json scoped.json cases.json --model "$MODEL" --max-usd 1 --out recall.json
dokimi memory probe recall.json
dokimi memory apply memory-dir scoped.json --probe-recording recall.json
dokimi memory rollback memory-dir scoped.json
```

Recall runs fresh API model conversations with the bounded index and a
read-only tool that can return individual files from the frozen snapshot.
It compares the original and both candidates using the same prompts and
scores exact strings. The default allows four model calls per case per
snapshot. With `--max-usd`, recall checks the spend and estimated next call
before each turn, and a budget stop leaves no recording. Each recording includes the hashes of the three snapshots.
With `--json`, Dream and recall report recorded model spend even if saving
the result fails.
Byte-for-byte retention and the ability of a later session to find and use
a note are separate properties. This controlled recall test exercises note
discovery and exact task output. A live Claude Code session also depends on
its own runtime, tools and workspace.

Review the patch before applying the plan, and close sessions that may write
to the directory. Apply checks protection, new lint failures and newly stale
references using the supplied `--repo` and `--gh` options. If you made the
proposal with those options, repeat them to refresh grounding before apply.
With `--probe-recording`, apply rejects a regression for the selected
candidate when the original session passed that measure. If no trial of the original
succeeded at both recall and task output, apply exits 3 (inconclusive) and leaves
the store untouched. A measured regression still fails the gate with exit 1.
A recall measurement and a skipped Dream both emit a null JSON verdict. Apply and rollback
verify that the live Markdown matches the saved source for the operation.
Both commands leave the directory alone when it already matches the target.
If the process is interrupted between directory renames, the old directory
is available under `.<directory>.dokimi-dream/original` next to the live
directory. Inspect those directories with writers stopped before restoring
the original or cleaning up the transaction. Apply stops if the staged copy
cannot preserve the current files, modes, ownership and group. A note moved
to the archive keeps its mode through apply and rollback. An empty archive
directory can remain after rollback. A failed apply that left the live
directory in place removes its staged copy. If cleanup fails after installation,
the command exits 2, reports that the update was installed and names the transaction.

A scheduler such as cron can run the following command once per day. Use
absolute paths for the memory directory, saved baseline and proposal directory
in the scheduled job.

```bash
dokimi memory dream "$MEMORY_DIR" --previous "$BASELINE" \
  --min-index-growth-bytes 2048 --model "$MODEL" --max-usd 1 \
  --out "$PROPOSALS/$(date -u +%Y%m%d).json"
```

It skips proposals until the index grows by at least 2 KiB relative to the
baseline. Skipped runs make no model call and write no proposal. Capture a new
baseline when you want growth to be measured from a new point. Keep apply and
rollback as review steps in that workflow. Dokimi exits 1 for a rejected
proposal or a conflicting snapshot, 2 for invalid input or a filesystem error, and 3 when the Dream
price estimate exceeds the configured cap or is unavailable.

Install the on-demand Dream skill with Hermes Skills Hub:

```bash
hermes skills install intel/dokimi/dokimi/data/skills/hermes-memory-review
```

The hub installs the helper alongside the instructions. On Linux or macOS, install the Dokimi CLI in an active Python 3.11+ environment with `python -m pip install dokimi==0.3.0`. With that environment on PATH, use the skill to price and check a proposal on frozen copies of profile memory or the dreaming provider’s Markdown wiki. [Skill source](https://github.com/intel/dokimi/tree/main/dokimi/data/skills/hermes-memory-review)

## Review an OpenClaw daily note

The standalone [OpenClaw memory review plugin](https://github.com/intel/dokimi/tree/main/dokimi/integrations/openclaw-memory-review)
compares a daily note with the standing report-format preference in a private file workspace.
Its owner-facing CLI prepares a diff, checks the reviewed inputs on approval and supports undo.
For the plugin runtime, install `dokimi==0.3.0` and the [plugin requirements](https://github.com/intel/dokimi/blob/main/dokimi/integrations/openclaw-memory-review/requirements.txt) into the Python environment selected by `DOKIMI_PYTHON`.
