<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`agent run` and `scan choice` take `--max-usd` and `--max-calls`, and `agent run` takes `--dry-run`** (#1997). `--max-calls` is exact; `--max-usd` is checked before each call or session, so one that started below the cap can take the total past it. A run starts nothing once a cap is reached, keeps what finished, marks the file `partial` and exits 3: `agent run` writes `agent-run.json` with the finished sessions and no `usage` or `helpers` scores, `scan choice` writes `--out` with the answers made (one the stop reached before its judge call stays as an ungraded `INCONCLUSIVE` row) and the rest as NOT RUN rows, and a summary that holds either has no Choice value. With `--json` the document is `budget_stopped` with `cost.cap_usd` and a `limits` entry of `max_usd` or `max_calls`. The `--max-calls` of `agent run` counts sessions, not model calls. A web-search answer has no price, so `--max-usd` stops a scan at its first web call and a web scan under `--max-usd` is refused before any call (exit 3) with a pointer to `--max-calls`; an agent that reports no price (codex) and a CLI-login provider are refused with exit 2. `scan choice --dry-run --max-usd` adds a list-price `estimate`, and a real run whose estimate passes the cap is refused before its first call. `agent run --dry-run` prints the planned sessions and the controls it would check, starts no session and makes no `--out-dir`. `partial.answers_done` counts the rows that kept an answer, not the rows the stop did not reach. A billed reply with no choices counts in the cap like any other call. A `--mode docker` or `--mode harbor` session killed at its time limit with no reported cost stops a `--max-usd` run, as a host session does. `load_artifact` refuses a partial `choice_scan` or `agent_run`, so `scan review` and `scorecard` do not read a capped run as a complete one.

### Changed

- **`choice_scan.v1` and `agent_run.v1` declare an optional `partial` block** (`reason`, `message`, and the answers or sessions done of those planned); files written before it validate as before.
