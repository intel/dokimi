# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2074: a file name in bold at the head of a list item (``- **build.sh** - ...``) is a path claim, as a code span is.

Contract: repo-evaluation-contract.md, section 8, "A bold name at the head of a list item".
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from dokimi.cli import build_parser
from dokimi.quote_marks import strip_quote_marks
from dokimi.repos.l0 import braces, markdown, markdown_masks, strong_names
from dokimi.repos.l0.core import ROOT_FILES
from dokimi.repos.l0.markdown import _close_items, split
from tests.growth_timing import GROWTH_LIMIT, growth

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n  instructions: all\n"
BASE = {".github/dokimi/repo.yaml": MANIFEST, "recipe/build.sh": "echo build\n", "recipe/meta.yaml": "name: toy\n"}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _rows(data: dict, file: str = "AGENTS.md") -> dict[str, tuple[str, str, int, str]]:
    """The claims of ``file`` by name: ``(kind, status, line, match)``."""
    return {c["claim"]: (c["kind"], c["status"], c["line"], c.get("match", "")) for c in data["claims"] if c["file"] == file}


def _why(data: dict, name: str, file: str = "AGENTS.md") -> str | None:
    return next((c["why"] for c in data["claims"] if c["file"] == file and c["claim"] == name), None)


def _names(text: str) -> list[str]:
    pieces = split(text, ROOT_FILES)
    return [pieces.spans[i][1] for i in sorted(pieces.strong)]


def _strong(text: str) -> list[str]:
    """The names ``split`` reads, which the item tracking gives alone too: it also decides which names are missed, so the lines where markdown-it-py starts a paragraph must not cover for it."""
    names = _names(text)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(markdown, "read", lambda source: (*markdown_masks.read(source)[:2], markdown_masks.read(source)[1], markdown_masks.read(source)[3]))
        assert _names(text) == names
    return names


@pytest.mark.parametrize("name", ["meta.yaml", "build.sh", "bld.bat", "coverity.yml", "actions/conda-python-matrix/", "test_mkl_service.py", "Node.js"])
def test_pathlike_accepts_the_names_of_a_list_of_files(name):
    assert braces.pathlike(name)


@pytest.mark.parametrize("label", ["Linux:", "Windows:", "Thread safety:", "Python 3.14 ABI selection:", "README", "e.g.", "v1.2", "ASP.NET"])
def test_pathlike_refuses_a_bold_label(label):
    assert not braces.pathlike(label)


@pytest.mark.parametrize("text, names", [
    ("- **build.sh** - the build\n", ["build.sh"]),
    ("* **build.sh** - the build\n", ["build.sh"]),
    ("+ **build.sh** - the build\n", ["build.sh"]),
    ("1. **build.sh** - the build\n", ["build.sh"]),
    ("2) **build.sh** - the build\n", ["build.sh"]),
    ("- `recipe/`\n  - **build.sh** - the build\n", ["build.sh"]),
    ("- **actions/conda-python-matrix/** - the matrix\n", ["actions/conda-python-matrix/"]),
    ("- **Makefile** - the targets\n", ["Makefile"]),
    ("- **a.py** and **b.py**\n", ["a.py"]),
    ("- `recipe/`\n\t- **build.sh** - the build\n", ["build.sh"]),
])
def test_a_bold_name_at_the_head_of_a_list_item_is_collected(text, names):
    assert _strong(text) == names


@pytest.mark.parametrize("text", [
    "- **Linux:** the build.sh script\n",
    "- **Python 3.14 ABI selection:** `x.py`\n",
    "- **README** - the readme\n",
    "- **e.g.** a name\n",
    "- **v1.2** - a release\n",
    "- **ASP.NET** - a framework\n",
    "- **my build.sh** - a name with a space\n",
    "- The **build.sh** script builds it\n",
    "- Run `make`, then **build.sh**\n",
    "- *build.sh* - emphasis\n",
    "- __build.sh__ - strong by underscores\n",
    "**build.sh** - a paragraph, no item\n",
    "Text with **build.sh** in a sentence.\n",
    "-**build.sh** - no space after the marker\n",
    "```\n- **build.sh** - in a fence\n```\n",
    "- `a **build.sh** b`\n",
    "- **a*b.sh**\n",
])
def test_a_bold_span_that_is_no_name_at_the_head_of_an_item_is_not_collected(text):
    assert _strong(text) == []


@pytest.mark.parametrize("text", [
    "Example: `literal\n2. **recipe/missing.sh**\nend`\n",
    "Example: `literal\n  2. **recipe/missing.sh**\nend`\n",
    "- Example: `literal\n2) **recipe/missing.sh**\nend`\n",
    "Example: ``a ` b\n2. **recipe/missing.sh**\nend``\n",
    "Example: `a\nb\n3. **recipe/missing.sh**\nend`\n",
    "1. Example: `literal\n   2. **recipe/missing.sh**\n   end`\n",
    "1. a\n\n# H\n\nExample: `literal\n2. **recipe/missing.sh**\nend`\n",
    "Example: `literal\n    - **recipe/missing.sh**\nend`\n",
    "Example: `literal\n\t- **recipe/missing.sh**\nend`\n",
    "- a `literal\n      - **recipe/missing.sh**\n  end`\n",
    "Example: `unmatched ``literal\n2. **recipe/missing.sh**\nend``\n",
    "Example: ```a `` b\n2. **recipe/missing.sh**\nend```\n",
    "Example: \\``literal\n2. **recipe/missing.sh**\nend`\n",
    "- a `literal\n--\n3. **recipe/missing.sh**\nend`\n",
    "- a `literal\n===\n3. **recipe/missing.sh**\nend`\n",
    "Title `literal\n    ---\n2. **recipe/missing.sh**\nend`\n",
    "Title `literal\n*-*\n2. **recipe/missing.sh**\nend`\n",
    "Example: `literal\n2. **recipe/missing.sh** end`\n",
    "Example: `literal\n2. **recipe/missing.sh**\nend`\n```\ncode\n```\n",
])
def test_a_bold_name_inside_a_code_span_of_an_earlier_line_is_not_collected(text):
    assert _strong(text) == []


@pytest.mark.parametrize("text", [
    "Example:\n\n    - **recipe/missing.sh**\n",
    "Example:\n    - **recipe/missing.sh**\n",
    "Example:\n\n\t- **recipe/missing.sh**\n",
    "- a\n\n      - **recipe/missing.sh**\n",
    "1. a\n\n       1. **recipe/missing.sh**\n",
    "Example:\n2. **recipe/missing.sh**\n",
])
def test_a_bold_name_on_a_line_that_opens_no_item_is_not_collected(text):
    assert _strong(text) == []


