# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The per-file ratchets in scripts/ (tree walks, deep parse, suppression reasons, test cross-imports,
test-only code): what each one flags, and that a baseline only shrinks."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
SCRIPTS = PROJECT / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(SCRIPTS))
    return mod


rc = _load("ratchet_common")
deep = _load("check_deep_parse")
supp = _load("check_suppression_reasons")
cross = _load("check_test_cross_imports")
only = _load("check_test_only_code")


def _write(path: Path, src: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(src), encoding="utf-8")
    return path


# --- the shared ratchet ----------------------------------------------------------------


def _describe(_file: str, hit: int) -> tuple[int, str, str]:
    return hit, "a problem", "a fix"


def _scan_two(_root: Path) -> dict[str, list[int]]:
    return {"a.py": [1, 2], "b.py": [1]}


def test_update_never_adds_a_file_missing_from_the_baseline(tmp_path):
    base = tmp_path / "b.json"
    base.write_text(json.dumps({"a.py": 5}))
    assert rc.ratchet_main("x", _scan_two, _describe, ["--root", str(tmp_path), "--baseline", str(base),
                                                               "--update"]) == 0
    assert json.loads(base.read_text()) == {"a.py": 2}
    assert rc.ratchet_main("x", _scan_two, _describe, ["--root", str(tmp_path), "--baseline", str(base)]) == 1


def test_init_writes_current_counts_and_refuses_an_existing_baseline(tmp_path):
    base = tmp_path / "b.json"
    assert rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(base), "--init"]) == 0
    assert json.loads(base.read_text()) == {"a.py": 2, "b.py": 1}
    with pytest.raises(SystemExit):
        rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(base), "--init"])


def test_update_without_a_baseline_refuses(tmp_path):
    with pytest.raises(SystemExit):
        rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(tmp_path / "none.json"), "--update"])


def test_grown_past_base_names_added_and_raised_entries():
    assert rc.grown_past_base({"a": 1, "b": 3, "c": 1}, {"a": 1, "b": 2}) == [
        "b: raised in the baseline from 2 to 3", "c: added to the baseline at 1"]
    assert rc.grown_past_base({"a": 1}, {"a": 2, "b": 1}) == []


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


def test_check_fails_when_the_branch_raised_its_baseline_against_the_base(tmp_path, monkeypatch, capsys):
    _git(tmp_path, "init", "-q", "-b", "main")
    base = tmp_path / "b.json"
    base.write_text(json.dumps({"a.py": 2}))
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-qb", "topic")
    base.write_text(json.dumps({"a.py": 2, "b.py": 1}))  # b.py's site was allowed by editing the baseline
    _git(tmp_path, "commit", "-qam", "raise")
    monkeypatch.setenv("DOKIMI_GROWTH_BASE", "main")
    assert rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(base)]) == 1
    assert "b.py: added to the baseline at 1" in capsys.readouterr().out
    base.write_text(json.dumps({"a.py": 2}))
    assert rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(base)]) == 1  # b.py over 0


# --- deep parse --------------------------------------------------------------------------


@pytest.mark.parametrize("src, expected", [
    ("try:\n    json.loads(s)\nexcept ValueError:\n    pass\n", [2]),
    # an inner handler protects the parse although the outer one does not
    ("try:\n    try:\n        json.loads(s)\n    except RecursionError:\n        pass\nexcept OSError:\n    pass\n", []),
    ("try:\n    try:\n        json.loads(s)\n    except ValueError:\n        pass\nexcept RecursionError:\n    pass\n", []),
    ("try:\n    try:\n        json.loads(s)\n    except ValueError:\n        pass\nexcept OSError:\n    pass\n", [3]),
    ("try:\n    x()\nexcept OSError:\n    yaml.safe_load(s)\n", []),           # a handler body is not the try's body
    ("try:\n    def f():\n        json.loads(s)\nexcept RecursionError:\n    pass\n", []),
    ("try:\n    json.loads(s)  # deep-ok: our own cache\nexcept ValueError:\n    pass\n", []),
    ("try:\n    json.loads(s)\nexcept BaseException:\n    pass\n", []),
    # a module-level tuple of classes is read through: protected only while it lists RecursionError
    ("E = (ValueError, RecursionError)\ntry:\n    json.loads(s)\nexcept E:\n    pass\n", []),
    # a local binding of the same name may be what the handler sees: not read through
    ("E = (ValueError, RecursionError)\ndef f(s):\n    E = (ValueError,)\n    try:\n        json.loads(s)\n"
     "    except E:\n        pass\n", [5]),
    ("E = (ValueError, RecursionError)\ndef f(s, E):\n    try:\n        json.loads(s)\n    except E:\n"
     "        pass\n", [4]),
    ("E = (ValueError, KeyError)\ntry:\n    json.loads(s)\nexcept E:\n    pass\n", [3]),
])
def test_deep_parse_sites(tmp_path, src, expected):
    assert deep.sites(_write(tmp_path / "m.py", src)) == expected


def test_deep_parse_remedy_names_only_helpers_that_exist():
    from dokimi import files

    _, what, fix = deep.describe("dokimi/x.py", 3)
    assert "dokimi.files.read_json_input" in fix and hasattr(files, "read_json_input")
    assert "parse_json_text" not in fix
    assert "RecursionError" not in what  # the one-line problem is in plain words


# --- suppression reasons -----------------------------------------------------------------


@pytest.mark.parametrize("src, expected", [
    ("x = 1  # noqa\n", [1]),
    ("x = 1  # noqa: E731 - a lambda reads better here\n", []),
    ("x = 1  # nosec\n", [1]),
    ("x = 1  # nosec B108\n", [1]),                                  # a bandit id is not a reason
    ("x = 1  # nosec B108, B110\n", [1]),
    ("x = 1  # nosec B108 - the temp dir is our own\n", []),
    ("# ruff: noqa: F401\n", [1]),                                   # file-level forms
    ("# flake8: noqa: F401\n", [1]),
    ("# ruff: noqa: F401 - re-exports for the CLI\n", []),
    ("x = 1  # type: ignore[attr-defined]  # noqa: F401\n", [1]),    # a second directive is not a reason
    ("x = 1  # type: ignore[attr-defined] - the stub lacks it  # noqa: F401\n", []),
])
def test_suppression_reasons(tmp_path, src, expected):
    assert supp.bare(_write(tmp_path / "m.py", src)) == expected


