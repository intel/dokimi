# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The C++ namespaces a tracked C or C++ file declares, for the identifier claim of an ``a::b`` name (contract §8,
#2106)."""

from __future__ import annotations

import re

CXX_SUFFIXES = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".cu", ".cuh", ".ipp", ".tpp", ".inl")
# `namespace a {`, `inline namespace a {`, `namespace a::b {` (its first name) and an alias `namespace a = b;`
_DECLARED = re.compile(r"\bnamespace\s+([A-Za-z_]\w*)(?:\s*::\s*(?:inline\s+)?[A-Za-z_]\w*)*\s*[{=]")

# A raw string (an unclosed one runs to the end), an ordinary string (a backslash-newline continues it, an unclosed one
# ends at its line's end), a character literal of up to 8 units or a `//` comment to its line's end, none of which declares anything
_LITERAL = re.compile(
    r"""R"(?P<delim>[^()\\\s"]{0,16})\((?s:.*?)(?:\)(?P=delim)"|\Z)|"(?:[^"\\\n]|\\[\s\S]?)*(?:"|(?=\n)|\Z)|'(?:[^'\\\n]|\\.){1,8}'|//[^\n]*""")


def declared(path: str, text: str) -> list[str]:
    """The names the namespace declarations of a C or C++ file declare, the first of a nested ``a::b``; none for any
    other file. ``using namespace a;`` declares nothing, and neither does a string or character literal, or a ``//``
    comment, that spells one."""
    return _DECLARED.findall(_LITERAL.sub(" ", text)) if path.lower().endswith(CXX_SUFFIXES) else []