@pytest.mark.parametrize("text, names", [
    ("Example: `literal`\n1. **recipe/build.sh**\n", ["recipe/build.sh"]),
    ("Example: `literal\n\n2. **recipe/build.sh**\n", ["recipe/build.sh"]),
    ("Example: `literal\n1. **recipe/build.sh** end`\n", ["recipe/build.sh"]),
    ("Example: `literal\n- **recipe/build.sh** end`\n", ["recipe/build.sh"]),
    ("Example: `literal\n# Heading\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Example: `literal\n1. **recipe/missing.sh**\nend``\n", ["recipe/missing.sh"]),
    ("Use a ` here\n1. **recipe/build.sh**\n\nExample: `lit\n2. **recipe/missing.sh**\nend`\n", ["recipe/build.sh"]),
    ("Example: `a\n1. **recipe/build.sh**\n```\ncode\n```\nb `c\nd`\n", ["recipe/build.sh"]),
    ("Example: `literal\n```\ncode\n```\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("intro\n\n2. **recipe/build.sh** `y\n3. **recipe/meta.yaml**\nend`\n", ["recipe/build.sh", "recipe/meta.yaml"]),
    ("- **recipe/build.sh** - runs `a\nb` more\n", ["recipe/build.sh"]),
    ("1. a\n# H\nExample: `literal\n2. **recipe/build.sh**\nend`\n", []),
    ("1. a\n\nText\n\nExample: `literal\n2. **recipe/build.sh**\nend`\n", []),
    ("Example: ``literal`\n1. **recipe/build.sh**\n", ["recipe/build.sh"]),
    ("Example: \\`literal\n1. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Example: `a \\` b\n1. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Use a ` here\n1. **recipe/build.sh**\n", ["recipe/build.sh"]),
    ("Use a ` here\n1. **recipe/build.sh**\n2. **recipe/meta.yaml**\n```\n`\n```\n", ["recipe/build.sh", "recipe/meta.yaml"]),
    ("Example: `literal\n2. **recipe/missing.sh**\nend`\n\n- **recipe/build.sh**\n", ["recipe/build.sh"]),
    ("Example: `literal\n```\ncode\n```\n2. **recipe/build.sh**\n", ["recipe/build.sh"]),
    ("1. a `literal\n2. **recipe/build.sh** end`\n", ["recipe/build.sh"]),
    ("1. a\n   1. b `literal\n   2. **recipe/build.sh** end`\n", ["recipe/build.sh"]),
    ("1. a\n2. b\n\nText\n\n# H\n\n1. c `literal\n2. **recipe/build.sh** end`\n", ["recipe/build.sh"]),
    ("1. a `x\n\n# H\n\nExample: `literal\n2. **recipe/build.sh**\nend`\n", []),
    ("1. a\n   1. b\n2. c\n   2. d `literal\n   3. **recipe/build.sh**\n   end`\n", []),
    ("Title `literal\n---\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Title `literal\n===\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Title `literal\n  --\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Title `literal\n***\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Title `literal\n_ _ _\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("- a `literal\n---\n3. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("- a `literal\n   ===\n3. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("- a `literal\n  - **recipe/build.sh**\n  end`\n", ["recipe/build.sh"]),
    ("- a `literal\n     - **recipe/build.sh**\n  end`\n", ["recipe/build.sh"]),
    ("- a `literal\n\t- **recipe/build.sh**\n  end`\n", ["recipe/build.sh"]),
    ("1. a `literal\n      - **recipe/build.sh**\n   end`\n", ["recipe/build.sh"]),
    ("-   a `literal\n    - **recipe/build.sh**\n  end`\n", ["recipe/build.sh"]),
    ("-    a `literal\n      - **recipe/build.sh**\n  end`\n", ["recipe/build.sh"]),
    ("-      a `literal\n    - **recipe/build.sh**\n  end`\n", ["recipe/build.sh"]),
    ("Example: `a ``b` c\n1. **recipe/build.sh**\nend `\n", ["recipe/build.sh"]),
    ("Example: ``a ` b ``\n1. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("Example: `a`` b\n- **recipe/build.sh**\n- **recipe/meta.yaml**\nc``\n", ["recipe/build.sh", "recipe/meta.yaml"]),
    ("Example: `a ``b` c\n1. **recipe/build.sh**\n`d` e``\n", ["recipe/build.sh"]),
    ("Example: ``a ` b ``\n1. **recipe/build.sh**\nend`\n\n- **recipe/meta.yaml**\n", ["recipe/build.sh", "recipe/meta.yaml"]),
    ("# Head `literal\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("2. **recipe/build.sh** `x\n3. **recipe/meta.yaml** y`\n", ["recipe/build.sh", "recipe/meta.yaml"]),
    ("1. a `x\n\n   para `lit\n2. **recipe/build.sh**\n   end`\n", ["recipe/build.sh"]),
    ("1. a\nlazy `x\n2. **recipe/build.sh**\nend`\n", ["recipe/build.sh"]),
    ("- a\n\t1. b `literal\n    2. **recipe/build.sh**\n    end`\n", ["recipe/build.sh"]),
    ("- outer\n  - Example: `literal\n    # Files\n    2. **recipe/missing.sh**\n    end`\n", ["recipe/missing.sh"]),
    ("- outer\n  - Example: `literal\n    ---\n    2. **recipe/missing.sh**\n    end`\n", ["recipe/missing.sh"]),
    ("- outer\n  - Example: `literal\n    ***\n    2. **recipe/missing.sh**\n    end`\n", ["recipe/missing.sh"]),
    ("- outer\n  - Example: `literal\n    ===\n    2. **recipe/missing.sh**\n    end`\n", ["recipe/missing.sh"]),
    ("- outer\n  - Example: `literal\n    # Files\n    - **recipe/a.sh** `x\n    - **recipe/b.sh**\n    end`\n", ["recipe/a.sh", "recipe/b.sh"]),
    ("# Files\n2. **recipe/build.sh** - `literal\n3. **recipe/missing.sh**\nend`\n", ["recipe/build.sh", "recipe/missing.sh"]),
    ("Example: `literal\n***\n2. **recipe/build.sh** `x\n3. **recipe/missing.sh**\nend`\n", ["recipe/build.sh", "recipe/missing.sh"]),
    ("- a\n\n  - **recipe/build.sh**\n", ["recipe/build.sh"]),
])
def test_a_bold_name_is_collected_where_no_code_span_is_open_across_the_lines(text, names):
    assert _strong(text) == names


def test_a_bold_name_in_a_multiline_code_span_gives_no_claim_where_one_after_it_does(tmp_path, capsys):
    agents = "Example: `literal\n2. **recipe/missing.sh**\nend`\n\n2. **recipe/gone.sh**\n"
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)) == (1, {"recipe/gone.sh": ("path", "fail", 5, "")})
    code, data = _scan(capsys, _write(tmp_path / "s", {**BASE, "AGENTS.md": agents.replace("\n\n2. **recipe/gone.sh**", "")}), "--fail-on", "fail")
    assert (code, _rows(data)) == (0, {})


@pytest.mark.parametrize("agents, failing", [
    ("Title `literal\n---\n2. **recipe/missing.sh**\nend`\n", True),
    ("Example: `literal\n    - **recipe/missing.sh**\nend`\n", False),
    ("Example: `unmatched ``literal\n2. **recipe/missing.sh**\nend``\n", False),
])
def test_a_bold_name_fails_the_scan_where_a_block_boundary_or_unpaired_backticks_leave_it_outside_a_code_span(tmp_path, capsys, agents, failing):
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)) == ((1, {"recipe/missing.sh": ("path", "fail", 3, "")}) if failing else (0, {}))


@pytest.mark.parametrize("agents, line", [
    ("- outer\n  - Example: `literal\n    # Files\n    2. **recipe/missing.sh**\n    end`\n", 4),
    ("# Files\n2. **recipe/build.sh** - `literal\n3. **recipe/missing.sh**\nend`\n", 3),
])
def test_a_missing_bold_name_after_a_nested_or_a_leading_heading_fails_the_scan(tmp_path, capsys, agents, line):
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)["recipe/missing.sh"]) == (1, ("path", "fail", line, ""))


def test_an_ordered_line_that_continues_a_paragraph_gives_no_claim_on_the_scan(tmp_path, capsys):
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": "Example:\n2. **recipe/missing.sh**\n"}), "--fail-on", "fail")
    assert (code, _rows(data)) == (0, {})
    code, data = _scan(capsys, _write(tmp_path / "s", {**BASE, "AGENTS.md": "Example:\n1. **recipe/missing.sh**\n"}), "--fail-on", "fail")
    assert (code, _rows(data)["recipe/missing.sh"][:3]) == (1, ("path", "fail", 2))


@pytest.mark.parametrize("agents, line", [
    ("> # Note `\n2. **recipe/missing.sh**\nend`\n", 2),
    (">> # Note `\n2. **recipe/missing.sh**\nend`\n", 2),
    ("> # Note `\n\n- **recipe/missing.sh**\nend`\n", 3),
])
def test_a_backtick_in_a_quoted_heading_opens_no_code_span_over_a_later_bold_name(tmp_path, capsys, agents, line):
    assert _strong(agents) == ["recipe/missing.sh"]
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)["recipe/missing.sh"][:3]) == (1, ("path", "fail", line))