# --- test cross-imports --------------------------------------------------------------------


def test_cross_imports_counts_every_import_form(tmp_path):
    _write(tmp_path / "tests" / "test_a.py", "X = 1\n")
    _write(tmp_path / "tests" / "test_b.py", """\
        from test_a import X
        from tests.test_a import X
        from tests import test_a
        import test_a
        import tests.test_a
        from tests import conftest
        from tests import test_b
    """)
    found = cross.count(tmp_path)
    assert [line for line, _ in found["tests/test_b.py"]] == [1, 2, 3, 4, 5]


# --- test-only code ------------------------------------------------------------------------


def _only_tree(root: Path) -> None:
    _write(root / "dokimi" / "dokimi" / "m.py", "def helper():\n    return 1\n")
    _write(root / "dokimi" / "tests" / "test_m.py", "from dokimi.m import helper\nhelper()\n")


def test_test_only_code_baseline_does_not_hide_its_own_entries(tmp_path):
    _only_tree(tmp_path)
    base = tmp_path / "base.txt"
    argv = ["--root", str(tmp_path), "--baseline", str(base)]
    assert only.main([*argv, "--init"]) == 0
    assert base.read_text() == only.HEADER + "dokimi/dokimi/m.py:1:helper\n"
    assert only.main([*argv, "--update"]) == 0                     # the entry is still found, so kept
    assert base.read_text() == only.HEADER + "dokimi/dokimi/m.py:1:helper\n"
    assert only.main(argv) == 0


def test_test_only_code_update_never_adds_an_entry(tmp_path):
    _only_tree(tmp_path)
    base = tmp_path / "base.txt"
    base.write_text(only.HEADER)
    argv = ["--root", str(tmp_path), "--baseline", str(base)]
    assert only.main([*argv, "--update"]) == 0
    assert base.read_text() == only.HEADER
    assert only.main(argv) == 1


@pytest.mark.timeout(300)  # five scripts parse the whole tree, ~30 s here: past the default 60 s on a slow runner
def test_repo_baselines_pass_on_this_tree():
    for name in ("check_tree_walks", "check_deep_parse", "check_suppression_reasons", "check_test_cross_imports",
                 "check_test_only_code"):
        done = subprocess.run([sys.executable, str(SCRIPTS / f"{name}.py")], cwd=PROJECT, capture_output=True,
                              text=True, check=False)
        assert done.returncode == 0, f"{name}:\n{done.stdout}{done.stderr}"


def test_test_only_code_counts_a_use_inside_an_f_string(tmp_path):
    # before 3.12 an f-string is one token; its fields still use the name
    _only_tree(tmp_path)
    _write(tmp_path / "dokimi" / "dokimi" / "n.py", 'def show():\n    return f"{helper()}"\n')
    assert only.find(tmp_path) == []


@pytest.mark.parametrize("src, expected", [
    # a class body runs inside the try
    ("try:\n    class C:\n        v = json.loads(s)\nexcept ValueError:\n    pass\n", [3]),
    ("try:\n    class C:\n        try:\n            v = json.loads(s)\n        except ValueError:\n            pass\n"
     "except RecursionError:\n    pass\n", []),
    # a decorator or default runs where the def is
    ("try:\n    @deco(json.loads(s))\n    def f(x=json.loads(t)):\n        pass\nexcept ValueError:\n    pass\n", [2, 3]),
    ("try:\n    f = lambda: json.loads(s)\nexcept ValueError:\n    pass\n", []),
])
def test_deep_parse_follows_where_code_runs(tmp_path, src, expected):
    assert deep.sites(_write(tmp_path / "m.py", src)) == expected


def test_test_only_code_skips_qualified_registry_decorator_calls(tmp_path):
    _write(tmp_path / "dokimi" / "dokimi" / "m.py", "@plugin.register('h')\ndef handler():\n    return 1\n")
    _write(tmp_path / "dokimi" / "tests" / "test_m.py", "from dokimi.m import handler\nhandler()\n")
    assert only.find(tmp_path) == []


def test_deleting_a_baseline_the_base_branch_has_fails(tmp_path, monkeypatch, capsys):
    _git(tmp_path, "init", "-q", "-b", "main")
    base = tmp_path / "b.json"
    base.write_text("{}\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-qb", "topic")
    base.unlink()
    monkeypatch.setenv("DOKIMI_GROWTH_BASE", "main")
    assert rc.ratchet_main("x", lambda _r: {}, _describe, ["--baseline", str(base)]) == 1
    assert "deletes it" in capsys.readouterr().out


def test_a_symlinked_baseline_is_refused(tmp_path, capsys):
    real = tmp_path / "elsewhere" / "b.json"
    _write(real, "{}\n")
    link = tmp_path / "b.json"
    link.symlink_to(real)
    assert rc.ratchet_main("x", lambda _r: {}, _describe, ["--baseline", str(link)]) == 1
    assert "symlink" in capsys.readouterr().out


def test_the_base_ref_is_the_one_ci_local_resolves(monkeypatch):
    # ci_local.py passes --remote/--base to every step as DOKIMI_GROWTH_BASE
    monkeypatch.setenv("DOKIMI_GROWTH_BASE", "upstream/main")
    assert rc.base_ref() == "upstream/main"


# --- the short report -------------------------------------------------------------------------


report = _load("ratchet_report")
WORKFLOW = PROJECT.parent / ".github" / "workflows" / "cli-interface-comment.yml"


def _scan_five(_root: Path) -> dict[str, list[int]]:
    return {"a.py": [1, 2, 3, 4, 5, 6, 7, 8]}


