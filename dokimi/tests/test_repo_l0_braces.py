# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo scan`` reads a ``{a,b}`` brace of a code span as alternatives and judges each on its own (#1482)."""

from __future__ import annotations

import tracemalloc
from functools import partial
from types import SimpleNamespace
from typing import cast

import pytest

from dokimi.repos.l0 import braces, node_files
from dokimi.repos.l0.core import Scan, ancestors, glob_regex
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.test_repo_l0_cases import _by_file, _scan, _verdicts

_LINES = ("### Layout\n\n- `gone.h` is a header.\n- `gone.{h,cpp}` is a header and its source.\n"
          "- `{lib,include}/gone.h` is a header.\n- `src/gone.h` is a header.\n"
          "- `src/gone.{h,cpp}` is a header and its source.\n- `src/a.{h,cpp}` is a header and its source.\n")


@pytest.mark.parametrize("files, a_cpp", [
    ({"src/a.h": "", "src/a.cpp": ""}, "ok"),
    ({"src/a.h": ""}, "fail"),
], ids=["both files", "src/a.cpp gone"])
def test_a_brace_with_a_comma_is_a_claim_whose_alternatives_are_each_judged(tmp_path, files, a_cpp):
    got = _verdicts(_scan(tmp_path, _LINES, files))
    assert {claim: status for (_, claim), status in got.items()} == {
        "gone.h": "unresolved", "gone.{h,cpp}": "unresolved", "{lib,include}/gone.h": "unresolved",
        "src/gone.h": "fail", "src/gone.{h,cpp}": "fail", "src/a.{h,cpp}": a_cpp}


def test_a_failed_alternative_is_named_and_outranks_an_unresolved_one(tmp_path):
    got = _by_file(_scan(tmp_path, "`src/a.{h,cpp}` `{lib,src}/a.h` `{lib,src}/a.{h,c}`\n", {"src/a.h": ""}))
    assert got[("AGENTS.md", "src/a.{h,cpp}")] == ("fail", "src/a.cpp: src/ exists but src/a.cpp does not")
    assert got[("AGENTS.md", "{lib,src}/a.h")][0] == "unresolved"  # src/a.h is there, lib/a.h is not
    assert got[("AGENTS.md", "{lib,src}/a.{h,c}")] == ("fail", "src/a.c: src/ exists but src/a.c does not")


def test_a_nested_brace_is_expanded_and_one_past_the_cap_is_a_glob(tmp_path):
    many = "src/{" + ",".join(f"f{i}" for i in range(17)) + "}.h"
    agents = f"`src/{{a.{{h,c}},b.h}}` `src/{{a,b}}.{{h,c}}` `{many}` `{{a,b}}.h`\n"
    got = _verdicts(_scan(tmp_path, agents, {"src/a.h": "", "src/a.c": "", "src/b.h": ""}))
    assert got[("path", "{a,b}.h")] == "ok_basename"  # a comma brace in the stem of a bare name
    assert got[("path", "src/{a.{h,c},b.h}")] == "ok"
    assert got[("path", "src/{a,b}.{h,c}")] == "fail"  # src/b.c is gone
    assert got[("path", many)] == "ok"  # past 16 alternatives: each brace reads as `*`


def test_sixteen_alternatives_are_each_judged(tmp_path):
    files = {f"src/{s}.{e}": "" for s in "abcd" for e in "hcip" if (s, e) != ("d", "p")}
    got = _verdicts(_scan(tmp_path, "`src/{a,b,c,d}.{h,c,i,p}`\n", files))
    assert got == {("path", "src/{a,b,c,d}.{h,c,i,p}"): "fail"}  # src/d.p is gone: the 16th alternative


def test_a_nested_brace_past_the_cap_is_one_star_in_the_glob(tmp_path):
    names = [f"{c}{s}" for c in "abcdefghi" for s in ("", "2")]
    nested = "src/{" + ",".join(f"{{{c},{c}2}}" for c in "abcdefghi") + "}.h"
    got = _verdicts(_scan(tmp_path, f"`{nested}`\n", {f"src/{n}.h": "" for n in names}))
    assert got[("path", nested)] == "ok"
    assert braces.starred("src/{a,{b,c}}/x.{h,c}") == "src/*/x.*"
    assert braces.starred("src/{a,b/x.h") == "src/{a,b/x.h"  # a brace with no partner is a plain character


