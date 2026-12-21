<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **A `release check` quickstart block can be Python** — `"language": "python"` on the `install` or `run` block of a `release_check_spec.v1` writes the block to a file in the check's workspace and runs `python <file>` in the same shell session, with the fresh environment's interpreter. Without it a block is a shell block, as before (#1996).
- **A rendered HTML page is read by its `<pre>` blocks** — block N of an HTML quickstart source is the Nth visible `<pre>`: tags dropped, character references decoded, line numbers (`linenos`, `lineno`, `linenodiv`) left out, and hidden, `script`, `style`, `template` and `noscript` content not counted, and a `<pre>` written inside a `textarea` or `title` (text in a browser) no block (#1996).

### Fixed

- **`release check` no longer records a harness limit as a product FAIL, or runs prose in a shell** — a reStructuredText source (a `.rst` or `.rst.txt` name, or a `.. name::` directive outside a backtick fence), an AsciiDoc source, a notebook, a Markdown fence with no closing fence and an HTML `<pre>` with no closing tag are now `INCONCLUSIVE` (exit 3) with a reason that names the format, and nothing is run. An HTML page gave `FAIL` `document has no fenced block 1`, and a `.rst` source was run as shell (#1996).
