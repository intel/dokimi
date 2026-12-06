# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The one no-alias YAML load: an alias and a nesting too deep to load are one refusal, and a repo config names its file."""

from __future__ import annotations

import pytest
import yaml

from dokimi.repo_config import ConfigError, load
from dokimi.yaml_safe import YamlRefused, load_no_alias_yaml
from tests import deep_yaml


def test_plain_yaml_loads_as_safe_load_does():
    text = "a: [1, two]\nb: {c: 3.5}\n"
    assert load_no_alias_yaml(text) == yaml.safe_load(text)


@pytest.mark.parametrize("text", ["a: &x 1\nb: *x\n", "a: &m\n  self: *m\n"])
def test_an_alias_is_refused_and_is_a_yaml_error(text):
    with pytest.raises(YamlRefused) as caught:
        load_no_alias_yaml(text)
    assert isinstance(caught.value, yaml.YAMLError)
    assert caught.value.too_deep is False
    assert "anchors and aliases are not supported" in str(caught.value)


def test_nesting_too_deep_to_load_is_the_same_refusal_not_a_recursion_error():
    with pytest.raises(YamlRefused) as caught:
        load_no_alias_yaml("x: " + deep_yaml.CLOSED + "\n")
    assert caught.value.too_deep is True
    assert "nested too deeply" in str(caught.value)
    assert isinstance(caught.value.__cause__, RecursionError)


def test_a_repo_config_nested_too_deeply_is_a_config_error_naming_the_file(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("x: " + deep_yaml.CLOSED + "\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load(cfg, root=tmp_path)
    assert str(cfg) in str(caught.value)
    assert "nested too deeply" in str(caught.value)


def test_a_repo_config_with_an_alias_is_a_config_error_naming_the_file(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("x: &a 1\ny: *a\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="anchors and aliases are not supported") as caught:
        load(cfg, root=tmp_path)
    assert str(cfg) in str(caught.value)


def test_a_catalog_yaml_file_nested_too_deeply_is_reported_not_read(tmp_path):
    from dokimi.task_formats.source import FileSource

    path = tmp_path / "deep.yaml"
    path.write_text("x: " + deep_yaml.CLOSED + "\n", encoding="utf-8")
    source = FileSource(path)
    assert source.data is None
    assert source.problems == ["not valid YAML: nested too deeply to load"]
