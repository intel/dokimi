<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- Publish grouped AI-Ready findings with durable IDs and evidence links, compare them
  across runs, link blockers to the scorecard, and recheck an individual finding.
- Keep Markdown evidence links usable when a scorecard and its evidence move together.
- Extract findings from release, agent and Choice records and rerun the matching
  release items, agent sessions or Choice draws. Reports show a dry-run command
  and the inputs needed for a live re-test.
- Preview GitHub issues for actionable findings and publish them on explicit request.
  Issue bodies name local evidence relative to the findings report, never by an
  absolute path.
