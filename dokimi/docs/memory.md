<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Agent memory

`dokimi memory` treats an agent's memory store as a subject (tracking issue
[#728](https://github.com/intel/dokimi/issues/728)). The first reader is Claude Code auto memory,
`~/.claude/projects/<project>/memory/`: a `MEMORY.md` index whose first 200 lines or 25KB load at
every session start, and one topic file per memory with YAML frontmatter (`name`, `description`,
`type`: user, feedback, project or reference). For lint, files under `archive/` count toward the
store size and are exempt from the checks and the index requirement. A memory directory or its
`archive/` directory that cannot be listed is an input error (exit 2).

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