def test_a_quoted_paragraph_and_its_lazy_continuation_still_pair_their_backticks():
    assert _strong("> Example: `literal\n- **recipe/build.sh** end`\n") == ["recipe/build.sh"]
    assert _strong("> Example: `literal\nlazy `\n- **recipe/build.sh**\n") == ["recipe/build.sh"]
    assert _strong("> Example: `literal\n> more\nlazy `\n\n- **recipe/build.sh**\n") == ["recipe/build.sh"]


def test_a_bold_name_in_indented_code_after_a_blank_line_gives_no_claim(tmp_path, capsys):
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": "Example:\n\n    - **recipe/missing.sh**\n"}), "--fail-on", "fail")
    assert (code, _rows(data)) == (0, {})


def test_a_collected_name_comes_before_the_code_spans_of_its_line_and_takes_the_line_text():
    pieces = split("- **build.sh** - runs `make`\n", ROOT_FILES)
    assert pieces.spans == [(1, "build.sh", "- **build.sh** - runs `make`"), (1, "make", "- **build.sh** - runs `make`")]
    assert pieces.strong == {0}


def test_a_dropped_repeat_renumbers_the_bold_names_after_it():
    pieces = split("- **a/b.sh** `a/b.sh`\n- **c/d.sh**\n", ROOT_FILES)
    assert [pieces.spans[i][1] for i in sorted(pieces.strong)] == ["a/b.sh", "c/d.sh"]


def test_the_issue_repro_deleting_the_bold_name_fails_the_scan(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- **recipe/build.sh** - the Linux build script\n- `recipe/meta.yaml` - the package metadata\n"
    root = _write(tmp_path / "r", {**BASE, "AGENTS.md": agents})
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0
    assert _rows(data) == {"recipe/build.sh": ("path", "ok", 3, "recipe/build.sh"), "recipe/meta.yaml": ("path", "ok", 4, "recipe/meta.yaml")}
    (root / "recipe/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1
    assert _rows(data)["recipe/build.sh"] == ("path", "fail", 3, "")
    assert _why(data, "recipe/build.sh") == "recipe/ exists but recipe/build.sh does not"


def test_a_baseline_fails_the_deletion_of_a_bold_name(tmp_path, capsys):
    root = _write(tmp_path / "r", {**BASE, "AGENTS.md": "- **recipe/build.sh** - the build\n"})
    base = tmp_path / "base.json"
    _scan(capsys, root, "--out", str(base))
    assert _rows(json.loads(base.read_text(encoding="utf-8"))) == {"recipe/build.sh": ("path", "ok", 1, "recipe/build.sh")}
    (root / "recipe/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 1 and data["baseline"]["new"] == 1
    assert [c["baselined"] for c in data["claims"] if c["claim"] == "recipe/build.sh"] == [False]


def test_a_bare_bold_name_is_read_in_the_directory_a_parent_item_names(tmp_path, capsys):
    files = {**BASE, "AGENTS.md": "- `recipe/`\n  - **build.sh** - the build\n  - **meta.yaml** - the metadata\n", "other/build.sh": ""}
    root = _write(tmp_path / "r", files)
    rows = _rows(_scan(capsys, root)[1])
    assert (rows["build.sh"], rows["meta.yaml"]) == (("path", "ok", 2, "recipe/build.sh"), ("path", "ok", 3, "recipe/meta.yaml"))
    (root / "recipe/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _rows(data)["build.sh"][1] == "fail"
    assert _why(data, "build.sh").startswith("recipe/ exists but recipe/build.sh does not")


def test_a_bare_bold_name_is_read_at_the_guidance_files_own_directory_first(tmp_path, capsys):
    files = {**BASE, "recipe/AGENTS.md": "- **build.sh** - the build\n", "aaa/build.sh": ""}
    rows = _rows(_scan(capsys, _write(tmp_path / "r", files))[1], "recipe/AGENTS.md")
    assert rows == {"build.sh": ("path", "ok", 1, "recipe/build.sh")}


def test_a_bold_name_next_to_a_code_span_of_a_directory_is_read_there(tmp_path, capsys):
    files = {**BASE, "AGENTS.md": "- **meta.yaml** in `recipe/`\n", "aaa/meta.yaml": ""}
    rows = _rows(_scan(capsys, _write(tmp_path / "r", files))[1])
    assert rows["meta.yaml"] == ("path", "ok_basename", 1, "recipe/meta.yaml")


def test_a_bold_name_the_tree_lacks_as_a_bare_name_is_unresolved_not_fail(tmp_path, capsys):
    files = {**BASE, "AGENTS.md": "- **Node.js** - the runtime\n- **gone.sh** - a script\n"}
    code, data = _scan(capsys, _write(tmp_path / "r", files), "--fail-on", "fail")
    assert code == 0
    assert _rows(data) == {"Node.js": ("path", "unresolved", 1, ""), "gone.sh": ("path", "unresolved", 2, "")}


def test_bold_labels_and_bold_spans_elsewhere_give_no_claim(tmp_path, capsys):
    agents = ("- **Linux:** build with it\n- **Windows:** the same\n- **Thread safety:** none\n- **Python 3.14 ABI selection:** see below\n"
              "- **README** - the readme\n- **e.g.** a name\n- **v1.2** - a release\n- **ASP.NET** - a framework\n"
              "Run **build.sh** in a paragraph, or - **meta.yaml** in a sentence.\n- Run **build.sh** first\n"
              "```\n- **build.sh** - in a fence\n```\n- `x **build.sh** y`\n")
    data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}))[1]
    assert _rows(data) == {}


def test_a_match_is_kept_only_for_a_resolved_name_without_braces(tmp_path, capsys):
    agents = ("- **recipe/build.sh** - resolved\n- **recipe/gone.sh** - missing, after a resolved name\n- **recipe/build.{sh,bat}** - braces\n"
              "- **recipe/meta.yaml/** - a file the text calls a directory\n")
    rows = _rows(_scan(capsys, _write(tmp_path / "r", {**BASE, "recipe/build.bat": "", "AGENTS.md": agents}))[1])
    assert rows["recipe/build.sh"] == ("path", "ok", 1, "recipe/build.sh")
    assert rows["recipe/gone.sh"][1:] == ("fail", 2, "")
    assert rows["recipe/build.{sh,bat}"][1:] == ("ok", 3, "")
    assert rows["recipe/meta.yaml/"][1:] == ("fail", 4, "")


def test_a_bold_name_is_a_path_never_an_identifier_or_a_command(tmp_path, capsys):
    agents = "- **make.sh** - a script\n- **MKL_THREADS** - a variable\n- **pytest** - a runner\n- **NPY_INT32/64** - the integers\n"
    rows = _rows(_scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}))[1])
    assert sorted(rows) == ["make.sh"]
    assert {kind for kind, *_ in rows.values()} == {"path"}


@pytest.mark.parametrize("name", ["CI/CD", "I/O", "TCP/IP", "3.11/3.12", "NPY_INT32/64"])
def test_a_bold_slash_pair_without_a_file_suffix_at_the_head_of_an_item_is_not_collected(name):
    assert _strong(f"- **{name}** - how we release\n") == []


def test_a_bold_slash_pair_gives_no_claim_where_a_directory_of_its_first_part_exists(tmp_path, capsys):
    files = {**BASE, "CI/run.sh": "", "AGENTS.md": "- **CI/CD** - how we release\n- **I/O** - streams\n- **3.11/3.12** - versions\n- **CI/** - the directory\n"}
    code, data = _scan(capsys, _write(tmp_path / "r", files), "--fail-on", "fail")
    assert (code, _rows(data)) == (0, {"CI/": ("path", "ok", 4, "CI")})


