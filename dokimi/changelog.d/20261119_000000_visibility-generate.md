### Added

- **Discovery questions from cited evidence.** Generate product discovery questions, controls and usage drafts from cited evidence in a documentation snapshot or pinned Git revision. Compare overview, documentation, and graph context, with optional SCIP definitions.
- **Question budgets by family.** Allocate a fixed question budget across user problem families and record the generation quotas.
- **Coverage against user intents.** Review questions against independently authored user intents and report coverage by workflow and capability.
- **Import observed requests.** Import anonymized user requests into a development family plan and held-out, frequency-weighted intent reference.
- **Independent second judge.** Confirm intent coverage with an optional independent second judge and keep disputed verdicts for review.
- **Measure product discovery.** Measure discovery from model recall and optional GitHub or web search, with retrieval and recommendation ranks.
- **Qualify and report executable evaluations.** Link scenarios to executable user tasks, qualify verifiers with oracle and negative solutions, and join discovery and usage results in a Markdown report.
- **Compare installation and instruction variants.** Compare usage across instruction variants and install phases, with optional verifier stage markers.
- **Report experiment cost.** Report model call counts, known spend, and unpriced calls in visibility JSON output.
- **Preserve cost on verifier errors.** Keep usage cost in the JSON error response when a verifier stage file cannot be read.

### Changed

- **Keep known spend from partial task receipts.** `tasks run --json` includes the known subtotal in `cost.spent_usd` and keeps `cost.priced` false when a full receipt is unavailable.
