### Fixed

- **An indented `---` inside a frontmatter value no longer ends the block.** In a `SKILL.md` whose multiline `description` contains an indented `---` line, dokimi cut the description there, lost the fields after it (such as `name`) and read them as body text. Only a `---` at the start of a line closes the block now, in the parser and in the skill, novelty, `repo run` arm and finding-location readers of the same block. A file whose only closing `---` is indented now counts as unclosed: move that line to the first column.
