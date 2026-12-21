# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""CPython C API names and the headers that declare them."""

from __future__ import annotations

import re

_C_API_SHAPE = r"_?(?:Py(?:_[A-Za-z]|[A-Z])|PY_[A-Za-z])\w*"  # `PyDict_GetItemRef`, `PyBUF_WRITABLE`, `Py_INCREF`, `PY_SSIZE_T_CLEAN`
C_API_NAME = re.compile(_C_API_SHAPE)
_C_API_WORD = re.compile(rf"(?<!\w){_C_API_SHAPE}")


class CHeaders:
    """The C API names the running Python's headers (``sysconfig.get_path("include")``) declare, read on the first
    lookup and once; ``problems`` says why they could not be read (#1875)."""

    def __init__(self) -> None:
        self._names: dict[str, str] | None = None
        self.problems: list[str] = []

    def header(self, name: str) -> str | None:
        """The first header, in sorted order and relative to the include directory, that holds the word ``name``."""
        if self._names is None:
            self._names = self._read()
        return self._names.get(name)

    def _read(self) -> dict[str, str]:
        import os
        import sysconfig

        include = sysconfig.get_path("include")
        keeps = "so a C API name keeps its verdict"
        if not include or not os.path.isfile(os.path.join(include, "Python.h")):
            self.problems.append(f"CPython headers not read: {include or 'the running Python names no include directory'}"
                                 f"{' has no Python.h' if include else ''}, {keeps}")
            return {}
        failed: list[OSError] = []
        headers = sorted(os.path.relpath(os.path.join(top, n), include).replace(os.sep, "/")
                         for top, _, names in os.walk(include, onerror=failed.append) for n in names if n.endswith(".h"))
        names: dict[str, str] = {}
        try:
            for rel in headers:
                with open(os.path.join(include, rel), encoding="utf-8", errors="replace") as fh:
                    for word in _C_API_WORD.findall(fh.read()):
                        names.setdefault(word, rel)
        except OSError as exc:
            failed.append(exc)
        if failed:
            self.problems.append(f"CPython headers not read: {failed[0].filename} under {include} cannot be read "
                                 f"({failed[0].strerror}), {keeps}")
            return {}
        return names