def test_braces_inside_braces_are_alternatives_counted_once(tmp_path):
    names = "abcdefgh"
    siblings = "src/{{a,b},{c,d},{e,f},{g,h}}.h"
    assert sorted(braces.expand(siblings) or []) == [f"src/{c}.h" for c in names]
    assert braces.expand("src/{a.{h,c},b.{h,c},c.{h,c}}") == [f"src/{c}.{e}" for c in "abc" for e in "hc"]
    assert braces.expand("src/{a,{run}}/x.h") == ["src/a/x.h", "src/{run}/x.h"]
    agents = "`{src,{lib,include}}/a.h` `{a,{b,c}}.h` `src/{{a,b},{c,d},{e,f},{g,h}}.h`\n"
    got = _verdicts(_scan(tmp_path, agents, {f"src/{c}.h": "" for c in names} | {"lib/a.h": "", "include/a.h": ""}))
    assert got == {("path", "{src,{lib,include}}/a.h"): "ok", ("path", "{a,{b,c}}.h"): "ok_basename", ("path", siblings): "ok"}


@pytest.mark.parametrize("span", [
    "{" * 40 + "a,b" + "}" * 40,
    "x/{" + ",".join(["{a,b}"] * 9) + "}",
    "{a,b,c,d}{e,f,g,h}{i,j}",
], ids=["nested too deep", "branches with 18 alternatives in all", "braces that multiply to 32"])
def test_a_span_past_the_cap_or_the_depth_has_no_alternatives(span):
    assert braces.expand(span) is None


def test_a_span_past_the_cap_builds_no_string_of_its_alternatives():
    span = "a" * 32768 + "{" + ",".join(["b"] * 32768) + "}"
    tracemalloc.start()
    try:
        assert braces.expand(span) is None
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 20_000_000  # the 32768 strings of 32 KiB would be 1 GiB


def test_an_alternative_that_starts_with_a_hyphen_is_judged_as_a_path(tmp_path):
    got = _verdicts(_scan(tmp_path, "`{a,-missing}.h` `./{a,-missing}.h`\n", {"a.h": ""}))
    assert got == {("path", "{a,-missing}.h"): "unresolved", ("path", "./{a,-missing}.h"): "unresolved"}


def test_a_pytest_node_is_checked_in_every_file_a_brace_names(tmp_path):
    cmd = "```bash\npytest tests/{test_a,test_b}.py::test_x\npytest tests/{test_a,test_b}.py::test_y\n```\n"
    files = {"tests/test_a.py": "def test_x(): pass\ndef test_y(): pass\n", "tests/test_b.py": "def test_y(): pass\n"}
    got = _by_file(_scan(tmp_path, cmd, files))
    assert got[("AGENTS.md", "tests/{test_a,test_b}.py::test_x")] == ("fail", "not defined in tests/test_b.py")
    assert got[("AGENTS.md", "tests/{test_a,test_b}.py::test_y")] == ("ok", "defined in tests/test_a.py, tests/test_b.py")


def test_a_pytest_node_of_a_brace_with_no_file_found_is_not_judged_in_any_file(tmp_path):
    cmd = "```bash\npytest tests/{test_c,test_d}.py::test_x\n```\n"
    got = _by_file(_scan(tmp_path, cmd, {"tests/test_a.py": "def test_x(): pass\n"}))
    assert ("AGENTS.md", "tests/{test_c,test_d}.py::test_x") not in got
    assert got[("AGENTS.md", "tests/{test_c,test_d}.py")][0] == "fail"


