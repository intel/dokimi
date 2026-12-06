# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Two reported inputs in code this PR does not change: a self-linking `docs`, and the work done inside `_subcommand`."""

from __future__ import annotations

import importlib
import sys
import tempfile
from pathlib import Path

import pytest

from dokimi.repos.environment import risks as R
from dokimi.runner.spec import select_docs
from tests.growth_timing import GROWTH_LIMIT, growth


def _resolve_raises_on_loop() -> bool:
    """Whether this interpreter's `Path.resolve()` raises RuntimeError on a symlink loop.

    3.13 stopped raising, and so did later 3.11 and 3.12 patch releases, so the version alone is not the answer; the probe replaces the version check.
    """
    with tempfile.TemporaryDirectory() as tmp:
        loop = Path(tmp) / "loop"
        loop.symlink_to(loop)
        try:
            loop.resolve()
        except RuntimeError:
            return True
        return False


def _mark_xfail_where_resolve_raises(request):
    try:
        raises = _resolve_raises_on_loop()
    except OSError as exc:
        pytest.skip(f"cannot create a symlink here: {exc}")
    if raises:
        request.applymarker(
            pytest.mark.xfail(
                raises=RuntimeError,
                strict=True,
                reason="Path.resolve() raises RuntimeError on a symlink loop on some Python releases; select_docs is not changed here",
            )
        )


@pytest.fixture
def xfail_where_resolve_raises(request):
    """Probe at test setup, not at import, so a platform that cannot make a symlink skips only the symlink test."""
    _mark_xfail_where_resolve_raises(request)


class _Request:
    def __init__(self):
        self.markers = []

    def applymarker(self, marker):
        self.markers.append(marker)


def test_the_xfail_is_applied_only_where_resolve_raises(monkeypatch):
    def loop(self, *args, **kwargs):
        raise RuntimeError("Symlink loop")

    monkeypatch.setattr(Path, "resolve", loop)
    request = _Request()
    _mark_xfail_where_resolve_raises(request)
    assert [m.name for m in request.markers] == ["xfail"]
    assert request.markers[0].kwargs["strict"] is True
    monkeypatch.setattr(Path, "resolve", lambda self, *args, **kwargs: self)
    request = _Request()
    _mark_xfail_where_resolve_raises(request)
    assert request.markers == []


def test_a_platform_without_symlinks_skips_the_symlink_test(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise OSError("symlinks need a privilege here")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    with pytest.raises(pytest.skip.Exception, match="cannot create a symlink"):
        _mark_xfail_where_resolve_raises(_Request())


@pytest.mark.usefixtures("xfail_where_resolve_raises")
def test_select_docs_of_a_docs_link_to_itself_is_a_selection_error(tmp_path):
    """`docs` a symlink to itself: the min_docs refusal is a ValueError, not a RuntimeError from `resolve()`."""
    (tmp_path / "docs").symlink_to(tmp_path / "docs")
    with pytest.raises(ValueError, match="min_docs"):
        select_docs(tmp_path, {"include": ["docs/**/*.md"], "exclude": [], "min_docs": 1})


def test_importing_this_module_makes_no_symlink(monkeypatch):
    """A platform that cannot create a symlink must still collect the other tests of this module."""

    def refuse(self, *args, **kwargs):
        raise OSError("symlinks need a privilege here")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    reloaded = importlib.reload(sys.modules[__name__])
    assert reloaded.__name__ == __name__


def test_subcommand_time_of_many_options_is_linear():
    """The time of `_subcommand` itself, not the count of words it is handed, grows about 16x from n to 16n options."""
    ratio, found = growth(lambda k: (lambda words=["-npm"] * k + ["install"]: R._subcommand("npm", words)), 2_000)
    assert found == "install"
    assert ratio < GROWTH_LIMIT
