# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1519: a tracked file of the repository nested past the parser's limit does not stop the scan."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.repos.l0.adapters import _cmake_facts
from dokimi.repos.l0.config import parse_config
from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree

DEEP = "[" * 200000 + "0" + "]" * 200000
USER = '{"configurePresets": [{"name": "dev"}], "buildPresets": [{"name": "b"}, 3]}'


def _presets(root: Path, files: dict[str, str]) -> set[str]:
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return _cmake_facts(Scan(WorkTree(root), frozenset({"cmake"})))["presets"]


@pytest.mark.parametrize("deep_name, sibling", [("CMakePresets.json", "CMakeUserPresets.json"),
                                                 ("CMakeUserPresets.json", "CMakePresets.json")])
def test_a_deep_preset_file_has_no_presets_and_its_sibling_is_still_read(tmp_path, deep_name, sibling):
    assert _presets(tmp_path, {deep_name: DEEP}) == set()
    other = tmp_path / "other"
    other.mkdir()
    assert _presets(other, {deep_name: DEEP, sibling: USER}) == {"dev", "b"}


def test_a_preset_file_with_a_number_over_the_digit_limit_has_no_presets_and_its_sibling_is_still_read(tmp_path):
    big = '{"x": ' + "1" * 5000 + ', "configurePresets": [{"name": "a"}]}'
    assert _presets(tmp_path, {"CMakePresets.json": big, "CMakeUserPresets.json": USER}) == {"dev", "b"}


def test_a_scan_toml_with_a_number_over_the_digit_limit_keeps_the_defaults_and_says_so():
    config = parse_config("a = " + "1" * 5000)
    assert len(config.errors) == 1
    assert config.errors[0].startswith(".dokimi/scan.toml: ")
    assert config.ignore == ()


def test_a_scan_toml_nested_too_deeply_keeps_the_defaults_and_says_so():
    config = parse_config("a = " + "[" * 100000 + "]" * 100000)
    assert config.errors == (".dokimi/scan.toml: nested too deeply to parse",)
    assert config.ignore == ()
