<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` reads a C++ name `a::b` in a namespace the tree never declares as `unresolved`, not `fail`.** A name such as `sycl::handler::host_task` or `std::launder` whose last segment the tracked non-doc files lack, and whose first segment no tracked C or C++ file declares as a namespace (`namespace a {`, `inline namespace a {`, `namespace a::b {`, `namespace a = ...;`), is `unresolved` under either `identifiers` setting, with the note ``; `sycl` is no namespace the tracked C/C++ files declare, so it is likely a name of another library``; an `[[ignore]]` entry settles it. A name in a namespace the tree declares keeps its check, so `toy::keep_alvie` still fails with `identifiers = "fail"`. A namespace written with an attribute or a macro (`namespace [[deprecated]] a {`, `namespace std _GLIBCXX_VISIBILITY(default) {`), a class, struct, union or enum of the tree (`Widget::rnu` beside `class Widget`), and a Rust `mod`, `struct`, `enum` or `trait` (also as a raw identifier `mod r#a`; one that a Rust raw string `r#"..."#` spells declares none) are scopes of the tree too, and so is a namespace after a C++ raw string that holds `/*`. A Rust block comment nests, so a `mod a;` after an inner `/* ... */` inside an outer one is still comment text and declares nothing. A typo in the first segment, or any such name in a tree with no C or C++ file, is now `unresolved` too (#2106).
