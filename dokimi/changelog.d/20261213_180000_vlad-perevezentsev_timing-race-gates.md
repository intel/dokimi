<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Tests that raced a short timeout against a child's start-up wait for the state they check (tests only; no command changes).** About 30 tests that needed a real process or thread to print a line, write a pid or set a trap before a timeout of 0.5 to 2 s now fire that timeout once the child has got there, or bound the wait generously, so a busy CI runner no longer fails them (the `test_explore_track` failure on #1917). `scripts/check_test_timing.py` now also fails a new `assert` that bounds a `time.monotonic()`, `perf_counter()` or `time.time()` difference from above and a `threading.Event().wait(...)` on an event made for the call, unless the line says why with `# timing-ok: <reason>` (#1596).
