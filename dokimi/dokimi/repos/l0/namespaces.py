# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The C++ namespaces a tracked C or C++ file declares, for the identifier claim of an ``a::b`` name (contract §8,
#2106)."""

from __future__ import annotations

import re

CXX_SUFFIXES = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".cu", ".cuh", ".ipp", ".tpp", ".inl")
# `namespace a {`, `inline namespace a {`, `namespace a::b {` (its first name) and an alias `namespace a = b;`
_DECLARED = re.compile(r"\bnamespace\s+([A-Za-z_]\w*)(?:\s*::\s*(?:inline\s+)?[A-Za-z_]\w*)*\s*[{=]")


def declared(path: str, text: str) -> list[str]:
    """The names the namespace declarations of a C or C++ file declare, the first of a nested ``a::b``; none for any
    other file. ``using namespace a;`` declares nothing."""
    return _DECLARED.findall(text) if path.lower().endswith(CXX_SUFFIXES) else []
