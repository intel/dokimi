### Fixed

- **`repo inspect` lists, and `guidance.instructions: all` scans, the Codex project skills** — a `SKILL.md` below `.agents/skills/` or `.codex/skills/` (nested `skills/<group>/<skill>` included) is an instruction file for the `codex` harness, like the one under `.claude/skills/`. Before, `repo inspect` did not list it, `instructions: all` did not read it, and the `instruction file not scanned` warning did not name it, so a stale path in it passed `repo scan --fail-on fail`. A repository with such a skill now has more instruction files and may fail a claim that passed before.
