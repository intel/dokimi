### Added

- **`eval coverage --draft-evals OUT` drafts evals for the gaps.** For each uncovered core and rare_critical node of the
  need graph, the model writes one draft eval (the evals.json row shape: `id`, `prompt`, `expected_output`,
  `expectations`). Each draft goes through the mapper once (one draw, whatever `--draws` says) and is kept only when it maps back to its
  own node; a miss is listed with the nodes it did map to. The drafts go to `OUT` as `eval_drafts.v1`, labelled
  `draft: true` in the envelope with a `self_check` (checked, kept, missed, hit rate). Your evals are never written,
  and an output that would overwrite an input is refused. Paid, within `--max-usd` and `--max-calls`. The drafts run
  only when the map is whole.
- **A permanent provider error stops `eval coverage` at the first failing call** (no key, an unknown model, a refused
  account). The mappings paid for so far are kept, and the run exits 1 with `status: partial` and a message to fix the
  provider and rerun. Before, every remaining eval failed one by one.
