# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A backticked dotted name whose first segment is a package or module of the tree (#1922) or a declared dependency (#1923)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.repos.l0 import doc_files, dotted_names
from dokimi.repos.l0.config import NOT_FOUND, apply_config, parse_config
from dokimi.repos.l0.core import Scan
from dokimi.repos.source import WorkTree
from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
BASE = {
    MANIFEST: "schema: repo_manifest.v1\nid: dotted-repro\nsource: {url: https://github.com/example/dotted-repro}\n"
              'guidance:\n  globs: ["**/AGENTS.md"]\n',
    ".dokimi/scan.toml": 'identifiers = "fail"\n',
}
CODE = "def is_patched():\n    return False\n"
RENAMED = CODE.replace("is_patched", "is_patched_v2")


def _scan(tmp_path: Path, capsys, files: dict[str, str], agents: str, *extra: str) -> tuple[int, list[dict]]:
    code, data = _report(tmp_path, capsys, files, agents, *extra)
    return code, [c for c in data["claims"] if c["kind"] == "identifier"]


def _report(tmp_path: Path, capsys, files: dict[str, str], agents: str, *extra: str) -> tuple[int, dict]:
    for rel, text in {**BASE, **files, "AGENTS.md": agents}.items():
        path = tmp_path / "repo" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(tmp_path / "repo"), "--manifest", MANIFEST, "--json", *extra])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _verdicts(tmp_path, capsys, files, agents, *extra):
    return [(c["line"], c["claim"], c["status"]) for c in _scan(tmp_path, capsys, files, agents, *extra)[1]]


@pytest.mark.parametrize(("code", "status"), [(CODE, "ok"), (RENAMED, "fail")], ids=["defined", "renamed"])
def test_a_dotted_name_of_a_package_of_the_tree_is_checked_as_its_last_segment(tmp_path, capsys, code, status):
    agents = "- `pkg.is_patched` reports it.\n- `pkg.is_patched()` reports it.\n"
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": code}, agents) == [
        (1, "pkg.is_patched", status), (2, "pkg.is_patched", status)]


def test_a_renamed_dotted_name_exits_as_a_renamed_bare_name_does(tmp_path, capsys):
    files = {"pkg/__init__.py": RENAMED}
    dotted, _ = _scan(tmp_path / "a", capsys, files, "- `pkg.is_patched` reports it.\n", "--fail-on", "fail")
    bare, _ = _scan(tmp_path / "b", capsys, files, "- `is_patched` reports it.\n", "--fail-on", "fail")
    assert dotted == bare != 0


@pytest.mark.parametrize("module", ["pkg/sub.py", "pkg/sub/__init__.py"])
def test_a_module_of_the_package_is_resolved_and_the_name_in_it_checked(tmp_path, capsys, module):
    files = {"pkg/__init__.py": "", module: CODE}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.sub.is_patched` and `pkg.sub.gone_name` differ.\n") == [
        (1, "pkg.sub.is_patched", "ok"), (1, "pkg.sub.gone_name", "fail")]


def test_a_module_part_the_tree_lacks_fails_with_both_paths_tried(tmp_path, capsys):
    files = {"pkg/__init__.py": "", "other.py": CODE}
    _, claims = _scan(tmp_path, capsys, files, "- `pkg.gone.is_patched` reports it.\n")
    assert [(c["status"], c["why"]) for c in claims] == [("fail", "pkg/gone.py or pkg/gone/__init__.py not in the tree")]


def test_a_name_the_package_file_defines_is_an_attribute_not_a_module(tmp_path, capsys):
    files = {"pkg/__init__.py": "class Klass:\n    def method(self):\n        pass\n"}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.Klass.method` and `pkg.Klass.gone_method` differ.\n") == [
        (1, "pkg.Klass.method", "ok"), (1, "pkg.Klass.gone_method", "fail")]


@pytest.mark.parametrize("module", ["pkg/sub.py", "pkg/sub/__init__.py"])
def test_a_dotted_name_the_tree_holds_whole_as_a_module_is_ok(tmp_path, capsys, module):
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": "", module: ""}, "- `pkg.sub` is the module.\n") == [
        (1, "pkg.sub", "ok")]


def test_a_top_level_module_is_a_head(tmp_path, capsys):
    files = {"mod.py": CODE}
    assert _verdicts(tmp_path, capsys, files, "- `mod.is_patched()` and `mod.gone_name` differ.\n") == [
        (1, "mod.is_patched", "ok"), (1, "mod.gone_name", "fail")]


def test_an_all_caps_last_segment_is_unresolved(tmp_path, capsys):
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": ""}, "- `pkg.SOME_SETTING` is read.\n") == [
        (1, "pkg.SOME_SETTING", "unresolved")]


@pytest.mark.parametrize("span", ["github.head_ref", "os.path.join", "pkg-x.y", "pkg..x", "pkg.", ".pkg", "pkg.is-patched",
                                  "pkg.f(x).g", "pkg.1x"])
def test_a_span_that_is_not_a_dotted_name_of_a_package_of_the_tree_gives_no_claim(tmp_path, capsys, span):
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": RENAMED}, f"- `{span}` reports it.\n") == []


def test_a_plain_word_that_names_a_package_still_gives_no_claim(tmp_path, capsys):
    assert _verdicts(tmp_path, capsys, {"pkg/__init__.py": RENAMED}, "- `pkg` is the package.\n") == []


NUMPY = {"pyproject.toml": '[project]\nname = "mine"\ndependencies = ["numpy>=1"]\n'}
TREE = {"pkg/__init__.py": CODE, "pkg/sub.py": "", "mod.py": CODE, "mod/sub.py": "", **NUMPY}


def _checked(tmp_path, span: str) -> tuple[bool, list[tuple[str, str]]]:
    for rel, text in TREE.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    return dotted_names.check(scan, "AGENTS.md", 1, span, f"- `{span}`"), [(c.claim, c.status) for c in scan.claims]


@pytest.mark.parametrize("span", ["pkg", "pkg.", "pkg..x", "pkg-x.y", ".pkg", "pkg.1x", "github.head_ref", "os.path.join", "numpy"])
def test_check_leaves_a_span_that_is_no_dotted_name_of_a_known_head_unclaimed(tmp_path, span):
    assert _checked(tmp_path, span) == (False, [])


@pytest.mark.parametrize(("span", "claim"), [
    ("pkg.is_patched()", ("pkg.is_patched", "ok")),
    ("pkg.sub", ("pkg.sub", "ok")),
    ("pkg.gone.is_patched", ("pkg.gone.is_patched", "fail")),
    ("mod.gone.is_patched", ("mod.gone.is_patched", "fail")),
    ("mod.sub", ("mod.sub", "fail")),
    ("numpy.random.default_rng", ("numpy.random.default_rng", "unresolved")),
], ids=["last-segment", "whole-module", "module-part-lacked", "attribute-the-module-lacks", "dir-of-a-module-is-no-package", "dependency"])
def test_check_claims_a_dotted_name_of_a_known_head(tmp_path, span, claim):
    assert _checked(tmp_path, span) == (True, [claim])


def test_a_missing_segment_after_a_module_is_judged_as_a_name_not_as_a_missing_file_of_a_package(tmp_path):
    for rel, text in TREE.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    scan = Scan(WorkTree(tmp_path), frozenset())
    assert dotted_names.check(scan, "AGENTS.md", 1, "mod.gone.x", "- `mod.gone.x`")
    assert [c.why for c in scan.claims] == ["`x` not found in tracked non-doc files"]


def test_a_name_that_is_a_path_stays_a_path(tmp_path, capsys):
    _, claims = _scan(tmp_path, capsys, {"pkg/__init__.py": RENAMED, "pkg.py": ""}, "- `pkg.py` is a file.\n")
    assert claims == []


SPANS = "- `numpy.random.default_rng` and `numpy.random.default_rng(1)` draw.\n- `os.path.join` and `github.head_ref` are not.\n"


