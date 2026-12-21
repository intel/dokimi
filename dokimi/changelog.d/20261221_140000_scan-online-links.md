<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`dokimi repo scan --online` checks the `http(s)` links of the scanned files, and `repo-eval.yml` takes a `scan-online: true` input that passes it** — a link to another site gave no claim, so a dead documentation link in `AGENTS.md` or an `also_scan` doc passed every scan (four `404` pages of a docs site did). With `--online`, each distinct inline link and reference definition target outside code is requested once, with the probe of `catalog check --online`: a `404` or `410` answer, or a host that does not resolve while another probe of the run got an answer, is a `warn` finding `link-dead` (`link <url> returned 404`) at the file and line that names it, in the text report, in the `--json` subjects and in `report summary --format annotations`. It is a finding, never a claim: no claim, count, baseline comparison, verdict or exit code changes, with `--fail-on fail` too. The report's new optional `online` block (`repo_readiness.v1`, widened in place) counts the URLs checked and not checked and lists the dead links; a scan without `--online` makes no request and is unchanged. `scan-online: true` adds the option to the head scans of the `scan` job and leaves the scan of the base for `scan-baseline` offline; any other non-empty value is refused.
