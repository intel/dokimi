<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks a snake_case name with a digit or a leading underscore** (#1738) — a code span such as `fft_2d`, `bench_fft1d`, `_check_alignment` or `__all__` is now an identifier claim, so `identifiers = "fail"` catches the rename of one. Before, only a name of lowercase letters and underscores, starting with a letter, was a claim. A plain word (`foo`), a bare `_` and a name with only a trailing underscore (`type_`) are still not. A platform or version token such as `x86_64` or `utf_8` now is a claim too and resolves against the tracked non-doc files like any other name.
