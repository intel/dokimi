<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: a module part of a dotted name is looked up in its package, so `pkg.sub.func` fails once `pkg/sub.py` is deleted though another file of the tree has the word `sub`.** The segment after a package must now be a word of the code of the package's own files, a module a build rule declares (`Extension("pkg._ext", ...)`, cffi, Meson `extension_module`, the CMake commands the contract lists, the setuptools and maturin tables of `pyproject.toml`), or a file a `.gitignore` or build rule names; a word that only a comment has no longer counts. The claim is `unresolved` when a build file declares an extension under a computed name and has the word. A claim that was `ok` only through an unrelated file now fails, also with the default `identifiers` setting; a repository that builds its extension with a rule the scan does not read can declare the name in `[[ignore]]` (#2132, #2142).