def test_a_failing_check_lists_only_the_new_sites_and_caps_its_annotations(tmp_path, monkeypatch, capsys):
    base = tmp_path / "b.json"
    base.write_text(json.dumps({"a.py": 1}))
    monkeypatch.setenv("RATCHET_RESULTS", str(tmp_path / "out"))
    assert rc.ratchet_main("x_baseline.json", _scan_five, _describe, ["--root", str(tmp_path), "--baseline", str(base)]) == 1
    out = capsys.readouterr().out
    assert out.count("::error") == rc.ANNOTATIONS_PER_CHECK
    assert "::group::2 more" in out and "a.py:7" in out and "a.py:1  " not in out  # the grandfathered line is never named
    saved = json.loads((tmp_path / "out" / "x.json").read_text())
    assert [n["line"] for n in saved["new"]] == [2, 3, 4, 5, 6, 7, 8] and saved["sites"] == 8


def test_new_sites_are_the_ones_on_lines_the_branch_added(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    src = tmp_path / "a.py"
    src.write_text("1\n2\n3\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    src.write_text("1\nnew\n2\n3\n")  # one site was added in the middle
    monkeypatch.setenv("DOKIMI_GROWTH_BASE", "main")
    found = [rc.Finding("a.py", n, "w", "f") for n in (1, 3, 4, 5)]  # lines 1, 3, 4 existed; 2 is the new line
    assert [f.line for f in rc.pick_new(tmp_path, "a.py", [rc.Finding("a.py", n, "w", "f") for n in (1, 2, 3, 4)], 1)] == [2]
    assert [f.line for f in rc.pick_new(tmp_path, "a.py", found, 4)] == [1, 3, 4, 5]


def _result(new: dict[str, int]) -> dict[str, dict]:
    return {c: {"check": c, "sites": 3, "new": [{"path": f"dokimi/{c}.py", "line": i + 1, "what": "w", "fix": "f"}
                                                  for i in range(new.get(c, 0))]} for c in report.CHECKS}


def test_the_report_says_the_result_in_one_plain_sentence():
    clean = report.markdown(_result({}), [])
    assert clean.startswith("**No new problems; the 8 gardening checks passed.**")
    two = report.markdown(_result({"tree_walks": 1, "test_cross_imports": 1}), [])
    assert two.startswith("**2 new problems: a function copies dokimi's unreadable-folder helper, and a test imports "
                          "from another test.**")
    top = two.split("\n")[0]
    for jargon in ("ratchet", "baseline", "RecursionError", "noqa"):
        assert jargon not in top
    assert "<details><summary>Second copy of the unreadable-folder helper (1)</summary>" in two
    assert "<details><summary>Passed (6)</summary>" in two
    assert "Function that only tests use (0)" not in two  # a check with nothing to report is only in Passed


def test_a_check_that_wrote_no_result_is_said_not_passed():
    data = _result({})
    del data["deep_parse"]
    assert report.markdown(data, [report.CHECKS["deep_parse"][0]]).startswith(
        "**No new problems found, but 1 of the 8 gardening checks did not report.**")


def test_the_comment_workflow_carries_the_same_check_texts_as_the_report():
    text = WORKFLOW.read_text(encoding="utf-8")
    for fields in report.CHECKS.values():
        for field in fields:
            assert json.dumps(field) in text
    assert json.dumps(report.BASELINE_NOTE) in text
    assert set(report.BASELINE_ROWS) == set(rc.BASELINE_KINDS)
    for kind, row in report.BASELINE_ROWS.items():
        assert f"{kind}: {json.dumps(row)}," in text


@pytest.mark.parametrize("handler", ["RuntimeError", "Exception", "(ValueError, RuntimeError)"])
def test_a_handler_for_a_class_above_recursion_error_protects_a_parse(tmp_path, handler):
    src = f"try:\n    json.loads(s)\nexcept {handler}:\n    pass\n"
    assert deep.sites(_write(tmp_path / "m.py", src)) == []


walks = _load("check_tree_walks")


@pytest.mark.parametrize("src, flagged", [
    ("def _fail(error):\n    raise error\n", True),
    ("def _fail(error):\n    \"\"\"Raise it.\"\"\"\n    raise error\n", True),   # a docstring is not a body
    ("def _fail(error):\n    raise OSError(error)\n", False),
    ("def _fail(error):\n    log(error)\n    raise error\n", False),
    ("def _fail(a, b):\n    raise a\n", False),
    # the listings themselves are check_listings.py's, not this check's
    ("import os\nfor x in os.walk(root):\n    pass\nroot.rglob('*')\n", False),
])
def test_tree_walks_flags_only_a_private_copy_of_the_raising_onerror(tmp_path, src, flagged):
    assert (walks.sites(_write(tmp_path / "m.py", src)) == [1]) is flagged


def test_a_stale_baseline_entry_fails_until_it_is_lowered(tmp_path, capsys):
    base = tmp_path / "b.json"
    base.write_text(json.dumps({"a.py": 3, "b.py": 1, "gone.py": 1}))
    argv = ["--root", str(tmp_path), "--baseline", str(base)]
    assert rc.ratchet_main("x", _scan_two, _describe, argv) == 1
    out = capsys.readouterr().out
    assert "a.py" in out and "gone.py" in out and "b.py" not in out
    assert rc.ratchet_main("x", _scan_two, _describe, [*argv, "--update"]) == 0
    assert rc.ratchet_main("x", _scan_two, _describe, argv) == 0


def test_test_only_code_stale_entry_fails(tmp_path):
    _only_tree(tmp_path)
    base = tmp_path / "base.txt"
    base.write_text(only.HEADER + "dokimi/dokimi/m.py:1:helper\ndokimi/dokimi/old.py:3:gone\n")
    argv = ["--root", str(tmp_path), "--baseline", str(base)]
    assert only.main(argv) == 1
    assert only.main([*argv, "--update"]) == 0
    assert only.main(argv) == 0


def test_test_only_code_ignores_untracked_files(tmp_path):
    # a run's output that names the helper does not make it documented
    _only_tree(tmp_path)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _write(tmp_path / "dokimi" / "results" / "run.json", '{"called": "helper"}\n')
    assert only.find(tmp_path) == ["dokimi/dokimi/m.py:1:helper"]


@pytest.mark.parametrize("changelog", ["dokimi/CHANGELOG.md", "dokimi/changelog.d/20261217_fix.md"])
def test_test_only_code_reads_a_fragment_as_the_changelog_it_becomes(tmp_path, changelog):
    # a release moves the fragments into CHANGELOG.md; the verdict must not change when it does
    _only_tree(tmp_path)
    _write(tmp_path / changelog, "- **Fixed** `helper` returns 1.\n")
    assert only.find(tmp_path) == []


def test_the_large_file_hook_lets_the_changelog_grow():
    # every release adds a section and CHANGELOG.md keeps every entry, so a size cap would stop a release
    config = (PROJECT.parent / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    hook = config.split("- id: check-added-large-files", 1)[1].split("- id:", 1)[0]
    exclude = next(line.split(":", 1)[1].strip() for line in hook.splitlines() if line.strip().startswith("exclude:"))
    assert re.search(exclude, "dokimi/CHANGELOG.md")
    assert not re.search(exclude, "dokimi/docs/README.md")


@pytest.mark.parametrize("src, expected", [
    ("import os  # NOQA: F401\n", [1]),                              # ruff reads noqa in any case
    ("import os  # noqa: F401 F811\n", [1]),                        # space-separated codes are codes
    ("import os  # noqa: F401 F811 - re-exported for the CLI\n", []),
])
def test_suppression_reasons_reads_noqa_like_ruff(tmp_path, src, expected):
    assert supp.bare(_write(tmp_path / "m.py", src)) == expected


def test_cross_imports_ignores_a_same_named_module_elsewhere(tmp_path):
    _write(tmp_path / "tests" / "test_a.py", "X = 1\n")
    _write(tmp_path / "tests" / "test_b.py", """\
        import vendor.test_a
        from vendor.test_a import X
        from .test_a import X
        from . import test_a
    """)
    assert [line for line, _ in cross.count(tmp_path)["tests/test_b.py"]] == [3, 4]


@pytest.mark.parametrize("decl", ['__all__: list[str] = ["probe"]', '__all__ = []\n__all__ += ["probe"]'])
def test_test_only_code_reads_every_form_of_all(tmp_path, decl):
    _write(tmp_path / "dokimi" / "dokimi" / "m.py", f"{decl}\n\n\ndef probe():\n    return 1\n")
    _write(tmp_path / "dokimi" / "tests" / "test_m.py", "from dokimi.m import probe\nprobe()\n")
    assert only.find(tmp_path) == []


@pytest.mark.parametrize("text", ['{"a.py": NaN}', '{"a.py": true}', '{"a.py": -1}', '{"a.py": 1.5}', "[1]",
                                  '{"a.py": Infinity}'])
def test_a_baseline_count_that_is_not_a_whole_number_fails(tmp_path, text, capsys):
    base = tmp_path / "b.json"
    base.write_text(text)
    assert rc.ratchet_main("x", _scan_two, _describe, ["--root", str(tmp_path), "--baseline", str(base)]) == 1
    assert "b.json" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(base), "--update"])


def test_a_parse_a_generator_defers_is_judged_where_it_runs(tmp_path):
    src = """\
        def f(texts):
            try:
                rows = (json.loads(s) for s in texts)
            except OSError:
                return None
            try:
                return list(rows)
            except (ValueError, RecursionError):
                return None
    """
    assert deep.sites(_write(tmp_path / "m.py", src)) == []
    # the first ``in`` runs where the generator is made, inside that try
    eager = "try:\n    rows = (x for x in json.loads(s))\nexcept OSError:\n    pass\n"
    assert deep.sites(_write(tmp_path / "n.py", eager)) == [2]


@pytest.mark.parametrize("src, expected", [
    ("import os  # fmt: skip  # noqa: F401\n", [1]),                   # a later suppression in the comment
    ("x = 1  # noqa: E731 # pragma: no cover\n", [1]),                  # a coverage pragma is not a reason
    ("x = 1  # noqa: E731 # pragma: no cover - kept for the old API\n", []),
    ("x = 1  # fmt: skip\n", []),                                       # no suppression at all
])
def test_suppression_reasons_finds_a_suppression_anywhere_in_the_comment(tmp_path, src, expected):
    assert supp.bare(_write(tmp_path / "m.py", src)) == expected


def test_cross_imports_reads_nested_test_folders(tmp_path):
    _write(tmp_path / "tests" / "test_a.py", "X = 1\n")
    _write(tmp_path / "tests" / "unit" / "test_c.py", "Y = 1\n")
    _write(tmp_path / "tests" / "unit" / "test_new.py", """\
        from tests.test_a import X
        from ..test_a import X
        from tests.unit import test_c
        from tests.unit.test_c import Y
    """)
    _write(tmp_path / "tests" / "fixtures" / "task" / "test_outputs.py", "from tests.test_a import X\n")
    found = cross.count(tmp_path)
    assert [line for line, _ in found["tests/unit/test_new.py"]] == [1, 2, 3, 4]
    assert list(found) == ["tests/unit/test_new.py"]  # fixture trees are data


def test_cross_imports_counts_one_import_once_when_a_symbol_shares_a_module_name(tmp_path):
    _write(tmp_path / "tests" / "test_a.py", "def test_b():\n    pass\n")
    _write(tmp_path / "tests" / "test_b.py", "X = 1\n")
    _write(tmp_path / "tests" / "test_c.py", "from tests.test_a import test_b\n")
    assert cross.count(tmp_path)["tests/test_c.py"] == [(1, "test_a: test_b")]


def test_cross_imports_tells_same_named_modules_in_different_folders_apart(tmp_path):
    _write(tmp_path / "tests" / "integration" / "test_common.py", "X = 1\n")
    _write(tmp_path / "tests" / "unit" / "test_common.py", """\
        from tests.integration.test_common import X
        from tests.unit.test_common import X
    """)
    assert [line for line, _ in cross.count(tmp_path)["tests/unit/test_common.py"]] == [1]


def test_cross_imports_reads_a_bare_import_from_another_test_folder(tmp_path):
    _write(tmp_path / "tests" / "unit" / "test_helper.py", "X = 1\n")
    _write(tmp_path / "tests" / "test_consumer.py", "def f():\n    from test_helper import X\n")
    assert cross.count(tmp_path)["tests/test_consumer.py"] == [(2, "test_helper: X")]


def test_cross_imports_keeps_searching_past_a_namespace_folder(tmp_path):
    _write(tmp_path / "tests" / "unit" / "test_helper.py", "X = 1\n")
    _write(tmp_path / "tests" / "test_helper" / "data.py", "")
    _write(tmp_path / "tests" / "test_consumer.py", "def f():\n    from test_helper import X\n")
    assert cross.count(tmp_path)["tests/test_consumer.py"] == [(2, "test_helper: X")]


def test_cross_imports_gives_a_package_precedence_over_a_same_named_module(tmp_path):
    _write(tmp_path / "tests" / "__init__.py", "")
    _write(tmp_path / "tests" / "unit.py", "")
    _write(tmp_path / "tests" / "unit" / "__init__.py", "")
    _write(tmp_path / "tests" / "unit" / "test_helper.py", "X = 1\n")
    _write(tmp_path / "tests" / "test_consumer.py", """\
        from tests.unit import test_helper
        from .unit import test_helper
    """)
    assert cross.count(tmp_path)["tests/test_consumer.py"] == [(1, "test_helper: test_helper"),
                                                                (2, "test_helper: test_helper")]


@pytest.mark.parametrize("mode", ["--update", "--init"])
def test_a_symlinked_baseline_is_never_written_through(tmp_path, mode):
    real = tmp_path / "elsewhere" / "b.json"
    _write(real, '{"a.py": 5}\n')
    link = tmp_path / "b.json"
    link.symlink_to(real)
    with pytest.raises(SystemExit):
        rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(link), mode])
    _only_tree(tmp_path)
    only_link = tmp_path / "only.txt"
    only_real = tmp_path / "elsewhere" / "only.txt"
    _write(only_real, only.HEADER)
    only_link.symlink_to(only_real)
    with pytest.raises(SystemExit):
        only.main(["--root", str(tmp_path), "--baseline", str(only_link), mode])
    assert real.read_text() == '{"a.py": 5}\n' and only_real.read_text() == only.HEADER