def test_a_dotted_name_that_starts_with_a_declared_dependency_is_unresolved_and_names_it(tmp_path, capsys):
    _, claims = _scan(tmp_path, capsys, NUMPY, SPANS)
    assert [(c["claim"], c["status"], c["dependency"]["name"]) for c in claims] == [
        ("numpy.random.default_rng", "unresolved", "numpy"), ("numpy.random.default_rng", "unresolved", "numpy")]
    assert claims[0]["why"].endswith("numpy is a dependency declared in pyproject.toml ([project].dependencies), so this is likely a name in that package")


def test_dependencies_ignore_settles_a_dotted_name_of_a_dependency(tmp_path, capsys):
    files = {**NUMPY, ".dokimi/scan.toml": 'identifiers = "fail"\ndependencies = "ignore"\n'}
    assert _verdicts(tmp_path, capsys, files, SPANS) == [(1, "numpy.random.default_rng", "unresolved_ignored")] * 2


def test_the_settings_hint_counts_a_dotted_name_of_a_dependency_while_the_setting_is_off(tmp_path, capsys):
    _, data = _report(tmp_path, capsys, NUMPY, SPANS)
    assert data["scan_config"]["dependencies_open"] == 2


@pytest.mark.parametrize("files", [{}, {"pyproject.toml": '[project]\nname = "mine"\ndependencies = ["scipy"]\n'},
                                   {"pyproject.toml": '[project]\nname = "numpy"\ndependencies = ["scipy"]\n'}],
                         ids=["no-pyproject", "undeclared", "own-name"])
def test_a_dotted_name_of_a_project_that_is_not_declared_gives_no_claim(tmp_path, capsys, files):
    assert _verdicts(tmp_path, capsys, files, SPANS) == []


@pytest.mark.parametrize("tree", [{"numpy/__init__.py": RENAMED}, {"numpy.py": RENAMED}], ids=["package", "module"])
def test_a_tree_package_of_a_dependency_name_is_judged_as_the_tree_has_it(tmp_path, capsys, tree):
    files = {**NUMPY, **tree}
    assert _verdicts(tmp_path, capsys, files, "- `numpy.is_patched` reports it.\n") == [(1, "numpy.is_patched", "fail")]


@pytest.mark.parametrize(("span", "status"), [("pkg.gone.is_patched", "fail"), ("numpy.random.default_rng", "unresolved")])
def test_a_file_named_as_a_dotted_name_does_not_settle_it(tmp_path, capsys, span, status):
    files = {**NUMPY, "pkg/__init__.py": "", f"examples/{span}.json": "{}\n"}
    assert _verdicts(tmp_path, capsys, files, f"- `{span}` reports it.\n") == [(1, span, status)]


