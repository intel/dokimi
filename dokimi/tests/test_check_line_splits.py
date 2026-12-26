# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""scripts/check_line_splits.py: ``str.splitlines`` in a module that reads Markdown line numbers fails past its baseline (#2289)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_line_splits as cls  # noqa: E402 - the script is imported by path


def _tree(tmp_path: Path, rel: str, src: str) -> Path:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(src, encoding="utf-8")
    return path


USE = "n = text.splitlines()\n"


@pytest.mark.parametrize("src, expected", [
    ("import markdown_it\n" + USE, [2]),
    ("from markdown_it.token import Token\n" + USE, [2]),
    ("from dokimi import markdown_blocks\n" + USE, [2]),
    ("from dokimi.markdown_blocks import lines\n" + USE, [2]),
    ("import dokimi.markdown_blocks\n" + USE, [2]),
    ("def f():\n    from markdown_it import MarkdownIt\n    return t.splitlines(keepends=True)\n", [3]),
    ("import markdown_it\nn = str.splitlines(a) + b.splitlines()\n", [2, 2]),
    ("import markdown_it\nn = (a\n     .splitlines())\n", [3]),
    (USE, []),
    ("import markdown_itself\nfrom dokimi import markdown_cell\n" + USE, []),
    ("import markdown_it\nn = text.splitlines()  # lines-ok: counts a log\n", []),
    ("import markdown_it\nn = text.splitlines()  # lines-ok:\n", [2]),
    ("import markdown_it\nn = text.splitlines(\n    keepends=True,\n)  # lines-ok: counts a log\n", []),
    ("import markdown_it\nn = text.splitlines(  # lines-ok: counts a log\n    keepends=True,\n)\n", []),
    ("import markdown_it\nn = text.splitlines(\n    keepends=True,  # lines-ok: counts a log\n)\n", [2]),
    ("import markdown_it\nn = text.split('\\n')\nsplitlines = 1\n", []),
])
def test_splitlines_beside_markdown_line_numbers_is_flagged(tmp_path, src, expected):
    assert cls.sites(_tree(tmp_path, "m.py", src), tmp_path) == expected


@pytest.mark.parametrize("rel, imports, expected", [
    ("dokimi/m.py", "from .markdown_blocks import lines", [2]),
    ("dokimi/m.py", "from . import markdown_blocks", [2]),
    ("dokimi/__init__.py", "from . import markdown_blocks", [2]),
    ("dokimi/sub/m.py", "from ..markdown_blocks import lines", [2]),
    ("dokimi/sub/m.py", "from .. import markdown_blocks", [2]),
    ("dokimi/sub/m.py", "from .markdown_blocks import lines", []),  # dokimi.sub.markdown_blocks
    ("dokimi/m.py", "from .markdown_it import x", []),  # dokimi.markdown_it, not the library
])
def test_a_relative_import_is_resolved_from_the_package_of_the_module(tmp_path, rel, imports, expected):
    assert cls.sites(_tree(tmp_path, rel, f"{imports}\n{USE}"), tmp_path) == expected


def test_scan_reads_the_package_and_the_scripts(tmp_path):
    src = "import markdown_it\n" + USE
    _tree(tmp_path, "dokimi/sub/a.py", src)
    _tree(tmp_path, "scripts/b.py", src)
    _tree(tmp_path, "tests/c.py", src)
    assert cls.scan(tmp_path) == {"dokimi/sub/a.py": [2], "scripts/b.py": [2]}


def test_a_new_site_reaches_the_gardening_report(tmp_path, monkeypatch):
    import ratchet_report

    _tree(tmp_path, "dokimi/m.py", "import markdown_it\n" + USE + USE)
    baseline = tmp_path / "b.json"
    baseline.write_text(json.dumps({"dokimi/m.py": 1}), encoding="utf-8")
    monkeypatch.setenv("RATCHET_RESULTS", str(tmp_path / "results"))
    assert cls.main(["--root", str(tmp_path), "--baseline", str(baseline)]) == 1
    saved = json.loads((tmp_path / "results" / "line_splits.json").read_text(encoding="utf-8"))
    assert "line_splits" in ratchet_report.CHECKS and saved["check"] == "line_splits"
    assert [(n["path"].endswith("dokimi/m.py"), n["line"]) for n in saved["new"]] == [(True, 3)]
    assert "dokimi.markdown_blocks.lines" in saved["new"][0]["fix"]


def test_the_ci_step_records_its_result_before_the_report_reads_it():
    text = (SCRIPTS.parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = text.index("- name: Line splits")
    assert step < text.index("- name: Gardening checks report")
    run = text.index("run:", step)
    assert "RATCHET_RESULTS" in text[step:run]
    assert text[run:].startswith("run: python scripts/check_line_splits.py\n")


@pytest.mark.timeout(120)
def test_the_repository_baseline_passes_on_this_tree():
    done = subprocess.run([sys.executable, str(SCRIPTS / "check_line_splits.py")], cwd=SCRIPTS.parent,
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