def test_a_dangling_symlink_is_not_created_by_init(tmp_path):
    link = tmp_path / "b.json"
    link.symlink_to(tmp_path / "target.json")
    with pytest.raises(SystemExit):
        rc.ratchet_main("x", _scan_two, _describe, ["--baseline", str(link), "--init"])
    assert not (tmp_path / "target.json").exists()


@pytest.mark.parametrize("kind, says, never", [
    ("stale", "--update", "fix the new site"),
    ("raised", "fix the new site", "--update"),
    ("deleted", "Keep the file", "fix the new site"),
    ("invalid", "Restore the copy", "fix the new site"),
])
def test_each_baseline_problem_gets_its_own_explanation(kind, says, never):
    new = [{"path": "dokimi/a.py", "line": 0, "what": "w", "fix": "f", "baseline": kind}]
    md = report.markdown({"tree_walks": {"new": new}}, [])
    row = next(line for line in md.splitlines() if line.startswith("- `dokimi/a.py`"))
    assert says in row and never not in row
    assert report.comment_result({"tree_walks": {"new": new}}, [])["rows"][0]["baseline"] == kind


def test_a_stale_entry_reaches_the_report_as_stale(tmp_path, monkeypatch):
    monkeypatch.setenv("RATCHET_RESULTS", str(tmp_path / "out"))
    base = tmp_path / "x_baseline.json"
    base.write_text('{"a.py": 3}\n')
    assert rc.ratchet_main("x_baseline.json", _scan_two, _describe,
                           ["--root", str(tmp_path), "--baseline", str(base)]) == 1
    rows = json.loads((tmp_path / "out" / "x.json").read_text())["new"]
    assert [r["baseline"] for r in rows if r["baseline"]] == ["stale"]