def test_a_renamed_dotted_name_fails_under_the_default_identifier_setting_and_a_bare_one_does_not(tmp_path, capsys):
    files = {"pkg/__init__.py": RENAMED, ".dokimi/scan.toml": ""}
    code, data = _report(tmp_path, capsys, files, "- `pkg.is_patched` and `is_patched` differ.\n", "--fail-on", "fail")
    assert [(c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "identifier"] == [
        ("pkg.is_patched", "fail"), ("is_patched", "unresolved_identifier")]
    assert code != 0 and data["scan_config"]["identifiers_demoted"] == 1


def test_a_dotted_name_with_a_non_ascii_segment_is_a_claim(tmp_path, capsys):
    files = {"pkg/__init__.py": "def café_name_v2():\n    pass\n"}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.café_name` and `pkg.café_name_v2` differ.\n") == [
        (1, "pkg.café_name", "fail"), (1, "pkg.café_name_v2", "ok")]


COMBINED = "cafe\u0301_name"
RENAMED_MARK = "cafe\u0301_other"


@pytest.mark.parametrize(("defined", "status"), [(COMBINED, "ok"), (RENAMED_MARK, "fail")], ids=["defined", "renamed"])
def test_a_name_with_a_combining_mark_is_one_word_of_the_tree(tmp_path, capsys, defined, status):
    files = {"pkg/__init__.py": f"def {defined}():\n    pass\n"}
    assert _verdicts(tmp_path, capsys, files, f"- `pkg.{COMBINED}()` reports it.\n") == [(1, f"pkg.{COMBINED}", status)]


def test_a_non_ascii_character_that_cannot_continue_an_identifier_ends_a_word_of_the_tree(tmp_path, capsys):
    files = {"pkg/__init__.py": 'NOTE = "see—old_name"\n'}  # in code: a word only a comment has is ok_comment (#1863)
    assert _verdicts(tmp_path, capsys, files, "- `pkg.old_name` and `pkg.see` are named.\n") == [
        (1, "pkg.old_name", "ok"), (1, "pkg.see", "ok")]


def test_a_file_name_on_a_root_module_is_unresolved_under_the_default_setting_and_exits_zero(tmp_path, capsys):
    files = {"app.py": CODE, ".dokimi/scan.toml": ""}
    code, data = _report(tmp_path, capsys, files, "- Logs go to `app.log` and `app.service`.\n", "--fail-on", "fail")
    assert [(c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "identifier"] == [
        ("app.log", "unresolved_identifier"), ("app.service", "unresolved_identifier")]
    assert code == 0


def test_a_root_module_name_fails_with_identifiers_fail(tmp_path, capsys):
    assert _verdicts(tmp_path, capsys, {"app.py": CODE}, "- `app.log` is read.\n") == [(1, "app.log", "fail")]


@pytest.mark.parametrize(("module", "span"), [("pkg/plugins/foo.py", "pkg.plugins.foo.is_patched"),
                                              ("pkg/_speedy.pyx", "pkg._speedy.is_patched"),
                                              ("pkg/_speedy.pyi", "pkg._speedy.is_patched")],
                         ids=["namespace-subpackage", "pyx", "pyi"])
def test_a_namespace_subpackage_and_an_extension_or_stub_module_are_modules_of_the_tree(tmp_path, capsys, module, span):
    files = {"pkg/__init__.py": "", module: CODE}
    assert _verdicts(tmp_path, capsys, files, f"- `{span}` and `pkg.gone.is_patched` are named.\n") == [
        (1, span, "ok"), (1, "pkg.gone.is_patched", "fail")]


@pytest.mark.parametrize("span", ["gunicorn.conf", "gunicorn.service", "gunicorn.py", "gunicorn.toml"])
def test_a_file_name_that_starts_with_a_declared_dependency_gives_no_claim(tmp_path, capsys, span):
    files = {"pyproject.toml": '[project]\nname = "mine"\ndependencies = ["gunicorn"]\n'}
    assert _verdicts(tmp_path, capsys, files, f"- see `{span}`.\n") == []


def test_a_separator_that_continues_an_identifier_ends_a_word_of_the_tree(tmp_path, capsys):
    files = {"tool.py": "LABEL = 'état: run_fast·now'\n", ".dokimi/scan.toml": ""}
    assert _verdicts(tmp_path, capsys, files, "- `run_fast` is the label.\n") == [(1, "run_fast", "ok")]


def test_a_directory_of_a_dependency_name_that_is_no_package_gives_no_claim(tmp_path, capsys):
    files = {**NUMPY, "numpy/data.txt": "x\n"}
    assert _verdicts(tmp_path, capsys, files, "- `numpy.random.default_rng` draws.\n") == []


def _renamed_claim() -> dict:
    return {"kind": "identifier", "claim": "pkg.old_name", "status": "fail", "why": f"`old_name` {NOT_FOUND}"}


def test_apply_config_reads_a_one_shot_files_iterable_as_a_list_does():
    from_list, from_iterator = [_renamed_claim()], [_renamed_claim()]
    apply_config(from_list, parse_config(""), ["pkg/__init__.py"])
    apply_config(from_iterator, parse_config(""), iter(["pkg/__init__.py"]))
    assert from_iterator == from_list and from_list[0]["status"] == "fail"


def test_a_package_that_is_a_link_to_a_directory_keeps_its_dotted_name_a_failure_under_the_default_setting(tmp_path, capsys):
    (tmp_path / "repo" / "realpkg").mkdir(parents=True)
    (tmp_path / "repo" / "pkg").symlink_to("realpkg", target_is_directory=True)
    files = {"realpkg/__init__.py": "def old_name_v2():\n    pass\n", ".dokimi/scan.toml": ""}
    code, data = _report(tmp_path, capsys, files, "- `pkg.old_name` is called.\n", "--fail-on", "fail")
    assert [(c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "identifier"] == [("pkg.old_name", "fail")]
    assert code != 0 and data["scan_config"]["identifiers_demoted"] == 0


@pytest.mark.parametrize(("defined", "status"), [("℘_value", "ok"), ("℘_other", "fail")], ids=["defined", "renamed"])
def test_a_name_that_starts_with_a_non_word_identifier_character_is_one_word_of_the_tree(tmp_path, capsys, defined, status):
    files = {"pkg/__init__.py": f"def {defined}():\n    pass\n"}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.℘_value()` reports it.\n") == [(1, "pkg.℘_value", status)]


FFT = "def fft():\n    pass\n"
ADAPTERS = {"pkg/__init__.py": "", "pkg/interfaces/__init__.py": "", "pkg/interfaces/numpy_fft.py": FFT}


@pytest.mark.parametrize("span", ["pkg.interfaces.{numpy_fft, scipy_fft}", "pkg.interfaces.{numpy_fft,scipy_fft}", "pkg.interfaces.{ numpy_fft, scipy_fft }",
                                  "pkg.interfaces.{numpy_fft ,scipy_fft}"], ids=["blank", "no-blank", "inside-braces", "before-comma"])
def test_a_brace_in_a_dotted_name_is_one_claim_of_its_alternatives(tmp_path, capsys, span):
    """#2093, contract §8: a brace in a dotted name is read as alternatives, one claim, as a path brace is."""
    agents = f"- The adapters are `{span}`.\n"
    _, before = _scan(tmp_path / "a", capsys, {**ADAPTERS, "pkg/interfaces/scipy_fft.py": FFT}, agents)
    assert [(c["claim"], c["status"]) for c in before] == [(span, "ok")]
    code, after = _scan(tmp_path / "b", capsys, {**ADAPTERS, "pkg/interfaces/scipy_backend.py": FFT}, agents, "--fail-on", "fail")
    assert (code, [(c["claim"], c["status"], c["why"]) for c in after]) == (1, [
        (span, "fail", "pkg.interfaces.scipy_fft: `scipy_fft` not found in tracked non-doc files")])


NESTED = {"pkg/__init__.py": "", "pkg/sub/__init__.py": "", ".dokimi/scan.toml": "",
          "pkg/AGENTS.md": "- `sub.mod.Thing` is the class the CLI builds.\n",
          "pkg/sub/AGENTS.md": "- `mod.Thing` is defined in this directory.\n"}
THING = "class Thing:\n    pass\n"


def _by_file(claims: list[dict]) -> list[tuple[str, str, str, str]]:
    return [(c["file"], c["claim"], c["status"], c["why"]) for c in claims]


def test_a_dotted_name_relative_to_a_nested_guidance_files_package_is_read_at_it(tmp_path, capsys):
    """#2088, contract §8: a nested guidance file names the modules of its own package relative to it."""
    found = "`Thing` in pkg/sub/mod.py"
    _, before = _scan(tmp_path / "a", capsys, {**NESTED, "pkg/sub/mod.py": THING}, "The package is `pkg/`.\n")
    assert _by_file(before) == [("pkg/AGENTS.md", "sub.mod.Thing", "ok", found), ("pkg/sub/AGENTS.md", "mod.Thing", "ok", found)]
    code, after = _scan(tmp_path / "b", capsys, {**NESTED, "pkg/sub/model.py": THING}, "The package is `pkg/`.\n", "--fail-on", "fail")
    assert (code, _by_file(after)) == (1, [("pkg/AGENTS.md", "sub.mod.Thing", "fail", "pkg/sub/mod.py or pkg/sub/mod/__init__.py not in the tree")])


def test_a_relative_dotted_name_whose_attribute_is_gone_fails_under_the_default_setting(tmp_path, capsys):
    code, data = _report(tmp_path, capsys, {**NESTED, "pkg/sub/mod.py": "class Other:\n    pass\n"}, "The package is `pkg/`.\n", "--fail-on", "fail")
    assert [(c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "identifier"] == [
        ("sub.mod.Thing", "fail"), ("mod.Thing", "fail")]
    assert code == 1 and data["scan_config"]["identifiers_demoted"] == 0


def test_a_name_in_a_directory_of_loose_scripts_gives_no_claim(tmp_path, capsys):
    files = {"scripts/helper.py": "def run():\n    pass\n", "scripts/AGENTS.md": "- `helper.run` builds it.\n"}
    assert _verdicts(tmp_path, capsys, files, "Scripts are in `scripts/`.\n") == []


def test_a_relative_name_past_a_package_keeps_the_check_of_the_last_segment_and_names_the_package(tmp_path, capsys):
    files = {"pkg/__init__.py": "", "pkg/sub/__init__.py": "class Klass:\n    def method(self):\n        pass\n",
             "pkg/AGENTS.md": "- `sub.Klass.method` is called.\n"}
    _, claims = _scan(tmp_path, capsys, files, "The package is `pkg/`.\n")
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("sub.Klass.method", "ok", "`method` found in tracked non-doc files; the module part is pkg/sub/__init__.py")]


def test_the_nearest_base_that_holds_the_first_segment_wins(tmp_path, capsys):
    files = {"pkg/__init__.py": "", "pkg/sub/__init__.py": "", "pkg/util.py": "def far():\n    pass\n",
             "pkg/sub/util.py": "def near():\n    pass\n", "pkg/sub/AGENTS.md": "- `util.near` and `util.far` are helpers.\n"}
    _, claims = _scan(tmp_path, capsys, files, "The package is `pkg/`.\n")
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("util.near", "ok", "`near` in pkg/sub/util.py"),
        ("util.far", "unresolved", "`far` not found in tracked non-doc files of pkg/sub/util.py; it is in pkg/util.py; `util` may be pkg/util.py, which has it")]


CUPY = {"pkg/__init__.py": "", "pkg/tests/__init__.py": "", "pkg/tests/testing/__init__.py": "", ".dokimi/scan.toml": "",
        "pkg/tests/AGENTS.md": "- Gate it with `testing.with_requires` in CuPy tests.\n"}


def test_a_relative_name_another_package_of_its_first_segment_holds_is_unresolved(tmp_path, capsys):
    files = {**CUPY, "pkg/tests/third_party/cupy/testing/__init__.py": "def with_requires():\n    pass\n"}
    code, claims = _scan(tmp_path, capsys, files, "The package is `pkg/`.\n", "--fail-on", "fail")
    assert (code, _by_file(claims)) == (0, [("pkg/tests/AGENTS.md", "testing.with_requires", "unresolved",
        f"`with_requires` {NOT_FOUND} of the package pkg/tests/testing/; it is in pkg/tests/third_party/cupy/testing/__init__.py; "
        "`testing` may be pkg/tests/third_party/cupy/testing/, which has it")])


def test_a_relative_name_no_other_package_of_its_first_segment_holds_still_fails(tmp_path, capsys):
    files = {**CUPY, "pkg/tests/third_party/cupy/testing/__init__.py": "", "pkg/tests/third_party/testing.sh": "",
             "pkg/tests/other.py": "def with_requires():\n    pass\n"}
    code, claims = _scan(tmp_path, capsys, files, "The package is `pkg/`.\n", "--fail-on", "fail")
    assert (code, _by_file(claims)) == (1, [("pkg/tests/AGENTS.md", "testing.with_requires", "fail",
        f"`with_requires` {NOT_FOUND} of the package pkg/tests/testing/; it is in pkg/tests/other.py")])


