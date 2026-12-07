# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The premise of the tests that take ``tests.deep_yaml``: PyYAML raises ``RecursionError`` on it (#1596)."""

import pytest
import yaml

from tests import deep_yaml


@pytest.mark.parametrize("text", [deep_yaml.OPEN, deep_yaml.CLOSED], ids=["open", "closed"])
def test_the_deep_yaml_is_nested_past_what_pyyaml_composes(text):
    # Several guard tests assert only an exit code, which a plain ParserError would give too.
    with pytest.raises(RecursionError):
        yaml.safe_load("x: " + text)
