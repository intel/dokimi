<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo reach`, `repo skill-reach`, `repo run` and `arms run` check the agent is signed in before the first paid call** — the reach commands write the profile's config files first, then make one zero-tool "reply ok" call under the same isolated environment the scenarios get; `repo run` makes it in the agent's own container, with the cells' mounts, credentials and network; `repo run` makes it only once the plan is valid and a cell is left to run, and counts its charge against `--max-usd`; `arms run` and `arms matrix-run` on a CLI provider (`claude-cli`, `codex-cli`, `copilot-cli`) ask the CLI's `auth status`, which calls no model. When it answers with a sign-in error ("Not logged in", an invalid key, `401 Unauthorized`), the run stops at once with exit 2 and one message naming the credential variables the profile passes through, instead of running every scenario into an error and reporting a matrix of `E`. Any other failure (a timeout, a usage limit, an overloaded API) lets the run go on as before. A signed-in check is one small model call (none for `arms run`); `--no-preflight` or `DOKIMI_NO_PREFLIGHT=1` skips it.
- **`--max-calls N`, a spend cap that needs no price** — on every command that takes the novelty `--max-usd` (`skill novelty`, `skill shorten`, the routing commands, `eval graph`, `catalog novelty`) and on `eval skill-coverage`. `catalog novelty` now takes `--max-calls` in place of its required `--max-usd`. It stops the run before its (N+1)th model call, all roles together, so it caps a CLI provider (`claude-cli`, `codex-cli`) that reports no price. Each provider request, a retry included, takes its slot before it is sent, so calls in flight cannot overshoot it; a reply replayed from `DOKIMI_RESPONSE_CACHE` sends no request and takes none. The stop is `reason: call_cap` in a partial record and exits 3, like a `--max-usd` stop; `eval skill-coverage` has no partial record, so it refuses a `--max-calls` below its two calls before the first one (exit 3), and a stop mid-run exits 1. In a `catalog novelty` sweep a call-capped skill counts its calls without a price: its row has `unpriced_calls` and the summary says the spend is not known.

### Changed

- **`--max-usd` on a CLI provider is refused before the first call** — a CLI login reports no charged price, so the cap used to stop the run after its first, paid call ("no price is known"). The refusal now names `--max-calls` instead.
