# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Which code spans of a README or guidance file name an identifier (``std::vector``, ``MKL_THREADS``, ``snake_case``, ``_private_name``, ``CamelCase``)."""

from __future__ import annotations

import re

_SHAPES = re.compile(r"^[A-Za-z_]\w*(::\w+)+$|^_*[A-Z][A-Z0-9_]{3,}$|^[a-z][a-z0-9]*_[a-z0-9_]+$|^_+[a-z][a-z0-9_]*$")
_WORD = re.compile(r"\w+")
_LOWER = re.compile(r"[a-z]")
_UPPER = re.compile(r"[A-Z]")
_CAPS_RUN = re.compile(r"[A-Z][A-Z0-9]*")
_LOWER_RUN = re.compile(r"[a-z]+")
_ALNUM_RUN = re.compile(r"[A-Za-z0-9]*")


def _is_camel(span: str) -> bool:
    """``^[A-Z]\\w*[a-z]\\w*[A-Z]\\w*$``: a word that starts with a capital and has a lowercase letter before a capital.

    The first lowercase letter after the first character is the earliest one that can be followed by a
    capital, so two searches replace three overlapping runs (https://github.com/intel/dokimi/issues/999).
    """
    word = span[:-1] if span.endswith("\n") else span  # `$` also matches before a final line end
    if not _UPPER.match(word) or not _WORD.fullmatch(word):
        return False
    lower = _LOWER.search(word, 1)
    return lower is not None and _UPPER.search(word, lower.end()) is not None


def _is_private_word(span: str) -> bool:
    """``^_+[A-Z]\\w*[a-z]\\w*$``: underscores, then a capital-first word with a lowercase letter (``_Fft``, ``__Fft2D``).

    The leading underscore marks the word as code, so one capital is enough (#1747).
    """
    word = span[:-1] if span.endswith("\n") else span  # `$` also matches before a final line end
    rest = word.lstrip("_")
    return rest != word and bool(_UPPER.match(rest)) and bool(_WORD.fullmatch(rest)) and _LOWER.search(rest, 1) is not None


def _is_private_mixed(span: str) -> bool:
    """``^_+[a-z]\\w*[A-Z]\\w*$``: underscores, then a lowercase-first word with a capital (``_fooBar``, ``__getItem``) (#2139)."""
    word = span[:-1] if span.endswith("\n") else span  # `$` also matches before a final line end
    rest = word.lstrip("_")
    return rest != word and bool(_LOWER.match(rest)) and bool(_WORD.fullmatch(rest)) and _UPPER.search(rest) is not None


def _is_acronym_word(span: str) -> bool:
    """``^[A-Z][A-Z0-9]+[A-Z][a-z]{2,}[A-Za-z0-9]*$``: an acronym whose last capital starts a word (``MKLMemory``, ``UTF8String``).

    Three runs read in turn, so the regex's backtracking is never tried (#2075); ``CPUs`` and ``MP3s`` stay words.
    """
    word = span[:-1] if span.endswith("\n") else span  # `$` also matches before a final line end
    caps = _CAPS_RUN.match(word)
    if caps is None or caps.end() < 3 or not _UPPER.match(word, caps.end() - 1):
        return False
    lower = _LOWER_RUN.match(word, caps.end())
    return lower is not None and lower.end() - caps.end() >= 2 and _ALNUM_RUN.fullmatch(word, lower.end()) is not None


def is_identifier(span: str) -> bool:
    """``span`` is ``a::b``, ``SCREAMING_CASE``, ``snake_case`` or ``CamelCase``; any word character may fill a name.

    A snake_case name may hold digits after its first letter and may start with underscores
    (``fft_2d``, ``bench_fft1d``, ``_check_alignment``, ``__all__``); a plain word, ``_`` and ``type_`` are not names.
    A SCREAMING_CASE name may start with underscores (``_FFT_PRIVATE``), and so may a capital-first word with a
    lowercase letter (``_Fft``, ``__Fft2D``) or a lowercase-first word with a capital (``_fooBar``).
    A CamelCase name may start with an acronym and have one word after it (``MKLMemory``, ``HTTPServer``); the
    acronym may hold digits (``UTF8String``, ``X509Name``).
    """
    return (bool(_SHAPES.match(span)) or _is_camel(span) or _is_private_word(span) or _is_private_mixed(span)
            or _is_acronym_word(span))