@pytest.mark.parametrize("cmd", ["pytest {test_a,tests/test_b}.py::test_x", "pytest {tests/test_b,test_a}.py::test_x"])
def test_a_pytest_node_is_checked_in_a_file_found_beside_one_found_by_its_name(tmp_path, cmd):
    files = {"tests/test_a.py": "def test_x(): pass\n", "tests/test_b.py": "def test_y(): pass\n"}
    got = _by_file(_scan(tmp_path, f"```bash\n{cmd}\n```\n", files))
    assert got[("AGENTS.md", cmd.split()[1])] == ("fail", "not defined in tests/test_b.py")


@pytest.mark.parametrize("cmd", ["pytest tests/{test_a,test_b}.py::TestApi::test_x", "pytest tests/test_b.py::TestApi::test_x"])
def test_a_class_qualified_pytest_node_is_read_in_the_body_of_its_class(tmp_path, cmd):
    files = {"tests/test_a.py": "class TestApi:\n    def test_x(self): pass\n",
             "tests/test_b.py": "class TestApi:\n    def test_y(self): pass\n\n\nclass TestOther:\n    def test_x(self): pass\n"}
    got = _by_file(_scan(tmp_path, f"```bash\n{cmd}\n```\n", files))
    assert got[("AGENTS.md", cmd.split()[1])] == ("fail", "not defined in tests/test_b.py")


def test_a_pytest_node_missing_from_a_class_with_base_classes_is_unresolved_and_a_nested_one_is_found(tmp_path):
    cmd = "```bash\npytest tests/{test_a,test_b}.py::TestApi::test_x\npytest tests/test_a.py::TestApi::Inner::test_z\n```\n"
    files = {"tests/test_a.py": "class TestApi:\n    def test_x(self): pass\n\n    class Inner:\n        def test_z(self): pass\n",
             "tests/test_b.py": "class TestApi(Base):\n    def test_y(self): pass\n"}
    got = _by_file(_scan(tmp_path, cmd, files))
    status, why = got[("AGENTS.md", "tests/{test_a,test_b}.py::TestApi::test_x")]
    assert (status, "tests/test_b.py" in why) == ("unresolved", True)
    assert got[("AGENTS.md", "tests/test_a.py::TestApi::Inner::test_z")] == ("ok", "defined in tests/test_a.py")


def test_a_pytest_node_below_a_function_is_not_defined(tmp_path):
    cmd = "```bash\npytest tests/test_a.py::test_x::test_y\n```\n"
    got = _by_file(_scan(tmp_path, cmd, {"tests/test_a.py": "def test_x(): pass\n"}))
    assert got[("AGENTS.md", "tests/test_a.py::test_x::test_y")] == ("fail", "not defined in tests/test_a.py")


def test_a_class_scope_is_read_as_python_does_not_by_indentation(tmp_path):
    cmd = "```bash\npytest tests/{test_a,test_b}.py::TestApi::test_x\n```\n"
    files = {"tests/test_a.py": "class TestApi:\n    def test_w(self): pass\n# a comment at column zero\n    def test_x(self): pass\n",
             "tests/test_b.py": "class TestApi:\n    def test_x(self): pass\n"}
    assert _by_file(_scan(tmp_path, cmd, files))[("AGENTS.md", "tests/{test_a,test_b}.py::TestApi::test_x")][0] == "ok"
    helper = {"tests/test_a.py": "class TestApi:\n    def helper(self):\n        def test_x(): pass\n", "tests/test_b.py": files["tests/test_b.py"]}
    assert _by_file(_scan(tmp_path, cmd, helper))[("AGENTS.md", "tests/{test_a,test_b}.py::TestApi::test_x")] == ("fail", "not defined in tests/test_a.py")


def test_a_pytest_node_defined_under_an_if_or_a_try_of_the_module_is_found(tmp_path):
    src = "import sys\nif sys.platform:\n    def test_x(): pass\ntry:\n    pass\nexcept OSError:\n    def test_y(): pass\n"
    cmd = "```bash\npytest tests/test_a.py::test_x\npytest tests/test_a.py::test_y\npytest tests/test_a.py::test_z\n```\n"
    got = _by_file(_scan(tmp_path, cmd, {"tests/test_a.py": src}))
    assert [got[("AGENTS.md", f"tests/test_a.py::test_{n}")][0] for n in "xyz"] == ["ok", "ok", "fail"]


