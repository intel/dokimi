<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `{a,b}` brace in a manifest glob lists alternatives** — `guidance.globs`, `guidance.also_scan` and `useful.edit` read the `{`, `,` and `}` of `**/{AGENTS,CLAUDE}.md` or `src/{a,b}.h` as literal characters, so the glob matched no file and `repo scan` warned that it matched nothing. `dokimi.pattern_glob.match_posix_glob` now matches when any alternative does (nested braces and an empty alternative such as `a{,b}` too). A brace with no comma or no closing `}` stays literal, and a glob that would spell more than 16 alternatives reads each such brace as `*`, as the repository scan reads a code span; braces nested more than 32 deep are not expanded and match only their own literal text. The expansion moved from `dokimi.repos.l0.braces` to `dokimi.brace_alternatives`, which both use.
