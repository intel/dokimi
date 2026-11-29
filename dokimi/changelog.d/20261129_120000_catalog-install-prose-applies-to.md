### Fixed

- **`catalog check` no longer warns `install-unpinned` for an install the text forbids or for a verb after `install,`** — a code span after `do not`, `don't`, `never` or `avoid` in its sentence (`Do not `pip install lemonade-sdk``) is not an install, and `pip install, changes PyTorch` in a sentence names no package. `description-no-when` now accepts `Applies to ...` as a "when" clause (#1330).
