# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Whether a case of the bad-path contract read its file (#1961, #2057).

A case counts only when the command answered the bad value differently from the good one. The two values differ in
their path alone, so the paths are taken out of both answers first: the whole path, the directory (``good`` or ``bad``)
a name derived from it sits in (``<dir>/answers_crossjudge.json``), and the temporary directory of the run. The bad value
of a file reader has the good value's file name, so a name derived from the file name alone is the same in both.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.cli_faults import Result

# `<tmp>/root/good/x` and `<tmp>/root/bad/x`, or `good/x` and `bad/x` for a value typed relative to the working directory.
_HARNESS_DIR = re.compile(r"(<tmp>[\\/]root[\\/])(?:good|bad)(?=[\\/])|(?<![\w.<>\\/-])(?:good|bad)(?=[\\/])")


def normal(text: str) -> str:
    """``text`` with the temporary directory of a run (``/tmp/...`` or ``C:\\...``) replaced by ``<tmp>``."""
    return re.sub(r"(?:[A-Za-z]:)?[\\/][^\s:'\"]*dokimi-faults-[^/\\\s]*", "<tmp>", text)


def answer(result: Result) -> tuple[int, str, str]:
    """A result as the command answered it: the value it was given, the directory it sits in and the temporary directory replaced."""
    def clean(text: str) -> str:
        if result.path:  # the whole path, not a piece of a longer name or path
            text = re.sub(rf"(?<![\w./-]){re.escape(result.path)}(?![\w-])", "<path>", text)
        return _HARNESS_DIR.sub(lambda m: f"{m.group(1)}<dir>" if m.group(1) else "<dir>", normal(text))

    return result.code, clean(result.out), clean(result.err)


def reached(case_result: Result, good: Result) -> bool:
    """A case counts only when the command answered it differently from the good value, its path aside (#1961).

    A command that refuses the good value by its name, with a message naming the path, answers every bad
    file differently by that path alone; such a case never read the file. The same goes for a file it writes next to
    the input under a name derived from the input's: `answers_crossjudge.json` beside `good/answers` and beside `bad/answers` (#2057).
    """
    return answer(case_result) != answer(good)
