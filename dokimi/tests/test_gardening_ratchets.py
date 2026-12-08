# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The per-file ratchets in scripts/ (tree walks, deep parse, suppression reasons, test cross-imports,
test-only code): what each one flags, and that a baseline only shrinks."""

from __future__ import annotations

import importlib.util
import json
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


def _scan_two(_root: Path) -> dict[str, list[int]]:
    return {"a.py": [1, 2], "b.py": [1]}


def test_update_never_adds_a_file_missing_from_the_baseline(tmp_path):
    base = tmp_path / "b.json"
    base.write_text(json.dumps({"a.py": 5}))
    assert rc.ratchet_main("x", _scan_two, lambda *a: None, ["--root", str(tmp_path), "--baseline", str(base),
                                                               "--update"]) == 0
    assert json.loads(base.read_text()) == {"a.py": 2}
    assert rc.ratchet_main("x", _scan_two, lambda *a: None, ["--root", str(tmp_path), "--baseline", str(base)]) == 1


def test_init_writes_current_counts_and_refuses_an_existing_baseline(tmp_path):
    base = tmp_path / "b.json"
    assert rc.ratchet_main("x", _scan_two, lambda *a: None, ["--baseline", str(base), "--init"]) == 0
    assert json.loads(base.read_text()) == {"a.py": 2, "b.py": 1}
    with pytest.raises(SystemExit):
        rc.ratchet_main("x", _scan_two, lambda *a: None, ["--baseline", str(base), "--init"])


def test_update_without_a_baseline_refuses(tmp_path):
    with pytest.raises(SystemExit):
        rc.ratchet_main("x", _scan_two, lambda *a: None, ["--baseline", str(tmp_path / "none.json"), "--update"])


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
    assert rc.ratchet_main("x", _scan_two, lambda *a: None, ["--baseline", str(base)]) == 1
    assert "b.py: added to the baseline at 1" in capsys.readouterr().out
    base.write_text(json.dumps({"a.py": 2}))
    assert rc.ratchet_main("x", _scan_two, lambda *a: None, ["--baseline", str(base)]) == 1  # b.py over 0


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
])
def test_deep_parse_sites(tmp_path, src, expected):
    assert deep.sites(_write(tmp_path / "m.py", src)) == expected


def test_deep_parse_remedy_names_only_helpers_that_exist(capsys):
    from dokimi import files

    deep.report("dokimi/x.py", [3], 1, 0)
    out = capsys.readouterr().out
    for name in ("read_json_input",):
        assert f"dokimi.files.{name}" in out and hasattr(files, name)
    assert "parse_json_text" not in out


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
    assert rc.ratchet_main("x", lambda _r: {}, lambda *a: None, ["--baseline", str(base)]) == 1
    assert "deletes it" in capsys.readouterr().out


def test_a_symlinked_baseline_is_refused(tmp_path, capsys):
    real = tmp_path / "elsewhere" / "b.json"
    _write(real, "{}\n")
    link = tmp_path / "b.json"
    link.symlink_to(real)
    assert rc.ratchet_main("x", lambda _r: {}, lambda *a: None, ["--baseline", str(link)]) == 1
    assert "symlink" in capsys.readouterr().out


def test_the_base_ref_is_the_one_ci_local_resolves(monkeypatch):
    # ci_local.py passes --remote/--base to every step as DOKIMI_GROWTH_BASE
    monkeypatch.setenv("DOKIMI_GROWTH_BASE", "upstream/main")
    assert rc.base_ref() == "upstream/main"