def test_a_waiver_in_a_string_does_not_waive_a_parse_or_a_copy(tmp_path):
    src = 'import json\ndef f(text):\n    try:\n        json.loads(text); label = "# deep-ok: example"\n' \
          '    except ValueError:\n        pass\ndef _fail(e="# walk-ok: example"):\n    raise e\n'
    path = _write(tmp_path / "m.py", src)
    assert deep.sites(path) == [4]
    assert walks.sites(path) == [7]


def test_a_waiver_comment_still_waives(tmp_path):
    src = 'import json\ndef f(text):\n    try:\n        json.loads(text)  # deep-ok: a cache\n' \
          '    except ValueError:\n        pass\ndef _fail(e):  # walk-ok: a script run before dokimi is importable\n' \
          '    raise e\n'
    path = _write(tmp_path / "m.py", src)
    assert deep.sites(path) == []
    assert walks.sites(path) == []


def test_cross_imports_reads_a_dotted_import_of_a_nested_package_and_a_suffix_module(tmp_path):
    _write(tmp_path / "tests" / "unit" / "__init__.py", "")
    _write(tmp_path / "tests" / "unit" / "test_helper.py", "def helper(): return 1\n")
    _write(tmp_path / "tests" / "probe_test.py", "def helper(): return 1\n")
    _write(tmp_path / "tests" / "test_consumer.py", """\
        from unit.test_helper import helper
        from probe_test import helper
        import unit.test_helper
        from vendor.unit.test_helper import helper
    """)
    assert [line for line, _ in cross.count(tmp_path)["tests/test_consumer.py"]] == [1, 2, 3]


def test_a_directory_that_cannot_be_listed_aborts_the_scan(tmp_path, monkeypatch, capsys):
    _write(tmp_path / "dokimi" / "sub" / "m.py", "import os\nos.walk('x')\n")
    real = rc.os.walk

    def walk(top, onerror=None, **kw):
        if onerror is not None and Path(top) == tmp_path / "dokimi":
            onerror(PermissionError(13, "Permission denied", str(tmp_path / "dokimi" / "sub")))
        return real(top, onerror=onerror, **kw)

    monkeypatch.setattr(rc.os, "walk", walk)
    with pytest.raises(PermissionError):
        walks.scan(tmp_path)
    with pytest.raises(PermissionError):
        deep.scan(tmp_path)
    baseline = tmp_path / "b.json"
    baseline.write_text('{"dokimi/sub/m.py": 1}\n')
    assert walks.main(["--root", str(tmp_path), "--baseline", str(baseline), "--update"]) == 2
    assert baseline.read_text() == '{"dokimi/sub/m.py": 1}\n'
    assert "cannot scan" in capsys.readouterr().err