def test_a_pytest_node_is_unresolved_in_a_file_that_does_not_parse(tmp_path):
    got = _by_file(_scan(tmp_path, "```bash\npytest tests/test_a.py::test_x\n```\n", {"tests/test_a.py": "def test_x(:\n"}))
    assert got[("AGENTS.md", "tests/test_a.py::test_x")][0] == "unresolved"


def test_a_pytest_node_is_read_in_a_file_that_starts_with_a_byte_order_mark(tmp_path):
    cmd = "```bash\npytest tests/test_a.py::test_x\npytest tests/test_a.py::test_z\n```\n"
    got = _by_file(_scan(tmp_path, cmd, {"tests/test_a.py": "\ufeffimport os\n\n\ndef test_x(): pass\n"}))
    assert [got[("AGENTS.md", f"tests/test_a.py::test_{n}")][0] for n in "xz"] == ["ok", "fail"]


def test_a_bare_file_name_counts_every_file_of_that_name_and_a_node_must_be_defined_in_each(tmp_path):
    cmd = "pytest {test_a,tests/test_b}.py::test_x"
    files = {"pkg1/test_a.py": "def test_x(): pass\n", "pkg2/test_a.py": "def test_y(): pass\n", "tests/test_b.py": "def test_x(): pass\n"}
    got = _by_file(_scan(tmp_path, f"```bash\n{cmd}\n```\n", files))
    assert got[("AGENTS.md", cmd.split()[1])] == ("fail", "not defined in pkg2/test_a.py")


def test_a_pytest_node_is_checked_in_a_file_found_by_its_bare_name_beside_a_path(tmp_path):
    cmd = "pytest {test_a,tests/test_b}.py::test_x"
    files = {"tests/test_a.py": "def test_y(): pass\n", "tests/test_b.py": "def test_x(): pass\n"}
    got = _by_file(_scan(tmp_path, f"```bash\n{cmd}\n```\n", files))
    assert got[("AGENTS.md", cmd.split()[1])] == ("fail", "not defined in tests/test_a.py")


@pytest.mark.parametrize("cmd", ["pytest {test_a,tests/test_b}.py::test_x", "pytest {tests/test_b,test_a}.py::test_x"])
def test_a_pytest_node_is_checked_in_a_file_found_below_a_directory_the_text_does_not_name(tmp_path, cmd):
    files = {"test_a.py": "def test_x(): pass\n", "pkg/tests/test_b.py": "def test_y(): pass\n"}
    got = _by_file(_scan(tmp_path, f"```bash\n{cmd}\n```\n", files))
    assert got[("AGENTS.md", cmd.split()[1])] == ("fail", "not defined in pkg/tests/test_b.py")


@pytest.mark.parametrize(("span", "files", "status"), [
    ("{a.{h,c},b.h}", {"a.h": "", "a.c": ""}, "unresolved"),
    ("{{a,b}.h,c.h}", {"a.h": "", "b.h": ""}, "unresolved"),
    ("{a.{h,c},b.h}", {"a.h": "", "a.c": "", "b.h": ""}, "ok"),
], ids=["inner brace, one missing", "outer brace of filenames", "all present"])
def test_a_nested_brace_of_complete_filenames_is_judged_per_alternative(tmp_path, span, files, status):
    assert _verdicts(_scan(tmp_path, f"`{span}` is a list.\n", files))[("path", span)] == status


def test_a_nested_brace_that_expands_to_no_path_makes_no_claim(tmp_path):
    assert ("path", "{a.{h,c},b}") not in _verdicts(_scan(tmp_path, "`{a.{h,c},b}`\n", {"a.h": ""}))


