### Changed

- **`catalog check` reads the installs of a fenced block as CommonMark does** — the `install-unpinned` check takes a skill's fenced blocks from the shared Markdown reader (`dokimi.markdown_blocks`): a fence in a block quote or a list item is code, read without the `>` or the item's indentation, a closing run indented four columns no longer closes a block, and a form feed or a Unicode line separator inside a block no longer ends a line. A run indented by a tab is indented code, not a fence.