def test_a_bold_name_and_a_code_span_of_the_same_text_on_one_line_give_one_claim(tmp_path, capsys):
    root = _write(tmp_path / "r", {**BASE, "AGENTS.md": "- **recipe/build.sh** - also `recipe/build.sh`\n- **recipe/meta.yaml** - also `recipe/build.sh`\n"})
    data = _scan(capsys, root)[1]
    assert [(c["claim"], c["line"]) for c in data["claims"]] == [("recipe/build.sh", 1), ("recipe/meta.yaml", 2), ("recipe/build.sh", 2)]
    (root / "recipe/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and [c["status"] for c in data["claims"] if c["line"] == 1] == ["fail"]


def test_a_bold_name_repeated_by_a_later_code_span_keeps_the_directory_of_its_parent_item(tmp_path, capsys):
    files = {**BASE, "other/build.sh": "", "AGENTS.md": "- `recipe/`\n  - **build.sh** reads `gone.yaml`; see `build.sh`\n"}
    root = _write(tmp_path / "r", files)
    rows = _rows(_scan(capsys, root)[1])
    assert rows["build.sh"] == ("path", "ok", 2, "recipe/build.sh")
    (root / "recipe/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _rows(data)["build.sh"][1] == "fail" and _why(data, "build.sh").startswith("recipe/ exists but recipe/build.sh does not")
    assert [c["claim"] for c in data["claims"] if c["line"] == 2] == ["build.sh", "gone.yaml"]


def test_a_code_span_after_a_bold_name_in_a_nested_item_is_read_in_the_parent_directory(tmp_path, capsys):
    root = _write(tmp_path / "r", {**BASE, "AGENTS.md": "- `recipe/`\n  - **build.sh** reads `gone.yaml` and `meta.yaml`\n"})
    code, data = _scan(capsys, root, "--fail-on", "fail")
    rows = _rows(data)
    assert code == 1
    assert rows["build.sh"] == ("path", "ok", 2, "recipe/build.sh")
    assert rows["gone.yaml"][1] == "fail" and _why(data, "gone.yaml").startswith("recipe/ exists but recipe/gone.yaml does not")
    assert rows["meta.yaml"] == ("path", "ok_basename", 2, "recipe/meta.yaml")  # a later code span is read outside the list


def test_a_bold_workflow_name_gives_no_python_version_claim(tmp_path, capsys):
    flow = "on: push\njobs:\n  t:\n    strategy: {matrix: {python: ['3.11', '3.12']}}\n    runs-on: ubuntu-latest\n    steps: []\n"
    files = {**BASE, ".github/workflows/ci.yml": flow, ".github/AGENTS.md": "- **ci.yml** - runs py3.9-3.10\n- `ci.yml` - runs py3.9-3.10\n"}
    rows = [(c["kind"], c["claim"], c["status"], c["line"]) for c in _scan(capsys, _write(tmp_path / "r", files))[1]["claims"] if c["file"] == ".github/AGENTS.md"]
    assert sorted(rows) == [("path", "ci.yml", "ok", 1), ("path", "ci.yml", "ok", 2), ("python_versions", "py3.9-3.10", "fail", 2)]


def test_a_code_span_that_a_bold_name_replaces_still_anchors_the_workflow_of_a_version_claim(tmp_path, capsys):
    flow = "on: push\njobs:\n  t:\n    strategy: {matrix: {python: ['3.11', '3.12']}}\n    runs-on: ubuntu-latest\n    steps: []\n"
    files = {**BASE, ".github/workflows/ci.yml": flow, ".github/AGENTS.md": "- **ci.yml** - also `ci.yml`, runs py3.9-3.10\n"}
    code, data = _scan(capsys, _write(tmp_path / "r", files), "--fail-on", "fail")
    rows = [(c["kind"], c["claim"], c["status"]) for c in data["claims"] if c["file"] == ".github/AGENTS.md"]
    assert (code, sorted(rows)) == (1, [("path", "ci.yml", "ok"), ("python_versions", "py3.9-3.10", "fail")])


def test_a_code_span_that_repeats_a_dropped_bold_name_is_kept_as_a_claim(tmp_path, capsys):
    agents = "Example: ``literal\n2. **recipe/missing.sh** end``; see `recipe/missing.sh`\n"
    assert split(agents, ROOT_FILES).spans == [(2, "recipe/missing.sh", agents.splitlines()[1])]
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)) == (1, {"recipe/missing.sh": ("path", "fail", 2, "")})


def test_a_repeat_of_a_bold_name_is_the_first_code_span_of_its_item_and_a_later_span_is_read_outside_the_list(tmp_path, capsys):
    files = {**BASE, "other/gone.yaml": "", "AGENTS.md": "- `recipe/`\n  - **build.sh** - also `build.sh`; see `gone.yaml`\n"}
    code, data = _scan(capsys, _write(tmp_path / "r", files), "--fail-on", "fail")
    rows = _rows(data)
    assert (code, rows["build.sh"], rows["gone.yaml"]) == (0, ("path", "ok", 2, "recipe/build.sh"), ("path", "ok_basename", 2, "other/gone.yaml"))
    files["AGENTS.md"] = "- `recipe/`\n  - **build.sh** - also `meta.yaml`, `build.sh`; see `gone.yaml`\n  - `gone.yaml`\n"
    code, data = _scan(capsys, _write(tmp_path / "s", files), "--fail-on", "fail")
    assert _rows(data)["meta.yaml"] == ("path", "ok", 2, "recipe/meta.yaml")  # a span before the repeat is the first one
    assert [(c["claim"], c["line"], c["status"]) for c in data["claims"] if c["claim"] == "gone.yaml"] == [("gone.yaml", 2, "ok_basename"), ("gone.yaml", 3, "fail")]


def test_a_closed_nested_item_does_not_make_an_over_indented_bold_name_a_claim(tmp_path, capsys):
    agents = "- outer\n  - inner\n\n  paragraph\n\n      - **recipe/missing.sh**\n"
    assert _strong(agents) == []
    assert _strong("- outer\n  - inner\n\n    paragraph\n\n        - **recipe/missing.sh**\n") == []
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)) == (0, {})
    assert _strong("- outer\n  - inner\n\n    paragraph\n\n      - **recipe/missing.sh**\n") == ["recipe/missing.sh"]


def test_a_backtick_in_indented_code_opens_no_code_span_over_a_later_bold_name(tmp_path, capsys):
    agents = "    literal `\n2. **recipe/missing.sh**\nend`\n"
    assert _strong(agents) == ["recipe/missing.sh"]
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)["recipe/missing.sh"][:3]) == (1, ("path", "fail", 2))
    assert _strong("- item\n\n      literal `\n  2. **recipe/missing.sh**\n  end`\n") == ["recipe/missing.sh"]
    assert _strong("text\n    literal `\n2. **recipe/missing.sh**\nend`\n") == []
    assert _strong("    literal `\nplain\n1. **recipe/missing.sh**\nend`\n") == ["recipe/missing.sh"]
    assert _strong("- outer\n     - deep\n\n      literal `\n2. **recipe/missing.sh**\nend`\n") == ["recipe/missing.sh"]


def test_a_fence_in_a_nested_item_leaves_the_enclosing_items_open_for_a_later_bold_name(tmp_path, capsys):
    agents = "- outer\n  - `recipe/`\n\n    ```text\n    example\n    ```\n\n    - **missing.sh**\n"
    assert _strong(agents) == ["missing.sh"]
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)["missing.sh"][:3]) == (1, ("path", "fail", 8))
    assert _strong("- outer\n  - `recipe/`\n\n    ```text\n    example\n    ```\n\n- **missing.sh**\n") == ["missing.sh"]
    assert _strong("- outer\n  - x\n```text\nexample\n```\n\n    - **missing.sh**\n") == []


@pytest.mark.parametrize("text", [
    "1. Files\n 2. **recipe/missing.sh**\n",
    "1. Files\n  2. **recipe/missing.sh**\n",
    "- outer\n  1. Files\n   2. **recipe/missing.sh**\n",
    "1. Files\n 2. x\n2. **recipe/missing.sh**\n",
    "1. Files\n 1) x\n  2) **recipe/missing.sh**\n",
])
def test_an_ordered_sibling_indented_less_than_the_content_of_its_item_opens_an_item(text):
    assert _strong(text) == ["recipe/missing.sh"]


