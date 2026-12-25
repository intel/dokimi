<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: the C file Meson's Cython step writes for the `.pyx` source of a Meson `extension_module` is settled from that call, so a claim naming `_impl.pyx.c` is `unresolved` with the rule and `generated = "ignore"` makes it `unresolved_ignored`.** For each literal `.pyx` string among the sources of `extension_module('_impl', 'src/_impl.pyx')` or `py.extension_module(...)` the scan declares `<file name>.c` (`_impl.pyx.c`, the name Meson gives the output), or `<file name>.cpp` instead when `override_options` holds the literal string `cython_language=cpp`, as the output of an `extension_module` rule. A source that is a variable, a call or a concatenation, a source of another suffix and a `sources:` keyword declare nothing (#1735).