def test_a_folder_that_cannot_be_entered_is_not_an_empty_one(tmp_path, monkeypatch):
    # from Python 3.14 ``Path.is_dir()`` answers False for a folder it may not enter; simulate it on every version
    locked = tmp_path / "dokimi"
    locked.mkdir()
    real_stat = rc.os.stat

    def stat(p, *a, **kw):
        if Path(p) == locked:
            raise PermissionError(13, "Permission denied", str(p))
        return real_stat(p, *a, **kw)

    monkeypatch.setattr(Path, "is_dir", lambda self, **kw: False)
    monkeypatch.setattr(rc.os, "stat", stat)
    with pytest.raises(PermissionError):
        rc.py_files(locked)
    assert rc.py_files(tmp_path / "missing") == []


def test_test_only_code_reports_an_unlistable_folder_and_exits_2(tmp_path, monkeypatch, capsys):
    _only_tree(tmp_path)
    baseline = tmp_path / "b.txt"
    baseline.write_text("# header\n")

    def fail(root, skip=()):
        raise PermissionError(13, "Permission denied", str(root / "dokimi" / "dokimi" / "sub"))

    monkeypatch.setattr(only, "find", fail)
    assert only.main(["--root", str(tmp_path), "--baseline", str(baseline), "--update"]) == 2
    assert baseline.read_text() == "# header\n"
    assert "cannot scan" in capsys.readouterr().err


def test_cross_imports_reads_a_sibling_test_folder_pytest_puts_on_the_path(tmp_path):
    # tests/feature/ has no __init__.py, so pytest puts it on sys.path: ``unit`` is its regular package
    _write(tmp_path / "tests" / "feature" / "test_discovery.py", "")
    _write(tmp_path / "tests" / "feature" / "unit" / "__init__.py", "")
    _write(tmp_path / "tests" / "feature" / "unit" / "test_helper.py", "X = 1\n")
    _write(tmp_path / "tests" / "test_consumer.py", "from unit.test_helper import X\n")
    assert [line for line, _ in cross.count(tmp_path)["tests/test_consumer.py"]] == [1]


def test_cross_imports_ignores_a_regular_package_that_wins_over_a_test_namespace_folder(tmp_path):
    # the project folder is on sys.path: ``unit`` there is a regular package and beats the plain folder tests/unit/
    _write(tmp_path / "unit" / "__init__.py", "")
    _write(tmp_path / "unit" / "test_helper.py", "X = 1\n")
    _write(tmp_path / "tests" / "unit" / "test_helper.py", "X = 2\n")
    _write(tmp_path / "tests" / "test_consumer.py", "from unit.test_helper import X\n")
    assert "tests/test_consumer.py" not in cross.count(tmp_path)


def test_cross_imports_follows_a_dotted_path_one_name_at_a_time(tmp_path):
    # unit/ is a plain folder in both the project folder and tests/; unit/sub/ is a regular package only at the root
    _write(tmp_path / "unit" / "sub" / "__init__.py", "")
    _write(tmp_path / "unit" / "sub" / "test_helper.py", "X = 1\n")
    _write(tmp_path / "tests" / "unit" / "sub" / "test_helper.py", "X = 2\n")
    _write(tmp_path / "tests" / "test_consumer.py", "from unit.sub.test_helper import X\n")
    assert "tests/test_consumer.py" not in cross.count(tmp_path)


def test_cross_imports_does_not_search_the_folder_of_a_file_in_a_package(tmp_path):
    # pytest imports tests/feature/test_consumer.py as feature.test_consumer and puts only tests/ on sys.path
    _write(tmp_path / "unit" / "__init__.py", "")
    _write(tmp_path / "unit" / "test_helper.py", "X = 1\n")
    _write(tmp_path / "tests" / "feature" / "__init__.py", "")
    _write(tmp_path / "tests" / "feature" / "unit" / "__init__.py", "")
    _write(tmp_path / "tests" / "feature" / "unit" / "test_helper.py", "X = 2\n")
    _write(tmp_path / "tests" / "feature" / "test_consumer.py", "from unit.test_helper import X\n")
    assert "tests/feature/test_consumer.py" not in cross.count(tmp_path)


def test_a_py_file_with_an_upper_case_suffix_is_scanned_where_the_file_system_ignores_case(tmp_path, monkeypatch):
    path = _write(tmp_path / "dokimi" / "module.PY", "import os\nos.walk('.')\n")
    monkeypatch.setattr(rc.os.path, "normcase", lambda n: n.lower())  # what ntpath does on Windows
    assert path in rc.py_files(tmp_path / "dokimi")


# --- the review of 2026-12-10 -------------------------------------------------------------------


@pytest.mark.parametrize("src, expected", [
    ("x = 1  # noqa: E731 # pragma: no cover\n", [1]),
    ("x = 1  # noqa: E731 # PRAGMA: NO COVER\n", [1]),       # coverage.py reads the pragma in either case
    ("x = 1  # noqa: E731 # Pragma no branch\n", [1]),
    ("x = 1  # noqa: E731 - a lambda reads better here # PRAGMA: NO COVER\n", []),  # a reason, then a pragma
])
def test_suppression_reasons_does_not_take_a_coverage_pragma_in_any_case_for_a_reason(tmp_path, src, expected):
    assert supp.bare(_write(tmp_path / "m.py", src)) == expected


@pytest.mark.parametrize("call", ["tomllib.loads(text)", "tomllib.load(handle)"])
def test_deep_parse_flags_a_toml_parse(tmp_path, call):
    src = f"import tomllib\ntry:\n    {call}\nexcept tomllib.TOMLDecodeError:\n    pass\n"
    assert deep.sites(_write(tmp_path / "m.py", src)) == [3]