@pytest.mark.parametrize("text", [
    "1. Files\n 2) **recipe/missing.sh**\n",
    "Files\n 2. **recipe/missing.sh**\n",
    "1. Files\n    2. **recipe/missing.sh**\n",
])
def test_an_ordered_line_that_is_no_sibling_of_an_open_item_continues_its_paragraph(text):
    assert _strong(text) == []


@pytest.mark.parametrize("text, names", [
    ("- # Files\n  2. **recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("1. ## Files\n   2. **recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("- #\n  2. **recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("- #Files\n  2. **recipe/missing.sh**\n", []),
    ("- Files\n  2. **recipe/missing.sh**\n", []),
])
def test_a_heading_that_opens_a_list_item_leaves_no_paragraph_open_for_an_ordered_name(text, names):
    assert _strong(text) == names


def test_a_missing_bold_name_after_a_heading_that_opens_an_item_fails_the_scan(tmp_path, capsys):
    agents = "- # Files\n  2. **recipe/missing.sh**\n"
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)["recipe/missing.sh"][:3]) == (1, ("path", "fail", 2))


def test_a_missing_bold_name_in_an_ordered_sibling_indented_differently_fails_the_scan(tmp_path, capsys):
    agents = "1. Files\n 2. **recipe/missing.sh**\n"
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)["recipe/missing.sh"][:3]) == (1, ("path", "fail", 2))


@pytest.mark.parametrize("text, names", [
    ("-     **recipe/missing.sh**\n", []),
    ("1.     **recipe/missing.sh**\n", []),
    ("-\t\t**recipe/missing.sh**\n", []),
    ("-    **recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("-\t**recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("- a\n  -     **recipe/missing.sh**\n", []),
    ("-\ta\n    - **recipe/missing.sh**\n", ["recipe/missing.sh"]),
])
def test_a_bold_name_after_five_columns_of_padding_is_indented_code_and_no_name(text, names):
    assert _strong(text) == names


def test_a_bold_name_in_indented_code_after_a_marker_gives_no_claim_on_the_scan(tmp_path, capsys):
    agents = "-     **recipe/missing.sh**\n"
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)) == (0, {})
    code, data = _scan(capsys, _write(tmp_path / "t", {**BASE, "AGENTS.md": "-\t\t**recipe/missing.sh**\n"}), "--fail-on", "fail")
    assert (code, _rows(data)) == (0, {})


NAME = "**recipe/missing.sh**"
NO_PARAGRAPH = ["{m}", "{m} ***", "{m} - - -", "{m}     example", "{m} # H", "{m} >", "{m} >***", "{m} > # H", "{m} >     code", "{m} - ", "{m} - ***", "{m} > > "]
PARAGRAPH = ["{m} x", "{m} - x", "{m} ``` x ```"]  # the last is inline code; a fence opener holds the next line or ends with its item (OPENS, NO_ITEM)
QUOTED = ["{m} > x", "{m} - > x"]  # the quote on the opening line ends at the item, as markdown-it reads it, and no paragraph is open outside it


def _after(head: str, first: str, nxt: str, nested: bool) -> str:
    return head.format(m=first) + "\n" + (" " * (len(first) + 1) if nested else "") + f"{nxt} {NAME}\n"


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("nxt", ["2.", "3)"])
@pytest.mark.parametrize("first", ["-", "2.", "2)"])
@pytest.mark.parametrize("head", NO_PARAGRAPH + QUOTED)
def test_an_item_line_with_no_paragraph_leaves_an_ordered_name_after_it_a_name(head, first, nxt, nested):
    assert _strong(_after(head, first, nxt, nested)) == ["recipe/missing.sh"]


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("nxt", ["2.", "3)"])
@pytest.mark.parametrize("head", PARAGRAPH)
def test_an_item_line_that_opens_a_paragraph_makes_an_ordered_name_after_it_text(head, nxt, nested):
    assert _strong(_after(head, "-", nxt, nested)) == []