def test_a_name_read_from_the_root_fails_though_another_package_of_its_first_segment_holds_it(tmp_path, capsys):
    files = {"pkg/__init__.py": "", "vendor/pkg/__init__.py": WIDGET}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.Widget` is the class.\n", "--fail-on", "fail") == [(1, "pkg.Widget", "fail")]


WIDGET = "class Widget:\n    pass\n"
HELPER = "def helper():\n    pass\n"
VENDORED = {"vendor/old_widget.py": WIDGET, ".dokimi/scan.toml": ""}


def _why(claims: list[dict]) -> list[tuple[str, str, str]]:
    return [(c["claim"], c["status"], c["why"]) for c in claims]


def test_the_attribute_of_a_package_or_module_is_looked_up_in_its_own_files(tmp_path, capsys):
    """#2084, contract §8: a word that only files outside the module part have is no attribute of it."""
    agents = "- `pkg.Widget` is the public class, defined as `pkg.core.Widget`.\n"
    before = {**VENDORED, "pkg/__init__.py": "from .core import Widget, helper\n", "pkg/core.py": WIDGET + HELPER}
    assert _why(_scan(tmp_path / "a", capsys, before, agents)[1]) == [
        ("pkg.Widget", "ok", "`Widget` in pkg/__init__.py, pkg/core.py"), ("pkg.core.Widget", "ok", "`Widget` in pkg/core.py")]
    after = {**VENDORED, "pkg/__init__.py": "from .core import helper\n", "pkg/core.py": HELPER}
    code, claims = _scan(tmp_path / "b", capsys, after, agents, "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [
        ("pkg.Widget", "fail", f"`Widget` {NOT_FOUND} of the package pkg/; it is in vendor/old_widget.py"),
        ("pkg.core.Widget", "fail", f"`Widget` {NOT_FOUND} of pkg/core.py; it is in vendor/old_widget.py")])


@pytest.mark.parametrize(("files", "span", "where"), [
    ({"pkg/__init__.py": "from .sub import *\n", "pkg/sub/__init__.py": "", "pkg/sub/x.py": WIDGET}, "pkg.Widget", "pkg/sub/x.py"),
    ({"pkg/__init__.py": "", "pkg/_impl.pyx": "cdef class Widget:\n    pass\n"}, "pkg.Widget", "pkg/_impl.pyx"),
    ({"pkg/__init__.py": "", "pkg/core.py": "", "pkg/core.pxd": "cdef class Widget\n"}, "pkg.core.Widget", "pkg/core.pxd"),
    ({"pkg/__init__.py": "from .Widgets import Widget\n", "pkg/Widgets.py": WIDGET}, "pkg.Widget", "pkg/__init__.py, pkg/Widgets.py"),
], ids=["star-import", "pyx-in-package", "pxd-of-module", "init-named-first"])
def test_a_name_any_file_of_the_package_or_the_modules_pxd_has_is_ok(tmp_path, capsys, files, span, where):
    assert _why(_scan(tmp_path, capsys, {**VENDORED, **files}, f"- `{span}` is the class.\n")[1]) == [(span, "ok", f"`Widget` in {where}")]


@pytest.mark.parametrize("files", [{"pkg/notes.md": WIDGET},
                                   {MANIFEST: BASE[MANIFEST].replace('["**/AGENTS.md"]', '["**/AGENTS.md", "**/*.mdc"]'), "pkg/rules.mdc": WIDGET}],
                         ids=["doc", "guidance"])
def test_a_doc_or_guidance_file_of_the_package_does_not_hold_the_name(tmp_path, capsys, files):
    files = {**VENDORED, "pkg/__init__.py": "", **files}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.Widget` is the class.\n") == [(1, "pkg.Widget", "fail")]


@pytest.mark.parametrize(("glob", "files", "span"), [
    ("pkg/core.pyi", {"pkg/__init__.py": "", "pkg/core.py": "", "pkg/core.pyi": "# Widget documentation\n"}, "pkg.core.Widget"),
    ("pkg/__init__.py", {"pkg/__init__.py": "# Widget documentation\n", "pkg/core.py": ""}, "pkg.Widget"),
    ("pkg/core.py", {"pkg/__init__.py": "", "pkg/core.py": "# Widget documentation\n"}, "pkg.core.Widget"),
], ids=["module-stub", "package-init", "module-itself"])
def test_a_guidance_file_beside_the_module_or_as_its_init_does_not_hold_the_name(tmp_path, capsys, glob, files, span):
    manifest = BASE[MANIFEST].replace('["**/AGENTS.md"]', f'["**/AGENTS.md", "{glob}"]')
    code, claims = _scan(tmp_path, capsys, {**VENDORED, MANIFEST: manifest, **files}, f"- `{span}` is the class.\n", "--fail-on", "fail")
    assert (code, [(c["claim"], c["status"]) for c in claims]) == (1, [(span, "fail")])


@pytest.mark.parametrize(("setting", "status"), [("", "unresolved_identifier"), ('identifiers = "fail"\n', "fail")], ids=["default", "fail"])
def test_a_top_level_module_lacking_the_name_is_judged_as_a_bare_name(tmp_path, capsys, setting, status):
    files = {"app.py": CODE, "other.py": WIDGET, ".dokimi/scan.toml": setting}
    assert _verdicts(tmp_path, capsys, files, "- `app.Widget` is the class.\n") == [(1, "app.Widget", status)]


def test_the_last_segment_after_a_module_a_build_rule_declares_or_after_an_attribute_keeps_the_tree_wide_check(tmp_path, capsys):
    files = {"pkg/__init__.py": "", "pkg/core.py": WIDGET, "setup.py": 'Extension("pkg._ext", ["src/ext.c"])\n',
             "src/ext.c": "static void func(void) {}\nstatic void method(void) {}\n"}
    _, claims = _scan(tmp_path, capsys, files, "- `pkg._ext.func` and `pkg.core.Widget.method` are called.\n")
    assert _why(claims) == [("pkg._ext.func", "ok", "`func` found in tracked non-doc files"),
                            ("pkg.core.Widget.method", "ok", "`Widget` in pkg/core.py; `method` found in tracked non-doc files")]


LACKS = "pkg/{0}.py or pkg/{0}/__init__.py not in the tree"
FUNC = {"src/ext.c": "static void func(void) {}\n"}


@pytest.mark.parametrize("setting", ["", 'identifiers = "fail"\n'], ids=["default", "fail"])
def test_a_module_part_only_files_outside_the_package_spell_fails_and_names_them(tmp_path, capsys, setting):
    """#2132, contract §8: a segment after a package that is no module is looked up in the package, not in the whole tree."""
    files = {"pkg/__init__.py": "", "vendor/x.py": "sub = 1\n\n\ndef func():\n    pass\n", ".dokimi/scan.toml": setting}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.sub.func` is called.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [("pkg.sub.func", "fail", f"{LACKS.format('sub')}; `sub` is in vendor/x.py")])


def test_a_missing_module_part_is_the_reason_though_the_last_segment_is_missing_or_a_setting(tmp_path, capsys):
    files = {"pkg/__init__.py": "", "vendor/x.py": "sub = 1\n"}
    why = f"{LACKS.format('sub')}; `sub` is in vendor/x.py"
    assert _why(_scan(tmp_path, capsys, files, "- `pkg.sub.gone_func` reads `pkg.sub.SOME_SETTING`.\n")[1]) == [
        ("pkg.sub.gone_func", "fail", why), ("pkg.sub.SOME_SETTING", "fail", why)]


def test_a_missing_module_part_names_three_files_at_most(tmp_path, capsys):
    files = {"pkg/__init__.py": "", **{f"vendor/{n}.py": "sub = 1\nfunc = 2\n" for n in "abcd"}}
    assert _why(_scan(tmp_path, capsys, files, "- `pkg.sub.func` is called.\n")[1]) == [
        ("pkg.sub.func", "fail", f"{LACKS.format('sub')}; `sub` is in vendor/a.py, vendor/b.py, vendor/c.py")]


def test_a_module_part_missing_from_a_subpackage_is_looked_up_in_that_subpackage(tmp_path, capsys):
    files = {"pkg/__init__.py": "gone = 1\n", "pkg/sub/__init__.py": "", "vendor/x.py": "def func():\n    pass\n"}
    assert _why(_scan(tmp_path, capsys, files, "- `pkg.sub.gone.func` is called.\n")[1]) == [
        ("pkg.sub.gone.func", "fail", f"{LACKS.format('sub/gone')}; `gone` is in pkg/__init__.py")]


@pytest.mark.parametrize("where", ["tools/x.py", "pkg/__init__.py"], ids=["outside", "own-file"])
def test_a_module_part_only_a_comment_spells_fails(tmp_path, capsys, where):
    """#2142: a comment that recalls a deleted module is no evidence of it, in the package's own files either."""
    files = {"pkg/__init__.py": "", "pkg/core.py": HELPER, where: "# the gone module was merged into pkg\n"}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.gone.helper` is called.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [("pkg.gone.helper", "fail", f"{LACKS.format('gone')}; `gone` is only in a comment, {where}:1")])