def test_the_recursion_rule_leaves_the_no_alias_loader_alone(tmp_path):
    # it refuses deep nesting as YamlRefused itself, so a handler for that is enough
    src = "try:\n    load_no_alias_yaml(s)\nexcept YamlRefused:\n    pass\n"
    assert deep.sites(_write(tmp_path / "m.py", src)) == []


# --- digit limit (#2173) ------------------------------------------------------------------


@pytest.mark.parametrize("src, expected", [
    # a handler for the decode error alone lets an integer past the digit limit out
    ("try:\n    json.loads(s)\nexcept json.JSONDecodeError:\n    pass\n", [2]),
    ("try:\n    tomllib.loads(s)\nexcept (OSError, tomllib.TOMLDecodeError):\n    pass\n", [2]),
    ("try:\n    yaml.safe_load(s)\nexcept yaml.YAMLError:\n    pass\n", [2]),
    ("try:\n    yaml.safe_load(s)\nexcept YamlRefused:\n    pass\n", [2]),
    # dokimi.yaml_safe's loader, called by its bare name or through the module
    ("try:\n    load_no_alias_yaml(s)\nexcept YamlRefused:\n    pass\nexcept yaml.YAMLError:\n    pass\n", [2]),
    ("try:\n    yaml_safe.load_no_alias_yaml(s)\nexcept YamlRefused:\n    pass\n", [2]),
    ("try:\n    load_no_alias_yaml(s)\nexcept (yaml.YAMLError, ValueError):\n    pass\n", []),
    # ValueError, or a class above it, stops it: in the same handler, a later one, or an enclosing try
    ("try:\n    json.loads(s)\nexcept (json.JSONDecodeError, ValueError):\n    pass\n", []),
    ("try:\n    json.loads(s)\nexcept json.JSONDecodeError:\n    pass\nexcept ValueError:\n    pass\n", []),
    ("try:\n    json.loads(s)\nexcept json.JSONDecodeError:\n    pass\nexcept Exception:\n    pass\n", []),
    ("try:\n    try:\n        json.loads(s)\n    except json.JSONDecodeError:\n        pass\nexcept ValueError:\n    pass\n", []),
    ("try:\n    json.loads(s)\nexcept BaseException:\n    pass\n", []),
    ("try:\n    json.loads(s)\nexcept:\n    pass\n", []),
    # a try that names no decode error is not this rule's (RecursionError is the other one's)
    ("try:\n    json.loads(s)\nexcept OSError:\n    pass\n", []),
    ("try:\n    x()\nexcept json.JSONDecodeError:\n    json.loads(s)\n", []),  # a handler body is not the try's body
    ("try:\n    def f():\n        json.loads(s)\nexcept json.JSONDecodeError:\n    pass\n", []),
    # an inner try that names the decode error is still open when the outer one catches only OSError
    ("try:\n    try:\n        json.loads(s)\n    except json.JSONDecodeError:\n        pass\nexcept OSError:\n    pass\n", [3]),
    ("try:\n    json.loads(s)  # digits-ok: dokimi's own file\nexcept json.JSONDecodeError:\n    pass\n", []),
    ("try:\n    json.loads(s)  # deep-ok: our own cache\nexcept json.JSONDecodeError:\n    pass\n", [2]),  # the other rule's waiver
    ("E = (OSError, json.JSONDecodeError)\ntry:\n    json.loads(s)\nexcept E:\n    pass\n", [3]),
    ("E = (ValueError, json.JSONDecodeError)\ntry:\n    json.loads(s)\nexcept E:\n    pass\n", []),
])
def test_digit_limit_sites(tmp_path, src, expected):
    assert deep.digit_sites(_write(tmp_path / "m.py", src)) == expected


def test_each_rule_has_its_own_baseline_and_a_site_the_other_does_not_see(tmp_path, capsys):
    _write(tmp_path / "dokimi" / "m.py", "import json\ndef f(s):\n    try:\n        return json.loads(s)\n"
           "    except (json.JSONDecodeError, RecursionError):\n        return None\n")
    _write(tmp_path / "dokimi" / "n.py", "import json\ndef f(s):\n    try:\n        return json.loads(s)\n"
           "    except ValueError:\n        return None\n")
    assert deep.scan(tmp_path) == {"dokimi/n.py": [4]} and deep.scan_digits(tmp_path) == {"dokimi/m.py": [4]}
    digits = tmp_path / "d.json"
    digits.write_text("{}\n")
    argv = ["--root", str(tmp_path), "--rule", "digits", "--baseline", str(digits)]
    assert deep.main(argv) == 1
    assert "dokimi/m.py" in capsys.readouterr().out
    digits.write_text('{"dokimi/m.py": 1}\n')
    assert deep.main(argv) == 0


def test_the_digit_limit_advice_keeps_a_yaml_handler_for_the_yaml_errors():
    import yaml

    from dokimi.yaml_safe import YamlRefused
    assert not issubclass(yaml.YAMLError, ValueError) and not issubclass(YamlRefused, ValueError)
    advice = deep.describe_digits("m.py", 1)[2]
    assert "add ValueError next to the parse's own error, keeping that handler" in advice
    assert "YAMLError and YamlRefused are not" in advice and "the decode errors are subclasses" not in advice
    fix = report.CHECKS["digit_limit"][3]
    assert "keep that handler" in fix and "`YAMLError` and `YamlRefused` are not" in fix
    assert "the parser's own errors are subclasses" not in fix


@pytest.mark.parametrize("flag", ["--baseline", "--base", "--b"])
def test_a_baseline_flag_needs_the_rule_it_belongs_to(tmp_path, flag):
    with pytest.raises(SystemExit):
        deep.main(["--root", str(tmp_path), flag, str(tmp_path / "b.json")])
    with pytest.raises(SystemExit):
        deep.main(["--root", str(tmp_path), f"{flag}={tmp_path / 'b.json'}"])


def test_without_a_rule_both_rules_run_against_their_own_baselines(tmp_path, capsys):
    _write(tmp_path / "dokimi" / "m.py", "import json\ndef f(s):\n    try:\n        return json.loads(s)\n"
           "    except (json.JSONDecodeError, RecursionError):\n        return None\n")
    assert deep.main(["--root", str(tmp_path)]) == 1  # a new site of the digit rule only, past scripts/digit_limit_baseline.json
    assert "dokimi/m.py" in capsys.readouterr().out


