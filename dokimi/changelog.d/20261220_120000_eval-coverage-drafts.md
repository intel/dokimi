<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval draft-evals` drafts evals for the gaps.** A new paid leaf, separate from the map-only `eval coverage`:
  `dokimi eval draft-evals EVALS --graph GRAPH --draft-evals OUT`. It needs a complete coverage map (run `eval coverage`
  first; an unmapped eval exits 2 before any call). For each uncovered core and rare_critical node the model writes one
  draft eval in the user's own row shape (the same keys as the evals.json rows, `checks` or `assertions` or
  `expectations`; `expectations` only when no row has one). Each draft goes through the mapper once and is kept only
  when it maps back to its own node; a miss is listed with the nodes it did map to. Each kept draft records its target
  node, the graph digest, the model and the prompt version. The drafts go to `OUT` as `eval_drafts.v1`, labelled
  `draft: true`, with a `self_check`. Your evals and the coverage map are never written. `OUT` is validated before any
  paid call: a symlink (a loop too), a directory, a FIFO or a socket, a missing parent, an unwritable path, an input
  file, or the map's `.rejected` sidecar is refused with exit 2. If `OUT` cannot be written after the paid calls, a
  copy of the drafts is saved to a temp directory and the error names it. Paid, within `--max-usd` and `--max-calls`.
  There is no resume: a rerun drafts every target again.
- **A permanent provider error stops `eval coverage` at the first failing call** (no key, an unknown model, a refused
  account). The mappings paid for so far are kept, and the run exits 1 with `status: partial` and a message to fix the
  provider and rerun. Before, every remaining eval failed one by one. Provider error text is redacted before it is saved.
