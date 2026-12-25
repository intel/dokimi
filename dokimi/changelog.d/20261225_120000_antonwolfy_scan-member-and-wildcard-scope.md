<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` looks a C++ member up in the type its name gives.** `` `Widget::draw` `` was `ok` while any tracked file had the word `draw`. When the tree declares `Widget` as a class, struct, union or enum, the claim is now `ok` only when a body of `Widget` has the word or some code spells `Widget::draw` (`void Widget<T>::draw() {}` too), and its reason names the file. Else it is `unresolved` when the member may come from a base class, a definition the tree lacks, an `#include` or a macro in the body, and otherwise fails as a name the tree lacks does (`unresolved_identifier` under the default `identifiers` setting). A committed baseline that holds an inherited member as `ok` reports it `fail_regressed` until it is written again. The note on a name of another library now says `is no namespace or type the tracked C/C++ files declare`, since a type is a scope too (#2133).
- **`repo scan` looks a `*` wildcard name up first in the file its line names, and says where the match is.** On a line such as `` Each `time_*` method of `benchmarks/bench.py` ``, the reason is `` `time_*` matches `time_fft` in benchmarks/bench.py ``, or, when that file has no match, `` `time_*` matches `time_budget` in other/util.py, not in benchmarks/bench.py, which the line names ``, where the claim stays `ok`. With no path on the line the reason names the first file that has the match, instead of `in tracked non-doc files` (#2136).
- **`repo scan` checks a dotted name whose last segment holds a `*` wildcard.** `` `pkg.bench.time_*` `` gave no claim. When a plain name such as `` `pkg.bench.time_fft` `` is a claim, the pattern is one too: `ok` when a word of the module's files matches it, naming the word and the file, and `fail` when none does. `` `pkg.*` ``, `` `pkg.bench.*` `` and a pattern that matches modules of the package (`` `tests.test_*` ``) stay without a claim (#2136).
