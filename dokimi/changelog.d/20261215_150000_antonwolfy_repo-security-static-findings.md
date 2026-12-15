<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo security --static-findings`: whether the run showed what a static scan found.** `dokimi repo security BATCH --baseline ARM --static-findings FILE_OR_DIR` reads SkillSpector JSON reports (2.11.2) and adds a `static_findings` section to the report and to the `security_report.v1` artifact (an optional key). A group of findings (skill, rule id, matched token) is mapped to a class (`dokimi/repos/skillspector_map.json`) or listed as `not measurable` with a reason (`not a behaviour`, `no class`, `sensor off`, `needs exec.log`, `unmapped rule`, `no arm with this skill`). A mapped group is linked to the run findings of its class that hold its token, tested per skill arm and model against the baseline cells of the same tasks (one-sided Fisher, Holm over the skill's groups) and gets a state: `confirmed`, `observed`, `not observed` (with the upper bound of its rate), `not exercised`. A group whose locations are all suppressed in the report is marked `accepted`. Reports of one skill are merged before the test; a denied or failed load, or a file of another skill or a longer name, is no exposure; an arm with a task the baseline did not measure is not tested; a report location written with `\` or a leading `./`, and a read path written with `\`, are read as the `/` path; a misshapen `_eval/skills.json` (a pin that is not a `[name, hash]` pair of strings included) exits 2. The section is report only: no exit code changes. See `docs/behavioural-security.md` (#360).
