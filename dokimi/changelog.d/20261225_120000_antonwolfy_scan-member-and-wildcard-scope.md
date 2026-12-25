<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` looks a C++ member up in the type its name gives.** `` `Widget::draw` `` was `ok` while any tracked file had the word `draw`. When the tree declares `Widget` as a class, struct, union or enum, the claim is now `ok` only when a body of `Widget` has the word or some code spells `Widget::draw` (`void Widget<T>::draw() {}` too), and its reason names the file. Else it is `unresolved` when the member may come from a base class, a definition the tree lacks, an `#include` or a macro in the body, and otherwise fails as a name the tree lacks does (`unresolved_identifier` under the default `identifiers` setting). A committed baseline that holds an inherited member as `ok` reports it `fail_regressed` until it is written again. The note on a name of another library now says `is no namespace or type the tracked C/C++ files declare`, since a type is a scope too (#2133).
