<!-- Copyright (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
### Added

- Resume Docker task sweeps from per-attempt receipts and regrade a declared file submission without another solver call.
- List task journals in the runs root, inspect their contents, and retain the price source and coverage when saving a submission before verification.
- Resume reuses scored solver and verifier timeouts, retaining them as misses in the pass rate.
- Resume reuses a completed verdict when a declared submission contains a nonregular file. Regular files retain their original permissions when regraded.
- A refused resume names the plan keys that differ, such as the dokimi commit.