@pytest.mark.parametrize("text, names", [
    ("Files\n1.\n2. **recipe/missing.sh**\n", []),
    ("Files\n-\n- **recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("1. Files\n2.\n3. **recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("1. Files\n2.\n   3. **recipe/missing.sh**\n", ["recipe/missing.sh"]),
    ("-\n  -\n  2. **recipe/missing.sh**\n", ["recipe/missing.sh"]),
])
def test_an_empty_item_opens_no_paragraph_and_interrupts_one_only_as_a_sibling(text, names):
    assert _strong(text) == names


@pytest.mark.parametrize("text, parents", [
    ("-\n - x\n", {}),
    ("-\n  - x\n", {2: [1]}),
    ("2.\n  3. x\n", {}),
    ("2.\n   3. x\n", {2: [1]}),
])
def test_an_item_with_an_empty_opening_line_holds_the_items_at_its_content_column(text, parents):
    assert split(text).parents == parents


@pytest.mark.parametrize("agents, line", [
    ("2.\n3. **recipe/missing.sh**\n", 2),
    ("2)\n3) **recipe/missing.sh**\n", 2),
    ("- ***\n  2. **recipe/missing.sh**\n", 2),
    ("- ***\n  2) **recipe/missing.sh**\n", 2),
    ("-     example\n2. **recipe/missing.sh**\n", 2),
    ("-     example\n2) **recipe/missing.sh**\n", 2),
    ("- - -\n  2. **recipe/missing.sh**\n", 2),
    ("- >\n  2. **recipe/missing.sh**\n", 2),
])
def test_a_missing_bold_name_after_an_item_line_with_no_paragraph_fails_the_scan(tmp_path, capsys, agents, line):
    code, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (code, _rows(data)["recipe/missing.sh"][:3]) == (1, ("path", "fail", line))


# Each agrees with markdown-it-py: a name is read where the item is a list item there, none where the line is text or indented code.
OPENS = [
    "-\n    - **recipe/missing.sh**\n",  # an empty item holds a nested item at its content column
    "===\n- **recipe/missing.sh**\n",
    "- 1. Files\n  2. **recipe/missing.sh**\n",  # the ordered item opened on the line of its bullet has a sibling
    "- 2) Files\n  3) **recipe/missing.sh**\n",
    "- - 1. Files\n    2. **recipe/missing.sh**\n",
    "> 1. quoted\n2. **recipe/missing.sh**\n",  # an item ends the quote, as markdown-it reads it, and 2. starts a list outside it
    "> a\n2. **recipe/missing.sh**\n",
    "> 1. quoted\ncontinued\n3. **recipe/missing.sh**\n",  # the lazy line stays in the quote, and the item ends it
    "> - quoted\n- **recipe/missing.sh**\n",
    "> -\n    foo\n2. **recipe/missing.sh**\n",  # an empty item holds no paragraph for the next line to continue: the quote ends, and foo is indented code
    "para\n> quote\n2. **recipe/missing.sh**\n",  # a quote after text: the next line leaves it, with no paragraph of the text open
    "- a\n  > b\n\n    - **recipe/missing.sh**\n",  # a quote inside an item leaves the item open
    "- > 1. a\n  2. **recipe/missing.sh**\n",  # the quote on the item's opening line ends at the next line, which is no paragraph text
    "- > - a\n  > b\n\n    - **recipe/missing.sh**\n",
    "Title\n--\n2. **recipe/missing.sh**\n",  # a setext underline is one character repeated
    "Title\n==\n2. **recipe/missing.sh**\n",
    "- ```text\n  x\n  ```\n- **recipe/missing.sh**\n",  # the closing run ends a fence an item opened
    "- ```text\n  x\n  ```\n  - **recipe/missing.sh**\n",
    "- ```\n  x\n- **recipe/missing.sh**\n",  # a sibling item ends the unclosed fence with its item
    "- ```\n3) **recipe/missing.sh**\n",  # so does an ordered line at the margin: a fence is no paragraph for it to interrupt
    "- ```x``` y\n  - **recipe/missing.sh**\n",  # a backtick in the info string: inline code, no fence
    "- Files\n  =\n  2. **recipe/missing.sh**\n",  # an underline at the item's content column ends the paragraph
    "- ```text\n     ```\n  - **recipe/missing.sh**\n",  # a closing run three columns past the item's content still closes
    "- ```text\n  \t ```\n  - **recipe/missing.sh**\n",  # a tab counts to the next stop of four: the same three columns
    "- - **recipe/missing.sh**\n",  # a name after the markers of nested items opened on one line
    "1. - **recipe/missing.sh**\n",
    "- 1) **recipe/missing.sh**\n",
]
NO_ITEM = [
    "===\n2. **recipe/missing.sh**\n",  # no paragraph for the underline: it is text, and 2. cannot interrupt it
    "-\n===\n2. **recipe/missing.sh**\n",
    "text\n-\n    - **recipe/missing.sh**\n",  # an underline: the heading ends the paragraph, and the line is indented code
    "> - quoted item\n\n    - **recipe/missing.sh**\n",  # the quote ended at the blank line, and its item with it
    "> - a\n> - b\n\n    - **recipe/missing.sh**\n",
    "> - a\ncontinued\n\n    - **recipe/missing.sh**\n",
    "> - a\n  ```\n  x\n  ```\n    - **recipe/missing.sh**\n",  # a fence outside the quote ends it
    "> - a\n  # H\n    - **recipe/missing.sh**\n",  # a heading is no lazy line: it ends the quote
    "> - a\n  ***\n    - **recipe/missing.sh**\n",
    "> -\nfoo\n2. **recipe/missing.sh**\n",  # no paragraph of the quote is open, so foo is no lazy line: it opens a paragraph outside it
    "- > - a\n\n      - **recipe/missing.sh**\n",  # an item opened in a quote on the opening line ends with the quote
    "Title\n-=\n2. **recipe/missing.sh**\n",  # `-=` and `=-` are text, no underline, so 2. continues the paragraph
    "Title\n=-\n2. **recipe/missing.sh**\n",
    "- ```text\n  - **recipe/missing.sh**\n  ```\n",  # a fence opened on an item's own line holds its lines
    "1. ~~~\n   - **recipe/missing.sh**\n   ~~~\n",
    "- ```\n\n  - **recipe/missing.sh**\n  ```\n",
    "- - ```\n    - **recipe/missing.sh**\n    ```\n",
    "- ````\n  ```\n  - **recipe/missing.sh**\n  ````\n",  # a shorter run does not close it
    "- ```\n  3) **recipe/missing.sh**\n",
    "- Files\n =\n  2. **recipe/missing.sh**\n",  # an underline short of the item's content column is a lazy line, and 2. cannot interrupt it
    "- a\n  - b\n   =\n    2. **recipe/missing.sh**\n",  # short of the innermost item's column, though past the outer one's
    "- ```text\n      ```\n  - **recipe/missing.sh**\n  ```\n",  # a closing run four columns past the item's content is fence content
    "-\n x\n    - **recipe/missing.sh**\n",  # text short of an empty item's content ends it, and the next line continues that text
    "-\n===\n    - **recipe/missing.sh**\n",
    "- #\n x\n    - **recipe/missing.sh**\n",
    "- -     **recipe/missing.sh**\n",  # five columns after the nested marker: indented code
]


@pytest.mark.parametrize("text", OPENS)
def test_a_name_is_read_where_an_item_opens_after_an_empty_item_a_nested_marker_a_quote_or_a_text_line(text):
    assert _strong(text) == ["recipe/missing.sh"]


@pytest.mark.parametrize("text", NO_ITEM)
def test_a_name_is_no_claim_where_a_line_is_text_or_indented_code_after_an_underline_or_a_quote(text):
    assert _strong(text) == []


@pytest.mark.parametrize("agents, code", [(text, 1) for text in OPENS] + [(text, 0) for text in NO_ITEM])
def test_a_missing_bold_name_fails_the_scan_only_where_markdown_it_reads_an_item(tmp_path, capsys, agents, code):
    got, data = _scan(capsys, _write(tmp_path / "r", {**BASE, "AGENTS.md": agents}), "--fail-on", "fail")
    assert (got, "recipe/missing.sh" in _rows(data)) == (code, bool(code))


@pytest.mark.parametrize("text, lang, lines", [
    ("- ```Bash\n  make x\n\n  make y\n  ```\n- after\n", "bash", [(2, "  make x"), (3, ""), (4, "  make y")]),  # to its closing run
    ("1. ~~~\n   make x\nafter\n", "", [(2, "   make x")]),  # to the first line that leaves the item
])
def test_a_fence_opened_on_an_items_own_line_is_a_fence_with_its_lines(text, lang, lines):
    fences = split(text).fences
    assert [(f.line, f.lang, f.lines) for f in fences] == [(1, lang, lines)]


def test_a_fence_opened_in_a_block_quote_on_an_items_own_line_is_not_read_as_the_items_fence():
    assert split("- > ```\n  > x\n").fences == []


def test_a_tab_after_a_marker_that_is_indented_stops_at_the_next_tab_stop_of_four():
    assert _strong("- x\n    -\t**recipe/missing.sh**\n") == ["recipe/missing.sh"]


# #2266. Each table below is checked against markdown-it-py's tokens: an item's paragraph that starts with the name, or with a checkbox and the name.
_HEAD_NAME = re.compile(r"(?:\[[ xX]\][ \t]+)?\*\*([^*]+)\*\*")
TASK_AND_QUOTED = [
    "- [ ] **build.sh** - b\n",
    "- [x] **build.sh** - b\n",
    "- [X] **build.sh** - b\n",
    "1. [ ] **build.sh** - b\n",
    "- [ ]   **build.sh**\n",
    "- [ ]\t**build.sh**\n",
    "- - [ ] **build.sh**\n",
    "- `recipe/`\n  - [ ] **build.sh**\n",
    "> - **build.sh** - b\n",
    ">- **build.sh**\n",
    ">\t- **build.sh**\n",
    "> \t- **build.sh**\n",  # a tab stops at a column of the whole line: two columns past the quote's content, not four
    ">  \t- **build.sh**\n",
    "> > - **build.sh**\n",
    "> - [ ] **build.sh**\n",
    "> 1. **build.sh**\n",
    "- > - **build.sh**\n",  # a quote on an item's own line
    "- > > - **build.sh**\n",
    "- >- [x] **build.sh**\n",
    "- >    - **build.sh**\n",
    "text\n> - **build.sh**\n",
    "text\n> 2. **build.sh**\n",  # the quote ends the paragraph, so 2. starts a list in it
    "> - `recipe/`\n>   - **build.sh**\n",
    "> - a\n>\n>   ```\n>   x\n>   ```\n>     - **build.sh**\n",  # a fence in a quoted item leaves the item open
    "> - **build.sh** `build.sh`\n",
    "- a\n  > - b\n\n    - **build.sh**\n",  # the quote's item, at the same column of the quote, leaves the outer one open
    "- a\n  > ```\n  > x\n  > ```\n\n    - **build.sh**\n",
    "1. > a\n> 2. **build.sh**\n",  # a marker short of the item's content opens another quote
    "- a\n  - b\n  > x\n\n    - **build.sh**\n",  # and leaves the items it reaches open
    "- a\n  > - b\n  > > x\n\n    - **build.sh**\n",
    ">    - **build.sh**\n",
    "- a\n   - > - c\n  >     x\n  > 2. **build.sh**\n",  # the item in the quote ended with the item the quote was in, so x is indented code
    "- a\n  > - b\n  > > x\n  >\n  >     y\n  > 2. **build.sh**\n",
    "> - a\n> ***\n>     x\n> 2. **build.sh**\n",
    "> - a\n\n>     x\n> 2. **build.sh**\n",  # the item ended with its quote, so x is indented code
    "- - a\n***\n    x\n2. **build.sh**\n",
    "- - a\n```\nx\n```\n    x\n2. **build.sh**\n",
    "-   ***\n    - **build.sh**\n",
    "- > x\n=\ny\n2. **build.sh**\n",  # `=` outside the quote is text of its paragraph, no underline, and so is y
    "> x\n# H\n> 2. **build.sh**\n",  # a heading, an HTML block or a break outside the quote ends it
    "- > x\n    # H\n  > 2. **build.sh**\n",
    "- a\n# H\n2. **build.sh**\n",
    "Title\n-\n2. **build.sh**\n",  # one `-` below a paragraph underlines it
    " - a\n   > - b\n   > > x\n\n     - **build.sh**\n",  # an item one column in stays open around its quotes, whichever of their items ends
    " - a\n   - b\n   > x\n\n     - **build.sh**\n",
    " - a\n   > x\n   > # H\n\n     - **build.sh**\n",
    "> x\n<!-- c -->\n> 2. **build.sh**\n",
    "- > x\n    ---\n  > 2. **build.sh**\n",
    "[a]: b\n2. **build.sh**\n",  # a reference definition is no paragraph for 2. to continue
    "-\n>     x\n[a]: b\n2. **build.sh**\n",
]
NO_TASK_OR_QUOTED = [
    "- [ ]**build.sh**\n",
    "- [-] **build.sh**\n",
    "- [] **build.sh**\n",
    "- [ ] text **build.sh**\n",
    "- [ ] - **build.sh**\n",  # after a checkbox `-` is text
    "- [ ] [ ] **build.sh**\n",
    "[ ] **build.sh**\n",
    "- [ ]\n  **build.sh**\n",
    ">     - **build.sh**\n",
    ">\t\t- **build.sh**\n",
    "- >     - **build.sh**\n",
    "> text\n> 2. **build.sh**\n",
    "> text\n    - more\n> 2. **build.sh**\n",  # four columns in, `- more` is text of the quote's paragraph
    "1. > a\n   > 2. **build.sh**\n",  # 2. is no sibling of the item outside the quote
    "- > 1. a\n  >    2. **build.sh**\n",
    "- a\n  > x\n  >     - **build.sh**\n",  # four columns past the quote's content, whatever the item outside it holds
    "- a\n      - **build.sh**\n",
    "> **build.sh**\n",
    "> [ ] **build.sh**\n",
    "- > **build.sh**\n",
    "- > [ ] **build.sh**\n",
    "> ```\n> - **build.sh**\n> ```\n",
    "- > ```\n  > - **build.sh**\n  > ```\n",  # a fence opened in a quote on an item's own line
    "> <div>\n> - **build.sh**\n> </div>\n",
    "- a\n>   x\n    - **build.sh**\n",  # the marker ended the item, so the line continues the quote's paragraph
    "> x\n=\n> 2. **build.sh**\n",  # `=` continues the quote's paragraph, and so does 2.
    "> - x\n    # H\n>   2. **build.sh**\n",  # four columns in, `# H` is text of the quote's paragraph
    "> - x\n    - **build.sh**\n",
    "- a\n  - > x\n  # H\n  y\n       - **build.sh**\n",  # the heading ended the inner item, so the name is text four columns past the outer one's
    "- a\n  - > - c\n  >   y\n  >     - **build.sh**\n",  # the item in the first quote ended with it
    "> - a\n\n>   x\n>     - **build.sh**\n",
    "- a\n```\nx\n```\n  y\n    - **build.sh**\n",  # the fence ended the item
    "* * *\n  x\n    - **build.sh**\n",  # a thematic break, no item
    "- > x\n---\n  y\n    - **build.sh**\n",  # the break ended the item, so the name continues y
    "> [a]: b\nx\n2. > - **build.sh**\n",
]
STARTS_NO_PARAGRAPH = [  # the item tracking reads a name in these: only the lines where markdown-it-py starts a paragraph rule it out
    "- **build.sh**\n  ---\n",  # a setext heading
    "- [ ] **build.sh**\n  =\n",
    "> - **build.sh**\n>   ---\n",
    "2. <div>\nx\n2. [ ] **build.sh**\n",  # the HTML block ended with its item, so 2. continues x
]


def _markdown_it_names(text: str) -> list[str]:
    """The bold names markdown-it-py reads at the head of a list item, on the item's first line."""
    names, tokens = [], MarkdownIt("commonmark").parse(text)
    for item, first, inline in zip(tokens, tokens[1:], tokens[2:], strict=False):
        if item.type == "list_item_open" and first.type == "paragraph_open" and inline.map[0] == item.map[0] and (m := _HEAD_NAME.match(inline.content)):
            names.append(m[1])
    return names


@pytest.mark.parametrize("text, names", [(t, ["build.sh"]) for t in TASK_AND_QUOTED] + [(t, []) for t in NO_TASK_OR_QUOTED])
def test_a_bold_name_in_a_task_list_or_a_block_quote_is_collected_where_markdown_it_reads_it_at_the_head_of_an_item(text, names):
    assert _markdown_it_names(text) == names
    assert _strong(text) == names


@pytest.mark.parametrize("text", STARTS_NO_PARAGRAPH)
def test_a_name_on_a_line_where_markdown_it_starts_no_paragraph_is_not_collected(text):
    assert _names(text) == _markdown_it_names(text) == []


# Not in the tables above: for `>\t>\t- ` markdown-it-py opens the item and leaves `- ` in its text. CommonMark counts a
# tab as the columns to its stop, and with those columns written as spaces markdown-it-py reads the name.
@pytest.mark.parametrize("text", [">\t>\t- **a/b.sh**\n", ">\t> - **a/b.sh**\n", "> >\t- **a/b.sh**\n"])
def test_a_tab_after_a_quote_marker_reads_as_the_spaces_to_its_stop(text):
    spaces = text.expandtabs(4)
    assert _strong(text) == _strong(spaces) == _markdown_it_names(spaces) == ["a/b.sh"]


@pytest.mark.parametrize("label", ["Linux:", "CI/CD"])
def test_a_bold_label_after_a_checkbox_or_in_a_quoted_item_is_not_collected(label):
    assert _strong(f"- [ ] **{label}** x\n> - **{label}** x\n") == []


@pytest.mark.parametrize("tail", ["build", "build with `recipe/build.sh`"])
@pytest.mark.parametrize("head", ["- [ ] ", "> - "])
def test_a_deleted_file_named_in_bold_in_a_task_list_or_a_quoted_list_fails_the_scan(tmp_path, capsys, head, tail):
    root = _write(tmp_path / "r", {**BASE, "AGENTS.md": f"{head}**recipe/build.sh** - {tail}\n"})
    base = tmp_path / "base.json"
    code, data = _scan(capsys, root, "--fail-on", "fail", "--out", str(base))
    assert (code, [(c["claim"], c["status"], c["match"]) for c in data["claims"]]) == (0, [("recipe/build.sh", "ok", "recipe/build.sh")])
    (root / "recipe/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert (code, _rows(data)) == (1, {"recipe/build.sh": ("path", "fail", 1, "")})
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert (code, data["baseline"]["new"]) == (1, 1)


@pytest.mark.parametrize("text, parents", [
    ("> - `recipe/`\n>   - **build.sh**\n", {2: [1]}),
    ("- > - a\n  > - b\n", {1: [-1], 2: [-1]}),  # two items on one line: the second one of the quote is its sibling
    ("- - a\n    - b\n", {1: [-1], 2: [1, -1]}),
    ("- a\n  - - x\n    y\n", {2: [-1, 1]}),  # line 3 is a later line of the item around line 2's, which lists no name there
    ("> - a\n>   - b\n>     - **build.sh**\n", {2: [1], 3: [2, 1]}),
    ("> - `recipe/`\n> - **build.sh**\n", {}),
    ("> - `recipe/`\n>\n>   - **build.sh**\n", {3: [1]}),  # a blank line of the quote keeps its items
    ("- `recipe/`\n> - **build.sh**\n", {}),  # a marker short of the item's content ends the item
    ("- `recipe/`\n > - **build.sh**\n", {}),
    ("- `recipe/`\n  > - **build.sh**\n", {2: [1]}),  # a quote inside the item
    ("- a\n  > - b\n  >   - **build.sh**\n", {2: [1], 3: [2, 1]}),
    ("- a\n  > - b\n  - **build.sh**\n", {2: [1], 3: [1]}),  # the quote's item ends with it, the outer one stays
    ("- a\n  > - b\n> - **build.sh**\n", {2: [1]}),
    ("> - `recipe/`\n\n  - **build.sh**\n", {}),  # the items of a quote end with the quote
    ("> - `recipe/`\n- **build.sh**\n", {}),
    ("> - `recipe/`\n> > - **build.sh**\n", {}),  # the second marker is short of the item's content in the outer quote
    ("> - `recipe/`\n\n>   - **build.sh**\n", {}),
    ("> > - `recipe/`\n>   - **build.sh**\n", {}),
    (">- `recipe/`\n>  - **build.sh**\n", {}),  # one column past the quote's content, not two
    (" > - `recipe/`\n>   - **build.sh**\n", {2: [1]}),  # the marker moves, the quote's content does not
])
def test_the_items_of_a_block_quote_have_the_parents_they_have_in_it(text, parents):
    assert split(text).parents == parents


@pytest.mark.parametrize("name", ["**build.sh**", "`build.sh`"])
@pytest.mark.parametrize("head", ["> - `recipe/`\n>   - ", "- `recipe/`\n  > - "])
def test_a_bare_name_in_a_quoted_nested_item_is_read_in_the_directory_its_parent_item_names(tmp_path, capsys, head, name):
    root = _write(tmp_path / "r", {**BASE, "other/build.sh": "", "AGENTS.md": f"{head}{name}\n"})
    assert _rows(_scan(capsys, root)[1])["build.sh"] == ("path", "ok", 2, "recipe/build.sh")
    (root / "recipe/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert (code, _rows(data)["build.sh"]) == (1, ("path", "fail", 2, ""))


def test_a_continuation_line_of_a_quoted_item_belongs_to_the_item(tmp_path, capsys):
    agents = "> - `recipe/`\n>   see `build.sh`\n"
    assert split(agents).item_of == {2: 1}
    assert split("> - a\n>   - `recipe/`\n>     see `build.sh`\n").item_of == {3: 2}
    assert split("> - `recipe/`\n> see `build.sh`\n").item_of == {}  # at the quote's margin, as at a file's
    assert split("> - `recipe/`\n>\n").item_of == {}
    rows = _rows(_scan(capsys, _write(tmp_path / "r", {**BASE, "aaa/build.sh": "", "AGENTS.md": agents}))[1])
    assert rows["build.sh"] == ("path", "ok_basename", 2, "recipe/build.sh")  # the match nearest a directory the item names


@pytest.mark.parametrize("name", ["**build.sh**", "`build.sh`"])
@pytest.mark.parametrize("first, then", [
    ("- > - ", "  > - "),
    ("- > > - ", "  > > - "),
    ("> - - ", ">   - "),
    ("- - ", "  - "),
    ("1. - ", "   - "),
])
def test_the_sibling_of_an_item_opened_on_another_items_line_is_not_read_in_its_directory(tmp_path, capsys, first, then, name):
    files = {**BASE, "recipe/README.md": "r\n", "other/build.sh": "", "AGENTS.md": f"{first}`recipe/`\n{then}{name}\n"}
    del files["recipe/build.sh"]
    code, data = _scan(capsys, _write(tmp_path / "r", files), "--fail-on", "fail")
    assert (code, _rows(data)["build.sh"]) == (0, ("path", "ok_basename", 2, "other/build.sh"))


@pytest.mark.parametrize("agents, line, status", [
    ("- > - `recipe/`\n  >   - `build.sh`\n", 2, "fail"),  # a child of the inner item
    ("- - x\n\n  `recipe/`\n  - `build.sh`\n", 4, "fail"),  # the outer item names the directory on a later line, for its own child
    ("- `recipe/`\n  - - `a`\n    `build.sh`\n", 3, "ok_basename"),  # a later line of the item around `a`, not the name an item lists
    ("- - x\n\n  `recipe/`\n- - y\n\n  - `build.sh`\n", 6, "ok_basename"),  # each item around another is an item of its own
])
def test_an_item_around_another_on_its_line_keeps_its_own_lines_and_children(tmp_path, capsys, agents, line, status):
    root = _write(tmp_path / "r", {**BASE, "other/build.sh": "", "AGENTS.md": agents})
    (root / "recipe/build.sh").unlink()
    assert _rows(_scan(capsys, root)[1])["build.sh"][:3] == ("path", status, line)


@pytest.mark.parametrize("agents", [
    "> Intro\n> 2. `recipe/`\n>    - `build.sh`\n",
    "Intro\n2. `recipe/`\n   - `build.sh`\n",
    "Intro\n    - `recipe/`\n      - `build.sh`\n",
])
def test_a_marker_that_continues_a_paragraph_is_no_parent_of_the_items_below(tmp_path, capsys, agents):
    """Contract section 8: such a line is text of the paragraph, no item."""
    files = {**BASE, "recipe/README.md": "r\n", "other/build.sh": "", "AGENTS.md": agents}
    del files["recipe/build.sh"]
    code, data = _scan(capsys, _write(tmp_path / "r", files), "--fail-on", "fail")
    assert (code, _rows(data)["build.sh"]) == (0, ("path", "ok_basename", 3, "other/build.sh"))
    assert split(agents).parents == {}


@pytest.mark.parametrize("text, parents", [
    ("> Intro\n> 1. `recipe/`\n>    - x\n", {3: [2]}),  # `1.` interrupts a paragraph
    ("- a\n2. `recipe/`\n   - x\n", {3: [2]}),  # another list kind after an item, which the tracking of bold names misses (#2333)
    ("- # `recipe/`\n  - x\n", {2: [1]}),  # a heading is no paragraph, and its line opens an item
    ("- Intro\n  2. b\n     - x\n", {3: [1]}),  # text of the item above, which stays the parent
    ("> Intro\n2. `recipe/`\n   - x\n", {3: [2]}),  # out of the quote, where no paragraph is open to continue
])
def test_an_item_that_markdown_it_opens_keeps_its_children(text, parents):
    assert split(text).parents == parents


@pytest.mark.parametrize("text, claimed", [
    ("> - Dependencies:\n>   - `numpy<1`", True),  # a quoted item has its parents
    ("- - Dependencies:\n    - `numpy<1`", True),  # nested in the inner item of the line
    ("- - Dependencies:\n  - `numpy<1`", False),  # its sibling
    ("- Dependencies:\n  - - x\n    `numpy<1`", True),  # a later line of the item around `x`, nested in the label's
    ("Intro\n2. Dependencies:\n   - `numpy<1`", False),  # the label line is text of the paragraph, no item
])
def test_a_dependency_label_applies_to_the_items_nested_under_its_item(tmp_path, capsys, text, claimed):
    # contract: "or of an item that one is nested in"
    pyproject = '[project]\nname = "toy"\nversion = "0.1"\ndependencies = ["numpy>=1.26"]\n'
    data = _scan(capsys, _write(tmp_path / "r", {**BASE, "pyproject.toml": pyproject, "AGENTS.md": f"{text}\n"}))[1]
    found = {c["claim"]: c["status"] for c in data["claims"] if c["kind"] == "dependency"}
    assert found == ({"numpy<1": "fail"} if claimed else {})


@pytest.mark.parametrize("unit", ["- ", "> ", " ", "- > ", "[ ] "])
def test_reading_a_line_of_many_markers_grows_linearly(unit):
    """#999: the head of an item and the open items are read in time linear in the line's length."""
    def timed(n: int):
        line = "- " + unit * n + "x"

        def call():
            stack = [(2, 1, 0)]
            _close_items(stack, line)
            return strong_names.head(line, ROOT_FILES), strip_quote_marks(unit * n + "x")[0][-1:]
        return call
    ratio, result = growth(timed, 2000)
    assert result == (None, "x")
    assert ratio < GROWTH_LIMIT
