### Fixed

- **A run of blanks at a command start is read in linear time** — `catalog check` no longer takes 4 s for a line of 16,000 blanks before a command in a `SKILL.md` or bundled script: the echo matcher in `command_shell` is not tried at a blank, and the text it reads is unchanged.
