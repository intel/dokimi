# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The input kind "a number the parser cannot convert" (#2292): an integer past Python's 4300-digit limit."""

from __future__ import annotations

import json

HUGE = "9" * 5000
# each is one JSON value holding such an integer
SHAPES = {"value": HUGE, "nested": '{"a": {"b": [{"c": ' + HUGE + "}]}}", "list": f"[1, {HUGE}, 2]",
          "negative": "-" + HUGE}
# the same in YAML block syntax, as the value of a mapping key
YAML_SHAPES = {"value": f" {HUGE}", "nested": f"\n  a:\n    b:\n      c: {HUGE}", "list": f"\n  - 1\n  - {HUGE}",
               "negative": f" -{HUGE}"}
CONTROL = "1e5000"  # parses: a float in JSON, a string in PyYAML


def json_with_number(document: dict, value: str) -> str:
    """``document`` (not empty) as JSON text with one more key, ``n``, whose value is the text ``value``."""
    return f'{json.dumps(document)[:-1]}, "n": {value}}}'
