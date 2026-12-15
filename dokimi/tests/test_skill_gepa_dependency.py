# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import sys
from importlib.metadata import PackageNotFoundError
from types import ModuleType

import pytest

from dokimi.external import skill_search
from dokimi.files import InputError


def test_gepa_not_installed(monkeypatch):
    def missing_distribution(name):
        assert name == "gepa"
        raise PackageNotFoundError(name)

    monkeypatch.setattr(skill_search, "version", missing_distribution)
    with pytest.raises(InputError, match=r"requires GEPA\. .*pip install 'dokimi\[gepa\]'"):
        skill_search._gepa()


def test_gepa_unsupported_version(monkeypatch):
    monkeypatch.setattr(skill_search, "version", lambda _: "42.0.0")
    with pytest.raises(InputError, match=r"Found GEPA 42\.0\.0.*pip install 'dokimi\[gepa\]'"):
        skill_search._gepa()


def test_gepa_broken_import(monkeypatch):
    monkeypatch.setattr(skill_search, "version", lambda _: skill_search._GEPA_VERSION)
    monkeypatch.setitem(sys.modules, "gepa", ModuleType("gepa"))
    with pytest.raises(InputError, match=r"Cannot load GEPA .*optimize_anything.*pip install 'dokimi\[gepa\]'"):
        skill_search._gepa()