def test_a_file_outside_the_package_that_only_comments_on_the_module_part_is_not_named(tmp_path, capsys):
    files = {"pkg/__init__.py": "# gone moved\n", "a.py": "# gone moved\n", "b.py": "gone = helper = 1\n"}
    assert _why(_scan(tmp_path, capsys, files, "- `pkg.gone.helper` is called.\n")[1]) == [
        ("pkg.gone.helper", "fail", f"{LACKS.format('gone')}; `gone` is in b.py")]


@pytest.mark.parametrize(("files", "span"), [
    ({"pkg/__init__.py": "from ._k import Klass\n", "pkg/_k.py": "class Klass:\n    def method(self):\n        pass\n"}, "pkg.Klass.method"),
    ({"pkg/__init__.py": "from other import thing\n", "x.py": "def run():\n    pass\n"}, "pkg.thing.run"),
    ({"pkg/__init__.py": "", "pkg/_ext.c": "PyModuleDef_HEAD_INIT, \"_ext\"\nstatic void func(void) {}\n"}, "pkg._ext.func"),
    ({"pkg/__init__.py": "def __getattr__(name):\n    return name\n", "x.py": "lazy = run = 1\n"}, "pkg.lazy.run"),
    ({"pkg/__init__.py": "from ._core import *\n", "src/core.cpp": 'py::class_<Widget>(m, "Widget").def("run");\n'}, "pkg.Widget.run"),
], ids=["re-exported-class", "import-from-outside", "source-in-package", "module-getattr", "compiled-star-import"])
def test_a_segment_the_package_may_hold_is_no_missing_module(tmp_path, capsys, files, span):
    code, claims = _scan(tmp_path, capsys, {**files, ".dokimi/scan.toml": ""}, f"- `{span}` is called.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (0, [(span, "ok", f"`{span.rpartition('.')[2]}` found in tracked non-doc files")])


def test_an_open_package_or_one_reached_through_a_link_takes_no_module_part_from_a_comment(tmp_path, capsys):
    (tmp_path / "repo" / "realpkg").mkdir(parents=True)
    (tmp_path / "repo" / "linked").symlink_to("realpkg", target_is_directory=True)
    files = {"realpkg/__init__.py": "", "pkg/__init__.py": "def __getattr__(name):\n    return name\n", "x.py": "# gone moved\nkept = run = 1\n"}
    assert _verdicts(tmp_path, capsys, files, "- `pkg.gone.run`, `linked.gone.run`, `linked.kept.run`.\n") == [
        (1, "pkg.gone.run", "fail"), (1, "linked.gone.run", "fail"), (1, "linked.kept.run", "ok")]


@pytest.mark.parametrize("rule", [
    {"setup.py": 'Extension("pkg._ext", ["src/ext.c"])\n'},
    {"meson.build": "py.extension_module('_ext', 'src/ext.c', subdir: 'pkg')\n"},
    {"CMakeLists.txt": "pybind11_add_module(_ext src/ext.c)\n"},
    {"meson.build": "py.extension_module('\\x5fext', 'src/ext.c', subdir: 'pkg')\n"},
    {".gitignore": "pkg/_ext.py\n"},
    {".gitignore": "_ext/\n"},
    {"pyproject.toml": '[tool.setuptools_scm]\nwrite_to = "pkg/_ext.py"\n'},
    {"CMakeLists.txt": "configure_file(ext.py.in pkg/_ext.py)\n"},
], ids=["setup-py", "meson", "cmake", "meson-escaped", "gitignored-file", "gitignored-directory", "version-file", "cmake-output"])
def test_a_module_part_a_build_or_gitignore_rule_names_is_no_missing_module(tmp_path, capsys, rule):
    """#2132, contract §8: the tree only builds `_ext`, so the last segment keeps its check in the whole tree."""
    code, claims = _scan(tmp_path, capsys, {"pkg/__init__.py": "", **FUNC, **rule, ".dokimi/scan.toml": ""},
                         "- `pkg._ext.func` and `pkg._ext.gone_func` are called.\n", "--fail-on", "fail")
    assert (code, _why(claims)[0]) == (1, ("pkg._ext.func", "ok", "`func` found in tracked non-doc files"))
    assert _why(claims)[1][1:] == ("fail", f"`gone_func` {NOT_FOUND}")


def test_a_module_part_only_a_source_outside_the_package_spells_fails(tmp_path, capsys):
    """No build rule the scan reads declares `_ext`, and a word of a C file outside the package is no module of it."""
    files = {"pkg/__init__.py": "", "src/ext.c": "PYBIND11_MODULE(_ext, m) { func(); }\n"}
    assert _why(_scan(tmp_path, capsys, files, "- `pkg._ext.func` is called.\n")[1]) == [
        ("pkg._ext.func", "fail", f"{LACKS.format('_ext')}; `_ext` is in src/ext.c")]


@pytest.mark.parametrize("mention", ["", "# ext_package is not used\n", 'print("ext_package")\n'], ids=["alone", "ext-package-comment", "ext-package-message"])
def test_an_extension_of_another_package_is_no_module_of_this_one(tmp_path, capsys, mention):
    files = {"pkg/__init__.py": "", **FUNC, "setup.py": f'{mention}Extension("other._ext", ["src/ext.c"])\n'}
    assert _why(_scan(tmp_path, capsys, files, "- `pkg._ext.func` is called.\n")[1]) == [
        ("pkg._ext.func", "fail", f"{LACKS.format('_ext')}; `_ext` is in setup.py")]


def test_an_extension_is_matched_below_the_directory_a_nested_guidance_file_is_read_at(tmp_path, capsys):
    files = {"src/pkg/__init__.py": "", "src/pkg/sub/__init__.py": "", **FUNC, "setup.py": 'Extension("pkg.sub._ext", [])\nExtension("other._two", [])\n',
             "src/pkg/AGENTS.md": "- `sub._ext.func` and `sub._two.func` are called.\n"}
    assert [(c["claim"], c["status"]) for c in _scan(tmp_path, capsys, files, "The package is `src/pkg/`.\n")[1]] == [
        ("sub._ext.func", "ok"), ("sub._two.func", "fail")]


def test_a_module_part_a_build_file_may_declare_under_a_computed_name_is_unresolved(tmp_path, capsys):
    """Contract §8: the scan says `unresolved` where it cannot tell; a word no build file has still fails, and so does a last segment the tree lacks."""
    files = {"pkg/__init__.py": "", **FUNC, "setup.py": 'PKG = "pkg"\nExtension(f"{PKG}._ext", ["src/ext.c"])\n', "vendor/x.py": "sub = 1\n", ".dokimi/scan.toml": ""}
    _, claims = _scan(tmp_path, capsys, files, "- `pkg._ext.func`, `pkg.sub.func` and `pkg._ext.gone_func` are called.\n")
    assert _why(claims) == [
        ("pkg._ext.func", "unresolved", f"{LACKS.format('_ext')}; `_ext` is in setup.py, and a build file of this tree declares an extension module under a name this scan cannot read"),
        ("pkg.sub.func", "fail", f"{LACKS.format('sub')}; `sub` is in vendor/x.py"),
        ("pkg._ext.gone_func", "fail", f"`gone_func` {NOT_FOUND}")]


@pytest.mark.parametrize("command", [
    'set_target_properties(core PROPERTIES OUTPUT_NAME "${module_name}")',
    'set_property(TARGET core PROPERTY OUTPUT_NAME "${module_name}")',
], ids=["target-properties", "property"])
def test_a_module_part_behind_a_computed_cmake_output_name_is_unresolved(tmp_path, capsys, command):
    cmake = f'set(module_name "_ext")\nadd_library(core MODULE src/ext.c)\n{command}\n'
    files = {"pkg/__init__.py": "", **FUNC, "CMakeLists.txt": cmake, ".dokimi/scan.toml": ""}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg._ext.func` is called.\n", "--fail-on", "fail")
    assert (code, [c["status"] for c in claims]) == (0, ["unresolved"])


@pytest.mark.parametrize("command", [
    "set_property(TARGET core PROPERTY COMPILE_DEFINITIONS OUTPUT_NAME _ext)",
    "set_target_properties(core PROPERTIES FOLDER OUTPUT_NAME _ext bar)",
], ids=["property", "target-properties"])
def test_output_name_as_the_value_of_another_cmake_property_declares_no_module(tmp_path, capsys, command):
    files = {"pkg/__init__.py": "", **FUNC, "CMakeLists.txt": f"add_library(core MODULE src/ext.c)\n{command}\n"}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg._ext.func` is called.\n", "--fail-on", "fail")
    assert (code, [c["status"] for c in claims]) == (1, ["fail"])


def test_a_module_part_an_unparsed_setup_py_with_no_rule_spells_is_unresolved(tmp_path, capsys):
    """Contract §8: a Python build file that cannot be parsed and has the word leaves the name `unresolved`."""
    setup = 'from setuptools import setup\nprint "building _ext"\nsetup(**options)\n'
    files = {"pkg/__init__.py": "", **FUNC, "setup.py": setup, ".dokimi/scan.toml": ""}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg._ext.func` is called.\n", "--fail-on", "fail")
    assert (code, [c["status"] for c in claims]) == (0, ["unresolved"])


def test_a_module_part_a_cython_build_helper_may_declare_is_unresolved(tmp_path, capsys):
    helper = "from Cython.Distutils import Extension\n\n\ndef make(name):\n    return Extension(name, ['src/ext.c'])\n"
    files = {"pkg/__init__.py": "", **FUNC, "tools/build.py": helper, "setup.py": 'from tools.build import make\nmake("pkg._ext")\n', ".dokimi/scan.toml": ""}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg._ext.func` is called.\n", "--fail-on", "fail")
    assert (code, [c["status"] for c in claims]) == (0, ["unresolved"])


def test_a_package_reached_through_a_link_keeps_the_check_of_the_last_segment(tmp_path, capsys):
    (tmp_path / "repo" / "realpkg").mkdir(parents=True)
    (tmp_path / "repo" / "pkg").symlink_to("realpkg", target_is_directory=True)
    files = {**VENDORED, "realpkg/__init__.py": WIDGET}
    assert _why(_scan(tmp_path, capsys, files, "- `pkg.Widget` is the class.\n")[1]) == [
        ("pkg.Widget", "ok", "`Widget` found in tracked non-doc files")]


def test_the_doc_suffixes_are_the_scans():
    assert dotted_names.DOC_SUFFIXES == doc_files.DOC_SUFFIXES


TYPO_TREE = {**NUMPY, "pkg/__init__.py": "", "pkg/core.py": "def run():\n    pass\n", "tool.py": "def run():\n    pass\n", "use.py": "import numpy.fft\n", "jsons.py": "", "tools/run.py": "", "build.sh": ""}


@pytest.mark.parametrize(("setting", "status", "code"), [("", "unresolved_identifier", 0), ('identifiers = "fail"\n', "fail", 1)], ids=["default", "fail"])
def test_a_typo_in_the_first_segment_is_a_claim_naming_the_near_name(tmp_path, capsys, setting, status, code):
    """#2094, contract §8: a first segment one edit from a package of the tree or a declared dependency."""
    files = {**TYPO_TREE, ".dokimi/scan.toml": setting}
    exit_code, claims = _scan(tmp_path, capsys, files, "- `pgk.core.run` starts the job, on `numpyy.fft`.\n", "--fail-on", "fail")
    assert (exit_code, [(c["claim"], c["status"], c["why"].partition("; a bare name")[0]) for c in claims]) == (code, [
        ("pgk.core.run", status, f"`pgk` is no package or module of this tree and {NOT_FOUND}; did you mean `pkg`?"),
        ("numpyy.fft", status, f"`numpyy` is no package or module of this tree and {NOT_FOUND}; did you mean the declared dependency numpy?")])


@pytest.mark.parametrize(("span", "near"), [("nmpy.fft", "the declared dependency numpy"), ("numpx.fft", "the declared dependency numpy"),
                                            ("toool.run", "`tool`"), ("pgk.core.zzz", "`pkg`")], ids=["deletion", "substitution", "root-module", "module-of-package"])
def test_each_kind_of_one_edit_is_a_typo(tmp_path, capsys, span, near):
    _, claims = _scan(tmp_path, capsys, TYPO_TREE, f"- `{span}` is called.\n")
    assert [(c["claim"], c["status"], c["why"].rpartition("did you mean ")[2]) for c in claims] == [(span, "fail", f"{near}?")]


@pytest.mark.parametrize("span", ["json.loads", "pk.core.run", "pkgxx.core.run", "pgk.core.run", "tols.run", "buidl.run", "pkgsub.run"],
                         ids=["stdlib", "two-characters", "two-edits", "word-of-the-tree", "directory-with-no-init", "file-that-is-no-module", "nested-package"])
def test_a_first_segment_that_is_no_typo_gives_no_claim(tmp_path, capsys, span):
    files = {**TYPO_TREE, "alias.py": "import pkg as pgk\n", "pkg/sub/__init__.py": "def run():\n    pass\n"}
    assert _verdicts(tmp_path, capsys, files, f"- `{span}` is called.\n") == []


MODEL = {"pkg/__init__.py": "", "pkg/sub/__init__.py": "", "pkg/sub/model.py": THING, "pkg/sub/AGENTS.md": "- `modle.Thing` is defined in this directory.\n"}


@pytest.mark.parametrize(("setting", "status", "code"), [("", "unresolved_identifier", 0), ('identifiers = "fail"\n', "fail", 1)], ids=["default", "fail"])
def test_a_typo_relative_to_a_nested_guidance_file_is_a_claim_naming_the_near_module_and_its_directory(tmp_path, capsys, setting, status, code):
    """#2134, contract §8: a first segment one edit from a module at a base of the nested guidance file, demoted as a typo of a root package is."""
    exit_code, claims = _scan(tmp_path, capsys, {**MODEL, ".dokimi/scan.toml": setting}, "The package is `pkg/`.\n", "--fail-on", "fail")
    assert (exit_code, [(c["file"], c["claim"], c["status"], c["why"].partition("; a bare name")[0]) for c in claims]) == (code, [
        ("pkg/sub/AGENTS.md", "modle.Thing", status, f"`modle` is no package or module of this tree and {NOT_FOUND}; did you mean `model` in pkg/sub/?")])


@pytest.mark.parametrize(("files", "span", "near"), [
    ({"pkg/model/__init__.py": THING}, "modle.Thing", "`model` in pkg/"),
    ({"pkg/model/__init__.py": "", "pkg/model/core.py": ""}, "modle.core.zzz", "`model` in pkg/"),
    ({"pkg/sub/model.pyx": THING}, "modle.Thing", "`model` in pkg/sub/"),
    ({"pkg/sub/model.py": THING, "pkg/model.py": THING}, "modle.Thing", "`model` in pkg/sub/"),
    ({"pkg/sub/model.py": THING, "model.py": THING}, "modle.Thing", "`model`"),
], ids=["subpackage-above", "module-of-subpackage", "pyx", "nearest-base-first", "root-first"])
def test_a_nested_typo_is_read_at_each_base_a_relative_name_is(tmp_path, capsys, files, span, near):
    files = {"pkg/__init__.py": "", "pkg/sub/__init__.py": "", **files, "pkg/sub/AGENTS.md": f"- `{span}` is the class.\n"}
    _, claims = _scan(tmp_path, capsys, files, "The package is `pkg/`.\n")
    assert [(c["claim"], c["status"], c["why"].rpartition("did you mean ")[2]) for c in claims] == [(span, "fail", f"{near}?")]


@pytest.mark.parametrize(("files", "span"), [
    ({"pkg/sub/app.py": THING}, "api.example"),
    ({"pkg/sub/app.py": THING, "x.py": "api = 1\n"}, "api.Thing"),
    ({"pkg/sub/ab.py": THING}, "aa.Thing"),
    ({"pkg/sub/jsom.py": THING}, "json.Thing"),
    ({"pkg/sub/deep/app.py": THING}, "api.Thing"),
    ({"pkg/sub/deep/app.py": THING}, "deepapp.Thing"),
    ({"scripts/app.py": THING, "scripts/AGENTS.md": "- `api.Thing` is the class.\n"}, "other"),
    ({"pkg/sub/app.py": THING, "pkg/sub/api": "x\n", "api": "x\n"}, "api.Thing"),
    ({"pkg/sub/confi.py": "service = 1\n"}, "conf.service"),
], ids=["prose", "word-of-the-tree", "two-characters", "stdlib", "below-the-file", "path-below-the-file", "loose-scripts", "path-of-the-tree", "file-name"])
def test_a_nested_first_segment_that_is_no_typo_gives_no_claim(tmp_path, capsys, files, span):
    """`api.example` next to `pkg/sub/app.py` is a host name; the guards of a typo at the root hold at a nested base."""
    files = {"pkg/__init__.py": "", "pkg/sub/__init__.py": "", "pkg/sub/AGENTS.md": f"- `{span}` is mentioned.\n", **files}
    assert _verdicts(tmp_path, capsys, files, "The package is `pkg/`.\n") == []


@pytest.mark.parametrize("span", ["pkg.interfaces.{numpy_fft,scipy-fft}", "{pkg,nopkg}.interfaces.numpy_fft", "gone.{a,b}"])
def test_a_brace_with_an_alternative_that_is_no_claim_gives_no_claim(tmp_path, capsys, span):
    assert _verdicts(tmp_path, capsys, ADAPTERS, f"- `{span}` is named.\n") == []


@pytest.mark.parametrize("span", ["{pkg,other}.Widget", "{pkg, other}.Widget"], ids=["no-blank", "blank"])
def test_a_braced_name_whose_failing_alternative_is_in_a_package_fails_under_the_default_setting(tmp_path, capsys, span):
    """A failing alternative is classified by its own head, not by the brace text."""
    files = {"pkg/__init__.py": WIDGET, "other/__init__.py": "", ".dokimi/scan.toml": ""}
    code, data = _report(tmp_path, capsys, files, f"- `{span}` is the class.\n", "--fail-on", "fail")
    assert [(c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "identifier"] == [(span, "fail")]
    assert code == 1 and data["scan_config"]["identifiers_demoted"] == 0


def test_a_braced_name_whose_failing_alternative_is_on_a_top_level_module_is_demoted_though_another_is_in_a_package(tmp_path, capsys):
    files = {"pkg/__init__.py": WIDGET, "ext.py": "", ".dokimi/scan.toml": ""}
    code, data = _report(tmp_path, capsys, files, "- `{pkg,ext}.Widget` is the class.\n", "--fail-on", "fail")
    assert [(c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "identifier"] == [("{pkg,ext}.Widget", "unresolved_identifier")]
    assert code == 0 and data["scan_config"]["identifiers_demoted"] == 1


@pytest.mark.parametrize("span", ["{numpy,pkg}.MISSING_SETTING", "{pkg,numpy}.MISSING_SETTING"], ids=["dependency-first", "package-first"])
def test_ignoring_dependencies_does_not_settle_a_braced_name_whose_local_alternative_is_unexplained(tmp_path, capsys, span):
    files = {**NUMPY, "pkg/__init__.py": "", ".dokimi/scan.toml": 'identifiers = "fail"\ndependencies = "ignore"\n'}
    _, data = _report(tmp_path, capsys, files, f"- `{span}` is set.\n")
    claims = [c for c in data["claims"] if c["kind"] == "identifier"]
    assert [(c["claim"], c["status"], c.get("dependency")) for c in claims] == [(span, "unresolved", None)]
    assert data["scan_config"]["dependencies_open"] == 0


def test_a_namespace_package_left_with_no_code_does_not_hold_a_name_a_vendored_file_has(tmp_path, capsys):
    """An empty tracked package scope is a scoped failure; only a package reached through a link has no scope."""
    files = {**VENDORED, "pkg/__init__.py": "", "pkg/plugins/README.md": "Plugins go here.\n"}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.plugins.Widget` is the class.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [
        ("pkg.plugins.Widget", "fail", f"`Widget` {NOT_FOUND} of the package pkg/plugins/; it is in vendor/old_widget.py")])


def test_a_manifest_inside_the_package_does_not_hold_its_name(tmp_path, capsys):
    """The manifest is no evidence that a name exists in the code, in the scope of a package either."""
    manifest = "pkg/repo.yaml"
    files = {**VENDORED, "pkg/__init__.py": "", manifest: BASE[MANIFEST].replace("example/dotted-repro", "example/Widget")}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.Widget` is the class.\n", "--manifest", str(tmp_path / "repo" / manifest), "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [
        ("pkg.Widget", "fail", f"`Widget` {NOT_FOUND} of the package pkg/; it is in vendor/old_widget.py")])


@pytest.mark.parametrize(("sibling", "name", "span", "pyproject"), [
    ("logging", "getLogger", "logging.getLogger", {}),
    ("requests", "Session", "requests.Session", {"pyproject.toml": '[project]\nname = "mine"\ndependencies = ["requests>=2"]\n'}),
], ids=["stdlib", "dependency"])
def test_a_relative_name_that_starts_with_a_standard_library_or_dependency_name_a_sibling_shadows_is_unresolved(tmp_path, capsys, sibling, name, span, pyproject):
    """A nested guidance file's `logging.getLogger` is the standard library's, though `pkg/logging.py` holds no `getLogger`."""
    files = {**pyproject, "pkg/__init__.py": "", f"pkg/{sibling}.py": "def setup():\n    pass\n", "x.py": f"def {name}():\n    pass\n",
             "pkg/AGENTS.md": f"- `{span}` is called.\n"}
    code, claims = _scan(tmp_path, capsys, files, "The package is `pkg/`.\n", "--fail-on", "fail")
    kind = "the standard library module" if sibling == "logging" else "the declared dependency requests"
    assert (code, _by_file(claims)) == (0, [("pkg/AGENTS.md", span, "unresolved",
        f"`{name}` {NOT_FOUND} of pkg/{sibling}.py; it is in x.py; `{sibling}` may be {kind}")])


STAR_FILES = {".dokimi/scan.toml": "", "pkg/__init__.py": "", "vendor/old_gadget.py": "class Gadget:\n    pass\n"}


@pytest.mark.parametrize(("files", "span"), [
    ({"pkg/core.py": "from ._impl import *\n", "pkg/_impl.py": WIDGET}, "pkg.core.Widget"),
    ({"pkg/core.py": "def __getattr__(name):\n    return name\n", "pkg/_impl.py": WIDGET}, "pkg.core.Widget"),
    ({"pkg/__init__.py": "from ._core import *\n", "src/core.cpp": 'py::class_<Widget>(m, "Widget");\n'}, "pkg.Widget"),
    ({"pkg/__init__.py": "from pkg._core import *\n", "src/core.cpp": 'py::class_<Widget>(m, "Widget");\n'}, "pkg.Widget"),
    ({"pkg/__init__.py": "from os import *\n", "src/core.cpp": 'py::class_<Widget>(m, "Widget");\n'}, "pkg.Widget"),
    ({"pkg/sub/__init__.py": "from ..core import *\n", "pkg/core.py": WIDGET}, "pkg.sub.Widget"),
], ids=["module-star-import", "module-getattr", "compiled-relative", "compiled-absolute", "outside-the-package", "beyond-the-package"])
def test_a_scope_that_can_have_attributes_defined_elsewhere_keeps_the_tree_wide_check(tmp_path, capsys, files, span):
    """A module that star-imports a file outside it, a module `__getattr__` and a package that star-imports a compiled extension have attributes the scope's files do not spell."""
    code, claims = _scan(tmp_path, capsys, {**STAR_FILES, **files}, f"- `{span}` is the class.\n", "--fail-on", "fail")
    assert (code, [(c["claim"], c["status"]) for c in claims]) == (0, [(span, "ok")])


@pytest.mark.parametrize("module", [
    "class Proxy:\n    def __getattr__(self, name):\n        raise AttributeError(name)\n",
    "def make():\n    def __getattr__(name):\n        return name\n",
    "class Proxy:\n    if True:\n        def __getattr__(self, name):\n            raise AttributeError(name)\n",
], ids=["method", "nested-function", "method-under-if"])
def test_a_getattr_of_a_class_or_a_function_gives_the_module_no_attribute(tmp_path, capsys, module):
    """An instance's `__getattr__` provides no attribute of the module, so the scoped check stands."""
    files = {**VENDORED, "pkg/__init__.py": "", "pkg/core.py": module}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.core.Widget` is the class.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [("pkg.core.Widget", "fail", f"`Widget` {NOT_FOUND} of pkg/core.py; it is in vendor/old_widget.py")])


@pytest.mark.parametrize("module", [
    "if True:\n    def __getattr__(name):\n        return name\n",
    "try:\n    pass\nexcept ImportError:\n    async def __getattr__(name):\n        return name\n",
    "def __getattr__(name):  # a hook\n    return name\n",
    "cdef int x\ndef __getattr__(name):\n    return name\n",
], ids=["under-if", "under-except", "top-level", "cython"])
def test_a_module_getattr_in_the_module_scope_leaves_the_scope_open(tmp_path, capsys, module):
    files = {**VENDORED, "pkg/__init__.py": "", "pkg/core.py": module}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.core.Widget` is the class.\n", "--fail-on", "fail")
    assert (code, [(c["claim"], c["status"]) for c in claims]) == (0, [("pkg.core.Widget", "ok")])


@pytest.mark.parametrize("module", [
    '"""Example:\nfrom external import *\n"""\n',
    "# from external import *\n",
    "def show():\n    return 'from external import *'\n",
], ids=["docstring", "comment", "string-in-function"])
def test_an_import_example_that_is_no_statement_leaves_the_scope_closed(tmp_path, capsys, module):
    files = {**VENDORED, "pkg/__init__.py": "", "pkg/core.py": module}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.core.Widget` is the class.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [("pkg.core.Widget", "fail", f"`Widget` {NOT_FOUND} of pkg/core.py; it is in vendor/old_widget.py")])


@pytest.mark.parametrize("module", [
    "\ufeffdef __getattr__(name):\n    return name\n",
    "\ufefffrom external import *\n",
], ids=["getattr", "star-import"])
def test_a_module_with_a_byte_order_mark_leaves_the_scope_open_as_one_without(tmp_path, capsys, module):
    files = {**VENDORED, "pkg/__init__.py": "", "pkg/core.py": module}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.core.Widget` is the class.\n", "--fail-on", "fail")
    assert (code, [(c["claim"], c["status"]) for c in claims]) == (0, [("pkg.core.Widget", "ok")])


def test_a_scan_report_that_alone_spells_the_corrected_name_does_not_corroborate_a_typo(tmp_path, capsys):
    """A `repo_readiness` report outside `.dokimi/` is no evidence of a name, as it is none of an identifier."""
    report = '{"schema_version": "repo_readiness.v1", "claims": [{"claim": "numpy.fft"}]}\n'
    files = {**NUMPY, "baseline/readiness.json": report, ".dokimi/scan.toml": 'identifiers = "fail"\n'}
    code, claims = _scan(tmp_path, capsys, files, "- `numpyy.fft` is called.\n", "--fail-on", "fail")
    assert (code, claims) == (0, [])


def test_a_data_file_that_spells_the_corrected_name_still_corroborates_a_typo(tmp_path, capsys):
    files = {**NUMPY, "data.json": '{"use": "numpy.fft"}\n', ".dokimi/scan.toml": 'identifiers = "fail"\n'}
    code, claims = _scan(tmp_path, capsys, files, "- `numpyy.fft` is called.\n", "--fail-on", "fail")
    assert (code, [(c["claim"], c["status"]) for c in claims]) == (1, [("numpyy.fft", "fail")])


@pytest.mark.parametrize(("files", "star"), [
    ({"pkg/__init__.py": "from ._impl import *\n", "pkg/_impl.py": WIDGET}, "relative"),
    ({"pkg/__init__.py": "from pkg._impl import *\n", "pkg/_impl.py": WIDGET}, "absolute"),
    ({"pkg/__init__.py": "from . import *\n"}, "bare-dot"),
], ids=["relative", "absolute", "bare-dot"])
def test_a_package_that_star_imports_its_own_files_keeps_the_scoped_check(tmp_path, capsys, files, star):
    code, claims = _scan(tmp_path, capsys, {**STAR_FILES, **files}, "- `pkg.Gadget` is the class.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [("pkg.Gadget", "fail", f"`Gadget` {NOT_FOUND} of the package pkg/; it is in vendor/old_gadget.py")])


def test_a_package_whose_sub_package_star_imports_a_file_of_its_own_directory_keeps_the_scoped_check(tmp_path, capsys):
    files = {**STAR_FILES, "pkg/sub/__init__.py": "", "pkg/sub/deep/x.py": "from ..helpers import *\n", "pkg/sub/helpers.py": WIDGET}
    code, claims = _scan(tmp_path, capsys, files, "- `pkg.sub.Gadget` is the class.\n", "--fail-on", "fail")
    assert (code, _why(claims)) == (1, [("pkg.sub.Gadget", "fail", f"`Gadget` {NOT_FOUND} of the package pkg/sub/; it is in vendor/old_gadget.py")])


@pytest.mark.parametrize("span", ["pgk.zzz", "toool.zzz", "numpyy.zzz", "nmpy.random"], ids=["package", "root-module", "dependency", "dependency-unspelled"])
def test_a_near_first_segment_that_no_later_segment_bears_out_is_prose(tmp_path, capsys, span):
    """`api.example` next to `app.py` is a host name, not a typo of `app`."""
    assert _verdicts(tmp_path, capsys, TYPO_TREE, f"- `{span}` is mentioned.\n") == []


def test_a_near_first_segment_whose_later_segment_is_a_module_of_the_package_is_a_typo(tmp_path, capsys):
    _, claims = _scan(tmp_path, capsys, {**TYPO_TREE, "pkg/other.py": ""}, "- `pgk.other.zzz` is called.\n")
    assert [(c["claim"], c["status"]) for c in claims] == [("pgk.other.zzz", "fail")]