def test_a_nested_brace_of_filenames_past_the_cap_is_a_path_claim_read_as_a_glob(tmp_path):
    span = "{" + ",".join(f"{c}.{{h,c}}" for c in "abcdefghi") + "}"
    files = {f"{c}.{e}": "" for c in "abcdefghi" for e in "hc"}
    assert braces.expand(span) is None
    assert _verdicts(_scan(tmp_path, f"`{span}`\n", files))[("path", span)] == "ok"
    for bad in ("{" + ",".join(f"{c}.{{h,c}}" for c in "abcdefghi") + ",zzz}",
                "{" + ",".join(f"{c}.{{h,zzz}}" for c in "abcdefghi") + "}",
                "{" + ",".join(f"{c}.{{h,c}}" for c in "abcdefghi") + ",x/y.h}"):
        assert ("path", bad) not in _verdicts(_scan(tmp_path, f"`{bad}`\n", files))
    assert braces.pathlike("{a.{h,c}," * 8 + "b.h" + "}" * 8) is True  # 17 alternatives, nested 8 deep
    assert braces.pathlike(("{" + "a.{h,c}," * 9) * 40 + "b.h" + "}" * 40) is False  # nested deeper than a brace expansion is read


def test_a_pytest_node_is_checked_in_every_file_a_wildcard_alternative_matches(tmp_path):
    cmd = "```bash\npytest tests/{test_a*,test_b}.py::test_x\n```\n"
    files = {"tests/test_a1.py": "def test_y(): pass\n", "tests/test_b.py": "def test_x(): pass\n"}
    got = _by_file(_scan(tmp_path, cmd, files))
    assert got[("AGENTS.md", "tests/{test_a*,test_b}.py::test_x")] == ("fail", "not defined in tests/test_a1.py")
    files["tests/test_a1.py"] = "def test_x(): pass\n"
    got = _by_file(_scan(tmp_path, cmd, files))
    assert got[("AGENTS.md", "tests/{test_a*,test_b}.py::test_x")] == ("ok", "defined in tests/test_b.py, tests/test_a1.py")


def test_a_pytest_node_past_the_cap_is_checked_in_every_file_the_starred_path_matches(tmp_path):
    names = [f"test_{c}" for c in "abcdefghijklmnopq"]
    sel = "tests/{" + ",".join(names) + "}.py::test_x"
    files = {f"tests/{n}.py": "def test_x(): pass\n" for n in names}
    assert braces.expand(sel) is None
    assert _by_file(_scan(tmp_path, f"```bash\npytest {sel}\n```\n", files))[("AGENTS.md", sel)][0] == "ok"
    files["tests/test_a.py"] = "def test_y(): pass\n"
    assert _by_file(_scan(tmp_path, f"```bash\npytest {sel}\n```\n", files))[("AGENTS.md", sel)] == ("fail", "not defined in tests/test_a.py")


def test_a_pytest_node_is_checked_in_every_file_a_placeholder_alternative_matches(tmp_path):
    sel = "tests/{test_a,{name}}.py::test_x"
    files = {"tests/test_a.py": "def test_x(): pass\n", "tests/test_b.py": "def test_y(): pass\n"}
    got = _by_file(_scan(tmp_path, f"```bash\npytest {sel}\n```\n", files))
    assert got[("AGENTS.md", sel)] == ("fail", "not defined in tests/test_b.py")


@pytest.mark.parametrize(("files", "found"), [
    ({"pkg/tests/test_a1.py"}, ["pkg/tests/test_a1.py"]),
    ({"tests/test_a1.py", "pkg/tests/test_a2.py"}, ["tests/test_a1.py"]),
    ({"tests/test_b.py"}, []),
], ids=["below a directory the text does not name", "at the directory first", "no file of the tree"])
def test_the_files_of_a_wildcard_alternative_are_those_of_the_first_directory_that_has_one(files, found):
    scan = cast("Scan", SimpleNamespace(file_set=files, cd_dirs=None, by_name={}))
    hits = node_files.node_files(scan, "AGENTS.md", ["tests/test_a*.py"], [("ok", "glob tests/test_a*.py -> e.g. x")], ancestors, glob_regex)
    assert hits == found


def test_a_closing_brace_with_no_opening_one_is_a_plain_character():
    assert braces.pathlike("a}") is False
    assert braces.starred("a}b") == "a}b"
    assert braces.expand("src/a}.{h,c}") == ["src/a}.h", "src/a}.c"]


