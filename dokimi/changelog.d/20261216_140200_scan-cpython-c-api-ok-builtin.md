<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` reads a CPython C API name that the running Python's headers declare, such as `PyDict_GetItemRef`, `Py_INCREF` or `PY_SSIZE_T_CLEAN`, as `ok_builtin`** — it failed under `identifiers = "fail"` unless the tracked code spelt it, so a repository wrote an `[[ignore]]` entry per name or a `Py*` prefix that also hid a misspelt one; the reason names the header (`` `PyDict_GetItemRef` is declared by the CPython headers (dictobject.h) ``), the headers are read only when a `Py`-shaped claim needs them (`Py`, `Py_` or `PY_` followed by a letter, after an optional `_`), a misspelt name or NumPy's `PyArray_Resize` keeps its verdict, and a Python with no `Python.h` keeps every verdict with one warning. An `[[ignore]]` entry such as `PyBUF_*` now matches nothing and is reported as unused.