def test_a_toml_parse_of_a_deeply_nested_document_raises_recursion_error():
    tomllib = pytest.importorskip("tomllib")
    with pytest.raises(RecursionError):
        tomllib.loads("a=" + "[" * 100_000 + "]" * 100_000)


def test_test_only_code_stops_on_a_module_it_cannot_parse(tmp_path, capsys):
    _only_tree(tmp_path)
    base = tmp_path / "b.txt"
    base.write_text(only.HEADER + "dokimi/dokimi/m.py:1:helper\n")
    _write(tmp_path / "dokimi" / "dokimi" / "m.py", "def helper():\n    return 1\ndef broken(:\n")
    argv = ["--root", str(tmp_path), "--baseline", str(base)]
    assert only.main([*argv, "--update"]) == 2
    assert base.read_text() == only.HEADER + "dokimi/dokimi/m.py:1:helper\n"  # the entry is not dropped
    assert only.main(argv) == 2
    assert "cannot scan" in capsys.readouterr().err


def test_a_per_file_ratchet_stops_on_a_module_it_cannot_parse(tmp_path, capsys):
    _write(tmp_path / "dokimi" / "m.py", "def _fail(e):\n    raise e\ndef broken(:\n")
    base = tmp_path / "b.json"
    base.write_text('{"dokimi/m.py": 1}\n')
    assert walks.main(["--root", str(tmp_path), "--baseline", str(base), "--update"]) == 2
    assert base.read_text() == '{"dokimi/m.py": 1}\n'


def _renamed_repo(tmp_path: Path, monkeypatch) -> Path:
    """A repository whose branch renamed tests/test_old.py, which has one site on record, to tests/test_new.py."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _write(tmp_path / "tests" / "test_old.py", "x = 1\n")
    base = tmp_path / "b.json"
    base.write_text('{"tests/test_old.py": 1}\n')
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-qb", "topic")
    _git(tmp_path, "mv", "tests/test_old.py", "tests/test_new.py")
    monkeypatch.setenv("DOKIMI_GROWTH_BASE", "main")
    return base


def test_a_renamed_file_keeps_its_baseline_entry(tmp_path, monkeypatch, capsys):
    base = _renamed_repo(tmp_path, monkeypatch)
    assert rc.moved_from(tmp_path) == {"tests/test_new.py": "tests/test_old.py"}
    argv = ["--root", str(tmp_path), "--baseline", str(base)]
    scan = lambda _r: {"tests/test_new.py": [1]}  # noqa: E731 - a one-line stand-in scan
    assert rc.ratchet_main("x", scan, _describe, argv) == 1    # the old entry is stale until --update moves it
    out = capsys.readouterr().out
    assert "test_old.py" in out and "test_new.py:1" not in out  # the renamed file's site is not new
    assert rc.ratchet_main("x", scan, _describe, [*argv, "--update"]) == 0
    assert json.loads(base.read_text()) == {"tests/test_new.py": 1}
    _git(tmp_path, "commit", "-qam", "rename")
    assert rc.ratchet_main("x", scan, _describe, argv) == 0    # not "added to the baseline" against the base
    more = lambda _r: {"tests/test_new.py": [1, 2]}  # noqa: E731 - a one-line stand-in scan
    assert rc.ratchet_main("x", more, _describe, argv) == 1    # a rename carries the count, not more


def test_test_only_code_follows_a_renamed_module(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _only_tree(tmp_path)
    base = tmp_path / "b.txt"
    base.write_text(only.HEADER + "dokimi/dokimi/m.py:1:helper\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-qb", "topic")
    _git(tmp_path, "mv", "dokimi/dokimi/m.py", "dokimi/dokimi/n.py")
    _write(tmp_path / "dokimi" / "tests" / "test_m.py", "from dokimi.n import helper\nhelper()\n")
    monkeypatch.setenv("DOKIMI_GROWTH_BASE", "main")
    argv = ["--root", str(tmp_path), "--baseline", str(base)]
    assert only.main([*argv, "--update"]) == 0
    assert base.read_text() == only.HEADER + "dokimi/dokimi/n.py:1:helper\n"
    assert only.main(argv) == 0


def test_a_finding_about_a_baseline_names_it_from_the_repository_root(tmp_path):
    assert rc.repo_path(SCRIPTS / "tree_walks_baseline.json") == f"{rc.PROJECT_DIR}/scripts/tree_walks_baseline.json"
    assert rc.repo_path(tmp_path / "b.json") == "b.json"  # outside the repository: its bare name


def test_the_report_counts_list_entries_apart_from_new_problems():
    data = _result({"test_cross_imports": 1})
    data["tree_walks"]["new"] = [{"path": f"dokimi/scripts/x{i}.json", "line": 0, "what": "w", "fix": "f",
                                  "baseline": "stale"} for i in range(4)]
    assert report.markdown(data, []).startswith(
        "**1 new problem: a test imports from another test; 4 entries of the lists of known old problems need "
        "--update.**")
    only_list = _result({})
    only_list["deep_parse"]["new"] = [{"path": "p", "line": 0, "what": "w", "fix": "f", "baseline": "raised"}]
    assert report.markdown(only_list, []).startswith(
        "**No new problems, but 1 entry of the lists of known old problems needs fixing.**")
    result = report.comment_result(data, [])
    assert result["listed"]["tree_walks"] == 4 and result["listed_all_stale"] is True


def test_raise_unlistable_makes_a_walk_raise_for_a_folder_it_cannot_list(tmp_path):
    import os

    from dokimi.files import raise_unlistable

    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("needs a POSIX user that a mode of 0 locks out")
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        with pytest.raises(PermissionError) as raised:
            list(os.walk(tmp_path, onerror=raise_unlistable))
        assert raised.value.filename == str(locked)
        assert [d for d, _, _ in os.walk(tmp_path)] == [str(tmp_path)]  # without it the folder is left out quietly
    finally:
        locked.chmod(0o755)