def test_a_pytest_node_with_a_shell_expansion_makes_no_node_claim(tmp_path):
    got = _by_file(_scan(tmp_path, "```bash\npytest tests/test_a.py::test_$i\n```\n", {"tests/test_a.py": "def test_x(): pass\n"}))
    assert [k for k in got if k[1].endswith("test_$i")] == []


def test_expanding_a_span_of_many_braces_after_a_long_prefix_grows_linearly():
    ratio, result = growth(lambda k: partial(braces.expand, ("x" * 50 + "{b}") * k), 1000)
    assert ratio < GROWTH_LIMIT  # a prefix copied at each group is quadratic: 90 to 200 on a copy of the previous head
    assert result is None


def test_a_brace_of_complete_filenames_is_judged_per_alternative(tmp_path):
    got = _verdicts(_scan(tmp_path, "`{a.h,b.h}` `{a.h,c.h}` `{a.h}` `{a,b.h}`\n", {"src/a.h": "", "src/c.h": ""}))
    assert got[("path", "{a.h,b.h}")] == "unresolved"
    assert got[("path", "{a.h,c.h}")] == "ok_basename"
    assert ("path", "{a,b.h}") not in got


def test_a_brace_of_missing_configuration_paths_is_a_fail_like_each_path_alone(tmp_path):
    got = _verdicts(_scan(tmp_path, "`config/app.yaml` `settings/app.yaml` `{config,settings}/app.yaml`\n", {"src/a.c": ""}))
    assert got == {("path", "config/app.yaml"): "fail", ("path", "settings/app.yaml"): "fail",
                   ("path", "{config,settings}/app.yaml"): "fail"}


def test_a_brace_of_missing_configuration_paths_in_a_command_is_not_failed_by_the_prose_rule(tmp_path):
    cmd = "```bash\npytest conf/{a,b}.yaml\n```\n"
    got = _verdicts(_scan(tmp_path, cmd, {"tests/test_a.py": "def test_x(): pass\n"}))
    assert got[("pytest_path", "conf/{a,b}.yaml")] == "unresolved"


def test_judge_makes_no_verdict_when_an_alternative_is_no_path_claim_and_names_an_unexplained_one():
    assert braces.judge(["a", "b"], lambda a: None if a == "b" else ("unresolved", "x")) is None
    unresolved = {"a": ("unresolved", "why a"), "b": ("unresolved", "why b"), "c": ("ok", "c")}
    assert braces.judge(["a", "b", "c"], unresolved.get) == ("unresolved", "a: why a")
    assert braces.judge(["a", "b", "c"], unresolved.get, lambda _s, why: frozenset("x") if why == "why a" else frozenset()) == ("unresolved", "b: why b")


def test_judge_marks_the_reason_of_a_claim_that_two_different_explanations_share():
    verdicts = {"a": ("unresolved", "why a"), "b": ("unresolved", "why b"), "c": ("ok", "c")}
    assert braces.judge(["a", "b", "c"], verdicts.get, lambda _s, why: frozenset(why[-1])) == ("unresolved", f"a: why a; {braces.MIXED}")
    assert braces.judge(["a", "b", "c"], verdicts.get, lambda _s, _w: frozenset("x")) == ("unresolved", "a: why a")
    assert braces.judge(["a", "b", "c"], verdicts.get, lambda _s, why: frozenset("x") if why == "why a" else frozenset()) == ("unresolved", "b: why b")


def test_judge_names_the_alternative_that_holds_only_the_explanations_all_share():
    verdicts = {"a": ("unresolved", "why a"), "b": ("unresolved", "why b")}
    both = {"why a": frozenset("xy"), "why b": frozenset("y")}
    assert braces.judge(["a", "b"], verdicts.get, lambda _s, why: both[why]) == ("unresolved", "b: why b")
    assert braces.judge(["b", "a"], verdicts.get, lambda _s, why: both[why]) == ("unresolved", "b: why b")
    apart = {"why a": frozenset("xy"), "why b": frozenset("z")}
    assert braces.judge(["a", "b"], verdicts.get, lambda _s, why: apart[why]) == ("unresolved", f"b: why b; {braces.MIXED}")


