# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The scopes a tracked C, C++ or Rust file declares (namespaces, types, modules), for the identifier claim of an
``a::b`` name (contract §8, #2106)."""

from __future__ import annotations

import re

from dokimi.repos.l0.comments import CHAR, NUMBER, RAW, STRING

CXX_SUFFIXES = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".cu", ".cuh", ".ipp", ".tpp", ".inl")
_NAME = r"[A-Za-z_]\w*"
_ATTRIBUTE = r"\[\[[^\]]{0,200}\]\]\s*"
_ARGS = r"\([^()]*\)"
for _ in range(2):
    _ARGS = rf"\([^()]*(?:{_ARGS}[^()]*)*\)"
# A word with its `(...)` after it, nested up to three deep: `_GLIBCXX_VISIBILITY(default)`, `__attribute__((visibility(" ")))`
_MACRO = rf"(?!namespace\b){_NAME}(?:\s*{_ARGS})?"
# `namespace a {`, `inline namespace a {`, `namespace a::b {` (its first name), an alias `namespace a = b;`, an attribute
# `namespace [[deprecated]] a {` and a macro or `__attribute__` after the name
_DECLARED = re.compile(
    rf"\bnamespace\s+(?:{_ATTRIBUTE})*({_NAME})(?:\s*::\s*(?:inline\s+)?{_NAME})*(?:\s+{_MACRO})*\s*[{{=]")
# `class A {`, `struct A;`, `union A`, `enum A {`, `enum class A : int {`, with an attribute, an `alignas(...)` or an export
# macro before the name; `final` is never the name, so `class WIDGET final {` declares WIDGET
_TYPE = re.compile(
    rf"\b(?:class|struct|union|enum(?:\s+(?:class|struct))?)\s+(?:{_ATTRIBUTE}|alignas\s*{_ARGS}\s*)*"
    rf"(?:[A-Z][A-Z0-9_]*\s+)?(?!final\b)({_NAME})"
    r"\s*(?:final\s*)?(?:[{;]|:(?!:))")
# Rust: `mod a;`, `pub mod a {`, `struct A`, `enum A`, `trait A`, each also as a raw identifier `mod r#a`
_RUST = re.compile(rf"\b(?:mod|struct|enum|trait)\s+(?:r#)?({_NAME})")
# A Rust raw string `r"..."`, `br#"..."#`, `cr##"..."##` ends at its quote and as many `#` as it opened with (an unclosed one
# runs to the end)
_RUST_RAW = r'\b(?:b|c)?r(?P<hashes>#*)"(?s:.*?)(?:"(?P=hashes)|\Z)'

# A raw string (an unclosed one runs to the end), a number (so its `'` digit separator opens no character literal), an
# ordinary string, a character literal or a `//` comment to its line's end, none of which declares anything
_LITERAL = re.compile(rf"{RAW}|{NUMBER}|{STRING}|{CHAR}|//[^\n]*")
_RUST_LITERAL = re.compile(rf"{_RUST_RAW}|{NUMBER}|{STRING}|{CHAR}|//[^\n]*")


def declared(path: str, text: str) -> list[str]:
    """The names a C or C++ file declares as a scope (a namespace, the first of a nested ``a::b``, or a class, struct,
    union or enum) and a Rust file as a module or type; none for any other file. ``using namespace a;`` declares nothing,
    and neither does a string or character literal, or a ``//`` comment, that spells one."""
    lower = path.lower()
    if lower.endswith(".rs"):
        return _RUST.findall(_RUST_LITERAL.sub(" ", text))
    if not lower.endswith(CXX_SUFFIXES):
        return []
    plain = _LITERAL.sub(" ", text)
    return _DECLARED.findall(plain) + _TYPE.findall(plain)
