### Fixed

- **A skill read through a pipe into `head` or `tail`, or with a glob, now counts in `skills_used`** ([#2152](https://github.com/intel/dokimi/issues/2152)). See `docs/repo-evaluation-contract.md` §4.1 and `docs/events-format.md`.
  - Piped reads: `cat .claude/skills/x/SKILL.md | head -80` and `head -n 100 SKILL.md | cat` gave no `read` event. They give one now, when every later stage is a `head` or `tail` that a search may be piped into, or a bare `cat`. Such a read fails only on a known exit of 1. A search piped into a bare `cat` is now in `guidance_searched`.
  - Glob operands: `cat .claude/skills/x/*`, `cat .claude/skills/*/SKILL.md` and `cd .claude/skills/x && cat *` still give no `read` event. The `command` event lists the operand in a new `globbed` field. `skills_used` and the exposure of `repo security --static-findings` match it against the installed skills' files, reading `*`, `?`, `[...]` and comma braces as Bash does.
  - Failed glob commands: a command that exits 1 keeps its `globbed`, since `cat` prints the files and exits 1 on a skill's subfolder. A Claude Code error keeps it too. The contract lists the exits that drop it.
  - Order: the skills of several operands count in the command's order, comma-brace alternatives in the order written. Reads named after the first glob operand count after the globs.
  - A file named beside a glob operand (`cat .claude/skills/x/SKILL.md .claude/skills/y/* | cat`) is a read.
  - Old batches: every count built on `read` events moves with the piped read (`guidance_read`, `tool_calls`, the exposure), so a rerun can show higher read counts.