def test_a_wildcard_alternative_that_matches_nothing_beside_one_that_matches_is_unresolved(tmp_path):
    agents = "- CI: `.github/workflows/*.{yml,yaml}`\n- Sources: `src/*.{c,h}`\n- Entry points: `src/{a,gone}.c`\n"
    files = {".github/workflows/ci.yml": "", ".github/workflows/lint.yml": "", "src/a.c": "", "src/b.c": ""}
    got = _by_file(_scan(tmp_path, agents, files))
    status, why = got[("AGENTS.md", ".github/workflows/*.{yml,yaml}")]
    assert status == "unresolved"
    assert ".github/workflows/*.yaml: .github/workflows/ exists but nothing in it matches *.yaml" in why
    assert ".github/workflows/*.yml: glob .github/workflows/*.yml -> e.g. .github/workflows/" in why
    assert got[("AGENTS.md", "src/*.{c,h}")][0] == "unresolved"
    assert got[("AGENTS.md", "src/{a,gone}.c")] == ("fail", "src/gone.c: src/ exists but src/gone.c does not")


def test_a_brace_of_wildcards_that_all_match_nothing_or_with_a_missing_literal_stays_a_fail(tmp_path):
    agents = "`src/*.{zzz,yyy}` `src/{*.c,gone.c}`\n"
    got = _verdicts(_scan(tmp_path, agents, {"src/a.c": ""}))
    assert got[("path", "src/*.{zzz,yyy}")] == "fail"
    assert got[("path", "src/{*.c,gone.c}")] == "fail"  # the literal alternative is a missing file


def test_an_unresolved_alternative_does_not_keep_an_empty_wildcard_a_fail(tmp_path):
    agents = "`src/*.{c,h,o}` `src/{*.c,missing/*.h}`\n"
    got = _verdicts(_scan(tmp_path, agents, {"src/a.c": "", ".gitignore": "*.o\n"}))
    assert got[("path", "src/*.{c,h,o}")] == "unresolved"  # *.o is ignored, *.h matches nothing
    assert got[("path", "src/{*.c,missing/*.h}")] == "unresolved"  # a wildcard in a directory the tree lacks


def test_combine_reads_an_empty_wildcard_beside_an_ok_alternative_as_unresolved_and_nothing_else_so():
    empty = ("src/*.h", "fail", "src/ exists but nothing in it matches *.h")
    found = ("src/*.c", "ok", "glob src/*.c -> e.g. src/a.c")
    assert braces.combine([found, empty]) == ("unresolved", "src/*.c: glob src/*.c -> e.g. src/a.c; src/*.h: src/ exists but nothing in it matches *.h")
    assert braces.combine([empty, ("src/*.i", "ok_suffix", "below x")])[0] == "unresolved"
    assert braces.combine([found, empty, ("src/*.o", "unresolved", "ignored")])[0] == "unresolved"
    assert braces.combine([found, ("src/*.o", "unresolved", "ignored")]) == ("unresolved", "src/*.o: ignored")  # no failure: the alternative alone
    assert braces.combine([empty, empty])[0] == "fail"
    assert braces.combine([found, empty, ("src/gone.c", "fail", "src/ exists but src/gone.c does not")])[0] == "fail"
    assert braces.combine([found, ("src/m*/x.h", "fail", "src/ exists but src/m*/x.h does not")])[0] == "fail"
    assert braces.combine([found, ("src/gone.h", "fail", "src/ exists but nothing in it matches gone.h")])[0] == "fail"  # no wildcard


def test_a_brace_without_a_comma_stays_a_template_and_a_comma_outside_a_brace_is_no_path(tmp_path):
    got = _verdicts(_scan(tmp_path, "`{run}/x.json` `a,b/c` `{a,b/c` `x,y.h` `x.{h,foo}`\n", {"out/x.json": ""}))
    assert got == {("path", "{run}/x.json"): "ok"}
