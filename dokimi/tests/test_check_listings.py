# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""scripts/check_listings.py: a directory listing with no baseline row or ``onerror`` fails, with its line (#1620)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_listings.py"
_spec = importlib.util.spec_from_file_location("check_listings", _SCRIPT)
assert _spec and _spec.loader
cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cl)

FOUND = [
    "os.walk(root)",
    "os.walk(root, onerror=None)",
    "os.walk(root, True, None)",
    "os.walk(root, topdown=False)",
    "root.glob('*')",
    "Path(root).glob('*.py')",
    "root.rglob('*')",
    "glob.glob('*.py')",
    "glob.iglob('*.py')",
]
PASSING = [
    "os.walk(root, onerror=report)",
    "os.walk(root, True, report)",
    "fnmatch.glob('x')",
    "re.glob",
    "listed_entries(root)",
    "children_matching(root, '*')",
    "pack_files(root)",
    "root.iterdir()",
]


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cl, "ROOT", tmp_path.resolve())
    return tmp_path


def _source(tree: Path, text: str) -> Path:
    path = tree / "mod.py"
    path.write_text(text, encoding="utf-8", errors="replace")
    return path


def _baseline(tree: Path, *rows: str) -> Path:
    path = tree / "baseline.txt"
    path.write_text("# header\n\n" + "".join(row + "\n" for row in rows), encoding="utf-8", errors="replace")
    return path


def _run(tree: Path, source: str, *rows: str, full: bool = False) -> list[str]:
    return cl.check([_source(tree, source)], _baseline(tree, *rows), full=full)


@pytest.mark.parametrize("call", FOUND)
def test_each_listing_shape_is_a_site(call: str, tree: Path) -> None:
    """#1620: ``os.walk`` with no ``onerror`` and the glob names are found."""
    failures = _run(tree, f"def f(root):\n    return {call}\n")
    assert len(failures) == 1
    assert failures[0].startswith("mod.py:2: f: ")


@pytest.mark.parametrize("call", PASSING)
def test_a_way_out_is_not_a_site(call: str, tree: Path) -> None:
    """#1620: an ``onerror``, ``fnmatch`` and ``re`` attributes, the helpers and ``iterdir`` are not sites."""
    assert _run(tree, f"def f(root):\n    return {call}\n") == []


def test_the_key_is_the_innermost_function_or_module(tree: Path) -> None:
    """#1620: a site in a nested ``def`` is keyed by it, a module level one by ``<module>``."""
    source = "ROOT.glob('*')\n\n\ndef outer(root):\n    def inner():\n        return root.rglob('*')\n    return root.glob('*')\n"
    failures = _run(tree, source)
    assert [f.split(": ")[1] for f in failures] == ["<module>", "outer", "outer.inner"]
    rows = ("mod.py | <module> | handled: a", "mod.py | outer.inner | handled: b", "mod.py | outer | handled: c")
    assert _run(tree, source, *rows) == []


