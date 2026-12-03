# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A literal configuration path of prose that is not there is ``fail``, not a build output that may be made later."""

from __future__ import annotations

import posixpath
import re
from typing import Callable

_LITERAL_CONFIG = re.compile(r"/?(?:[\w.-]+/)+[\w.-]+\.(?:ya?ml|toml|cfg|ini)$", re.IGNORECASE)


def config_fail(span: str, r: tuple[str, str] | None, exists: Callable[[str], bool]) -> tuple[str, str] | None:
    """``r`` of a prose ``span``, or ``fail`` when it is ``unresolved`` for a literal configuration file whose top directory is there."""
    if (r and r[0] == "unresolved" and r[1].startswith("tried ") and ";" not in r[1] and _LITERAL_CONFIG.fullmatch(span) and (
            len(top := posixpath.normpath(span).strip("/").split("/")) <= 2 or top[0] == ".." or exists(top[0]))):
        return "fail", f"{span} does not exist"
    return r