def test_a_new_site_names_file_line_function_and_the_ways_out(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """#1620: the message for a site with no row has its place and the three ways out."""
    path = _source(tree, "def f(root):\n    return root.glob('*')\n")
    assert cl.main([str(path), "--baseline", str(_baseline(tree))]) == 1
    out = capsys.readouterr().out
    assert "mod.py:2: f: root.glob('*')" in out
    assert "onerror=" in out
    assert "listed_entries, children_matching, pack_files" in out
    assert "scripts/listing_baseline.txt" in out
    assert "#1620" in out


def test_a_row_whose_site_is_gone_is_named(tree: Path) -> None:
    """#1620: the list only shrinks: a row with no site fails and names the row to delete."""
    failures = _run(tree, "def f(root):\n    return root\n", "mod.py | f | handled: lists a directory")
    assert len(failures) == 1
    assert "delete 1 row(s) `mod.py | f`" in failures[0]


def test_a_row_of_a_deleted_file_fails_on_the_whole_package(tree: Path) -> None:
    """#1620: a full scan names a row whose file is gone, a scan of one file leaves other rows alone."""
    source = _source(tree, "x = 1\n")
    baseline = _baseline(tree, "gone.py | f | handled: lists a directory")
    assert cl.check([source], baseline, full=False) == []
    assert any("`gone.py | f`" in f for f in cl.check([source], baseline, full=True))


def test_two_sites_in_one_function_need_two_rows(tree: Path) -> None:
    """#1620: the count per ``path | function`` must match: one row for two sites fails."""
    source = "def f(root):\n    a = root.glob('*')\n    b = root.rglob('*')\n    return a, b\n"
    failures = _run(tree, source, "mod.py | f | handled: first")
    assert len(failures) == 2
    assert _run(tree, source, "mod.py | f | handled: first", "mod.py | f | handled: second") == []


def test_a_scope_with_more_sites_than_rows_names_every_site(tree: Path) -> None:
    """#1785: the baseline has no lines, so a new site above a baselined one is named with the old one."""
    source = "def f(root):\n    a = root.rglob('*')\n    b = root.glob('x')\n    return a, b\n"
    failures = _run(tree, source, "mod.py | f | handled: first")
    assert [f.split(": ")[0] for f in failures] == ["mod.py:2", "mod.py:3"]
    assert all(f.endswith("(1 row(s) for 2 sites)") for f in failures)
    assert _run(tree, "def f(root):\n    return root.glob('x')\n") == ["mod.py:2: f: root.glob('x')"]


def test_a_method_is_keyed_by_its_class(tree: Path) -> None:
    """#1785: a site moved to a method of the same name in another class has no row."""
    moved = "class A:\n    def run(self, root):\n        return root\n\n\nclass B:\n    def run(self, root):\n        return root.glob('*')\n"
    failures = _run(tree, moved, "mod.py | A.run | handled: lists a directory")
    assert failures[0].startswith("mod.py:8: B.run: ")
    assert "delete 1 row(s) `mod.py | A.run`" in failures[1]
    assert len(failures) == 2
    assert _run(tree, moved, "mod.py | B.run | handled: lists a directory") == []


@pytest.mark.parametrize(
    "source",
    [
        "import os\n\n\ndef f(root):\n    return os.fwalk(root)\n",
        "from os import walk\n\n\ndef f(root):\n    return walk(root)\n",
        "from os import fwalk\n\n\ndef f(root):\n    return fwalk(root, True, None)\n",
        "from os import walk as w\n\n\ndef f(root):\n    return w(root)\n",
        "import os as o\n\n\ndef f(root):\n    return o.walk(root)\n",
    ],
)
def test_other_spellings_of_the_silent_walk_are_sites(source: str, tree: Path) -> None:
    """#1785: ``fwalk``, a ``walk`` imported from ``os`` and an aliased ``os`` are sites too."""
    failures = _run(tree, source)
    assert len(failures) == 1
    assert ": f: " in failures[0]


@pytest.mark.parametrize(
    "source",
    [
        "from os import walk\n\n\ndef f(root):\n    return walk(root, onerror=report)\n",
        "def f(root):\n    def walk(x):\n        return x\n    return walk(root)\n",
        "import ast\n\n\ndef f(tree):\n    return ast.walk(tree)\n",
    ],
)
def test_a_walk_with_an_onerror_or_not_from_os_is_not_a_site(source: str, tree: Path) -> None:
    """#1785: a reporting walk, a local ``walk`` and ``ast.walk`` are not sites."""
    assert _run(tree, source) == []


def test_an_import_binds_only_its_own_scope(tree: Path) -> None:
    """#1785: a ``walk`` imported inside one function is not the ``walk`` parameter of another."""
    source = (
        "def scan(root):\n    from os import walk\n    return walk(root)\n\n\n"
        "def f(walk, root):\n    return walk(root)\n\n\n"
        "def g(root):\n    import os as o\n    return o.walk(root)\n\n\n"
        "def h(o, root):\n    return o.walk(root)\n"
    )
    failures = _run(tree, source)
    assert [f.split(": ")[0] + ": " + f.split(": ")[1] for f in failures] == ["mod.py:12: g", "mod.py:3: scan"]


def test_a_module_import_reaches_the_functions_and_a_nested_import_its_own_function(tree: Path) -> None:
    """#1785: a module-level import binds in every function; one inside a nested function stops there."""
    source = (
        "from os import walk\n\n\ndef f(root):\n    return walk(root)\n\n\n"
        "def outer(root):\n    def inner(x):\n        from os import fwalk\n        return fwalk(x)\n    return fwalk(root)\n"
    )
    failures = _run(tree, source)
    assert [f.split(": ")[0] + ": " + f.split(": ")[1] for f in failures] == ["mod.py:5: f", "mod.py:11: outer.inner"]


@pytest.mark.parametrize(
    "row",
    [
        "mod.py | f",
        "mod.py | f |",
        "mod.py | f | lists a directory",
        "mod.py | f | benign: lists a directory",
        "mod.py | f | handled:",
        " | f | handled: lists a directory",
    ],
)
def test_a_row_with_no_reason_or_label_or_field_fails(row: str, tree: Path) -> None:
    """#1620: a row needs three fields and a reason that starts with a label and says something."""
    failures = _run(tree, "def f(root):\n    return root.glob('*')\n", row)
    assert any(f.startswith("baseline.txt:3: ") for f in failures)


@pytest.mark.parametrize("row", ["mod.py | f | lists a directory", "mod.py | f | handled:"])
def test_a_bad_reason_is_one_failure_not_two(row: str, tree: Path) -> None:
    """#1620: a row with a bad reason still stands for its site, so the mistake is reported once."""
    failures = _run(tree, "def f(root):\n    return root.glob('*')\n", row)
    assert len(failures) == 1
    assert failures[0].startswith("baseline.txt:3: ")


@pytest.mark.parametrize("label", cl.LABELS)
def test_each_label_is_accepted(label: str, tree: Path) -> None:
    """#1620: the six labels of a reason pass."""
    assert _run(tree, "def f(root):\n    return root.glob('*')\n", f"mod.py | f | {label} lists a directory") == []


def test_a_reason_may_hold_a_bar(tree: Path) -> None:
    """#1620: only the first two ``|`` split a row."""
    assert _run(tree, "def f(root):\n    return root.glob('*')\n", "mod.py | f | handled: a | b") == []


def test_the_row_count_is_pinned(tree: Path) -> None:
    """#1620: a full scan fails when the rows differ from ``BASELINE_ROWS``."""
    source = _source(tree, "def f(root):\n    return root.glob('*')\n")
    baseline = _baseline(tree, "mod.py | f | handled: lists a directory")
    failures = cl.check([source], baseline, full=True)
    assert len(failures) == 1
    assert f"BASELINE_ROWS is {cl.BASELINE_ROWS}" in failures[0]


def test_the_package_passes_with_the_committed_baseline(capsys: pytest.CaptureFixture[str]) -> None:
    """#1620: the script on the repository exits 0 and the baseline holds ``BASELINE_ROWS`` rows."""
    assert cl.main([]) == 0
    assert capsys.readouterr().out == ""
    rows, problems = cl.read_baseline(cl.BASELINE)
    assert problems == []
    assert len(rows) == cl.BASELINE_ROWS
