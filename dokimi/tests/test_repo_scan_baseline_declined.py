# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2201: with ``--baseline``, a claim the scan gives only while its file exists fails once the file is gone and the guidance still holds the claim.

Contract: repo-evaluation-contract.md section 8, "Some claims exist only while their file does" (after the ``--baseline FILE`` paragraph).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos import parse_manifest
from dokimi.repos.l0 import scan_repo
from dokimi.repos.l0.lost_claims import OMITTED
from dokimi.repos.source import WorkTree

RUN = "Run `python -m tool`.\n"
SETTINGS = ".github/dokimi/scan.toml"
PYPROJECT = '[project]\nname = "x"\ndependencies = ["tool>=1"]\n'


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _delete(root: Path, *paths: str) -> None:
    for rel in paths:
        path = root / rel
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _tree(tmp_path: Path, guidance: str, *files: str) -> Path:
    return _write(tmp_path / "r", {"AGENTS.md": guidance, "keep.txt": "", **dict.fromkeys(files, "")})


def _gate(capsys, root: Path, base: Path, *argv: str) -> tuple[int, dict]:
    return _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base), *argv)


def _base(capsys, root: Path, *argv: str) -> Path:
    base = root.parent / "base.json"
    _scan(capsys, root, "--out", str(base), *argv)
    return base


def _counts(data: dict) -> tuple[int, int, int]:
    return data["baseline"]["new"], data["baseline"]["known"], data["baseline"]["fixed"]


def _places(data: dict) -> list[tuple[int, str, str]]:
    return [(c["line"], c["claim"], c["status"]) for c in data["claims"]]


def test_scan_repo_hands_back_each_claim_it_declined_and_reports_none_of_them(tmp_path):
    guidance = "```bash\npython -m tool\nbash data/set@v2\nbash data/run@v1\npytest --pyargs mypkg\n```\n"
    root = _tree(tmp_path, guidance, "data/keep.txt", "data/run@v1", "mypkg/__init__.py", "conftest.py")
    manifest = parse_manifest({"schema": "repo_manifest.v1", "id": "toy", "source": {"url": "https://example.invalid/toy"}, "guidance": {"instructions": "all"}})
    declined: list[dict] = []
    payload = scan_repo(WorkTree(root), manifest, declined=declined)
    assert [(c["claim"], c["status"]) for c in payload["claims"]] == [("data/run@v1", "ok"), ("mypkg", "ok")]
    assert [(n["line"], n["kind"], n["claim"], n["status"], n["why"]) for n in declined] == [
        (2, "script_path", "tool", "unresolved", "no import root holds tool now"),
        (3, "script_path", "data/set@v2", "unresolved", "it reads as a GitHub Action now")]


def test_deleting_the_module_python_dash_m_runs_is_a_new_failure_at_the_heads_line(tmp_path, capsys):
    root = _tree(tmp_path, RUN, "tool.py")
    base = _base(capsys, root)
    _delete(root, "tool.py")
    _write(root, {"AGENTS.md": "# Title\n\n" + RUN})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0)
    claim = data["claims"][0]
    assert (claim["line"], claim["kind"], claim["status"], claim["match"], claim["baselined"], claim["source"]) == (3, "script_path", "fail_regressed", "tool.py", False, "framework")
    assert claim["why"] == "resolved at the baseline to tool.py, which the tree no longer holds; no import root holds tool now"
    assert (data["baseline"]["n_gone"], data["baseline"]["changed_by"]) == (0, {"ok -> fail_regressed": 1})
    assert not {"before", "paths"} & claim.keys()


def test_deleting_a_package_fails_a_fenced_command_that_gained_an_argument(tmp_path, capsys):
    root = _tree(tmp_path, "```bash\npython -m tool\n```\n", "tool/__init__.py", "tool/__main__.py")
    base = _base(capsys, root)
    _delete(root, "tool")
    _write(root, {"AGENTS.md": "```bash\npython -m tool --verbose\n```\n"})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0) and data["claims"][0]["match"] == "tool/__main__.py"


def test_the_claim_is_in_every_count_and_in_the_order_of_the_scan(tmp_path, capsys):
    root = _tree(tmp_path, "See `keep.txt`.\n\nRun `keep.txt`, `python -m tool`, then `./keep.txt`.\n\nSee `keep.txt`.\n", "tool.py", "sub/other.py")
    _write(root, {"sub/AGENTS.md": "Read `other.py`.\n"})
    base = _base(capsys, root)
    before = json.loads(base.read_text(encoding="utf-8"))
    _delete(root, "tool.py")
    data = _gate(capsys, root, base)[1]
    assert [(c["file"], c["line"], c["claim"]) for c in data["claims"]] == [(c["file"], c["line"], c["claim"]) for c in before["claims"]]
    one = {"ok": 0, "unresolved": 0, "fail": 1, "total": 1}
    assert data["by_kind"]["script_path"] == one
    assert data["counts"] == {"ok": 5, "unresolved": 0, "fail": 1, "total": 6} == data["by_source"]["framework"]
    assert data["by_file"]["AGENTS.md"] == {"ok": 4, "unresolved": 0, "fail": 1, "total": 5}


def test_a_group_with_no_claim_left_is_counted_in_its_sorted_place(tmp_path, capsys):
    root = _write(_tree(tmp_path, RUN, "tool.py"), {"sub/AGENTS.md": "Read `sub/x.py`.\n", "sub/x.py": ""})
    base = _base(capsys, root)
    _delete(root, "tool.py")
    data = _gate(capsys, root, base)[1]
    assert list(data["by_file"].items()) == [("AGENTS.md", {"ok": 0, "unresolved": 0, "fail": 1, "total": 1}), ("sub/AGENTS.md", {"ok": 1, "unresolved": 0, "fail": 0, "total": 1})]


def _second(tmp_path: Path, capsys) -> tuple[Path, Path]:
    """A tree whose ``tool.py`` is gone, and the report that failed on it, for the next baseline."""
    root = _tree(tmp_path, RUN, "tool.py")
    base, second = _base(capsys, root), tmp_path / "second.json"
    _delete(root, "tool.py")
    assert _gate(capsys, root, base, "--out", str(second))[0] == 1
    return root, second


def test_the_report_with_it_as_the_next_baseline_holds_it_known(tmp_path, capsys):
    root, second = _second(tmp_path, capsys)
    code, data = _gate(capsys, root, second)
    assert code == 0 and _counts(data) == (0, 1, 0)
    assert (data["claims"][0]["status"], data["claims"][0]["baselined"], data["claims"][0]["match"]) == ("fail_regressed", True, "tool.py")


def test_the_file_back_is_ok_and_one_fixed(tmp_path, capsys):
    root, second = _second(tmp_path, capsys)
    _write(root, {"tool.py": ""})
    code, data = _gate(capsys, root, second)
    assert code == 0 and _counts(data) == (0, 0, 1) and _places(data) == [(1, "tool", "ok")]


def test_the_command_dropped_from_the_guidance_is_gone_and_fixed(tmp_path, capsys):
    root, second = _second(tmp_path, capsys)
    _write(root, {"AGENTS.md": "The `tool` script was removed.\n"})
    code, data = _gate(capsys, root, second)
    assert code == 0 and _counts(data) == (0, 0, 1) and data["baseline"]["n_gone"] == 1 and not data["claims"]


def test_an_ignore_entry_that_matches_it_makes_it_ignored_and_counts_the_hit(tmp_path, capsys):
    root = _write(_tree(tmp_path, RUN, "tool.py"), {SETTINGS: '[[ignore]]\npattern = "tool"\nreason = "external"\n'})
    base = _base(capsys, root)
    _delete(root, "tool.py")
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and _places(data) == [(1, "tool", "unresolved_ignored")]
    assert data["counts"] == {"ok": 0, "unresolved": 1, "fail": 0, "total": 1, "ignored": 1}
    assert data["scan_config"]["ignore"][0]["hits"] == 1
    assert data["claims"][0]["why"] == (f"ignored by {SETTINGS} (`tool`: external); was: resolved at the baseline to tool.py, which the tree no longer holds; "
                                        "resolves now to nothing; no import root holds tool now")


@pytest.mark.parametrize(("module", "added"), [
    ("tool", {"pyproject.toml": PYPROJECT}), ("tool", {".gitignore": "/tool.py\n"}), ("tool", {"tool.py.in": ""}), ("timeit", {}),
], ids=["declared-dependency", "gitignore", "build-rule", "standard-library"])
def test_a_module_something_else_provides_stays_gone(tmp_path, capsys, module, added):
    root = _tree(tmp_path, f"Run `python -m {module}`.\n", f"{module}.py")
    base = _base(capsys, root)
    _delete(root, f"{module}.py")
    _write(root, added)
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and data["baseline"]["n_gone"] == 1


@pytest.mark.parametrize(("module", "files", "failed"), [
    ("http.repo_tool", ("http/__init__.py", "http/repo_tool.py"), 1),
    ("http", ("http/__init__.py", "http/__main__.py"), 1),
    ("timeit.repo_tool", ("timeit/__init__.py", "timeit/repo_tool.py"), 1),
    ("http.server", ("http/__init__.py", "http/server.py"), 0),
    ("sqlite3", ("sqlite3/__init__.py", "sqlite3/__main__.py"), 0),
], ids=["no-such-submodule", "package-with-no-main", "below-a-plain-module", "submodule", "package-with-a-main"])
def test_the_standard_library_explains_only_a_module_it_can_run(tmp_path, capsys, module, files, failed):
    root = _tree(tmp_path, f"Run `python -m {module}`.\n", *files)
    base = _base(capsys, root)
    _delete(root, module.partition(".")[0])
    code, data = _gate(capsys, root, base)
    assert code == failed and _counts(data) == (failed, 0, 0)
    assert [c.get("match") for c in data["claims"]] == [files[-1]] * failed


@pytest.mark.parametrize(("file", "module", "template"), [
    ("build/tool.py", "build.tool", "tool.py.in"), ("src/build/tool.py", "build.tool", "src/tool.py.in"),
], ids=["root", "src-root"])
def test_a_module_a_build_writes_stays_gone_with_no_path_claim_before_it(tmp_path, capsys, file, module, template):
    root = _tree(tmp_path, f"Run `python -m {module}`.\n", file)
    base = _base(capsys, root)
    _delete(root, file)
    output = template.removesuffix(".in")
    _write(root, {template: "", "CMakeLists.txt": f"configure_file({template} {output})\n"})
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and data["baseline"]["n_gone"] == 1


@pytest.mark.parametrize(("guidance", "source", "added"), [
    ("Run `cmake -S . -B build`.\n", "CMakeLists.txt", {".gitignore": "/CMakeLists.txt\n"}),
    ("Run `cmake -S. -Bbuild`.\n", "CMakeLists.txt", {"CMakeLists.txt.in": ""}),
    ("```bash\ncd sub\ncmake -S .\n```\n", "sub/CMakeLists.txt", {".gitignore": "/sub/CMakeLists.txt\n"}),
    ("```bash\ncd sub\ncmake -S build/gen\n```\n", "sub/build/gen/CMakeLists.txt", {"sub/in.txt": "", "sub/CMakeLists.txt": "configure_file(in.txt gen/CMakeLists.txt)\n"}),
    ("Run `cmake -S tool`.\n", "tool/CMakeLists.txt", {"pyproject.toml": PYPROJECT}),
    ("```bash\ncd sub\ncmake -S tool\n```\n", "sub/tool/CMakeLists.txt", {"pyproject.toml": PYPROJECT}),
], ids=["gitignore", "template", "gitignore-after-cd", "build-rule-below-the-cd", "declared-dependency", "declared-dependency-after-cd"])
def test_a_cmake_source_something_else_provides_stays_gone(tmp_path, capsys, guidance, source, added):
    root = _tree(tmp_path, guidance, "CMakeLists.txt", source, "sub/keep.txt")  # the root file turns the adapter on
    base = _base(capsys, root)
    _delete(root, *{"CMakeLists.txt", source})
    _write(root, added)
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and data["baseline"]["n_gone"] == 1


@pytest.mark.parametrize(("module", "source", "added"), [
    ("pkg.gen", "pkg/gen.py", {".gitignore": "/pkg/gen.py\n"}),
    ("pkg.gen", "src/pkg/gen.py", {"src/pkg/gen.py.in": ""}),
    ("pkg.gen", "pkg/gen/__init__.py", {".gitignore": "/pkg/gen/__init__.py\n"}),
    ("build.tool", "build/tool.py", {"tool.py.in": "", "CMakeLists.txt": "configure_file(tool.py.in tool.py)\n"}),
], ids=["gitignore", "template-below-src", "package", "build-rule"])
def test_a_pyargs_module_of_an_adapter_that_is_off_stays_gone_when_something_provides_it(tmp_path, capsys, module, source, added):
    root = _tree(tmp_path, f"Run `pytest --pyargs {module}`.\n", "conftest.py", "pkg/__init__.py", "src/pkg/__init__.py", source)
    base = _base(capsys, root)
    _delete(root, source, "conftest.py")
    _write(root, added)
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and data["claims"] == [] and data["baseline"]["n_gone"] == 1


@pytest.mark.parametrize(("to", "rule", "failed"), [("sub", "/pkg/gen.py\n", 1), ("sub", "/sub/pkg/gen.py\n", 0), ("$BUILD", "/pkg/gen.py\n", 0)],
                         ids=["another-directory", "below-the-cd", "unfollowable-cd-keeps-the-ancestors"])
def test_a_pyargs_module_after_a_cd_is_explained_only_by_a_rule_below_it(tmp_path, capsys, to, rule, failed):
    root = _tree(tmp_path, f"```bash\ncd {to}\npytest --pyargs pkg.gen\n```\n", "conftest.py", "sub/pkg/__init__.py", "sub/pkg/gen.py")
    base = _base(capsys, root)
    _delete(root, "sub/pkg/gen.py", "conftest.py")
    _write(root, {".gitignore": rule})
    code, data = _gate(capsys, root, base)
    assert code == failed and _counts(data) == (failed, 0, 0)
    assert [c.get("match") for c in data["claims"]] == ["sub/pkg/gen.py"] * failed


@pytest.mark.parametrize("guidance", ["Run `cmake -S sub`.\n", "```bash\ncd sub\ncmake -S .\n```\n", "Run `cmake -S ..`, then `cmake -S sub`.\n"],
                         ids=["from-the-root", "after-cd", "after-a-source-outside-the-tree"])
def test_a_cmake_source_nothing_explains_still_fails(tmp_path, capsys, guidance):
    root = _tree(tmp_path, guidance, "CMakeLists.txt", "sub/CMakeLists.txt", "sub/keep.txt")
    base = _base(capsys, root)
    _delete(root, "CMakeLists.txt", "sub/CMakeLists.txt")
    _write(root, {".gitignore": "/other/\n"})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0) and data["claims"][-1]["match"] == "sub/CMakeLists.txt"


def test_a_module_that_moved_to_another_import_root_is_judged_as_before(tmp_path, capsys):
    root = _tree(tmp_path, RUN, "tool.py")
    base = _base(capsys, root)
    _delete(root, "tool.py")
    _write(root, {"src/tool.py": ""})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0) and "resolves now to src/tool.py" in data["claims"][0]["why"]


def test_a_command_moved_after_a_cd_the_scan_cannot_follow_does_not_fail_while_the_file_is_held(tmp_path, capsys):
    root = _tree(tmp_path, "```bash\npython -m tool\n```\n", "tool.py")
    base = _base(capsys, root)
    _write(root, {"AGENTS.md": "```bash\ncd $BUILD\npython -m tool\n```\n"})
    code, data = _gate(capsys, root, base)
    assert code == 0 and data["claims"] == [] and data["baseline"]["n_gone"] == 1


@pytest.mark.parametrize("deleted", ["tool.py", "sub/tool.py"])
def test_two_mentions_pair_by_place_and_only_the_one_whose_file_is_gone_fails(tmp_path, capsys, deleted):
    root = _tree(tmp_path, "```bash\npython -m tool\ncd sub\npython -m tool\n```\n", "tool.py", "sub/tool.py", "sub/keep.txt")
    base = _base(capsys, root)
    _delete(root, deleted)
    code, data = _gate(capsys, root, base)
    first = deleted == "tool.py"
    assert code == 1 and _counts(data) == (1, 0, 0)
    assert _places(data) == [(2, "tool", "fail_regressed" if first else "ok"), (4, "tool", "ok" if first else "fail_regressed")]


def _three(first: str = "", name: str = "tool") -> str:
    """Three fences that run ``name``: after ``first``, after ``cd sub`` and after ``cd other``."""
    return "\n".join(f"```bash\n{pre}python -m {name}\n```\n" for pre in (first, "cd sub\n", "cd other\n"))


def _three_files(name: str = "tool") -> tuple[str, ...]:
    return f"{name}.py", f"sub/{name}.py", "sub/keep.txt", f"other/{name}.py"


def test_a_note_that_stays_gone_keeps_its_place_so_the_claims_after_it_pair_as_before(tmp_path, capsys):
    root = _tree(tmp_path, _three(), *_three_files())
    base = _base(capsys, root)
    _delete(root, "sub/tool.py")
    _write(root, {"AGENTS.md": _three("cd $BUILD\n")})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0)
    assert _places(data) == [(8, "tool", "fail_regressed"), (13, "tool", "ok")]
    assert [(c["line"], c["claim"]) for c in data["baseline"]["gone"]] == [(2, "tool")]


def test_a_standard_library_module_whose_file_is_gone_keeps_its_place(tmp_path, capsys):
    root = _tree(tmp_path, _three(name="timeit"), *_three_files("timeit"))
    base = _base(capsys, root)
    _delete(root, "sub/timeit.py")
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0)
    assert _places(data) == [(2, "timeit", "ok"), (12, "timeit", "ok")]
    assert [(c["line"], c["claim"]) for c in data["baseline"]["gone"]] == [(7, "timeit")]


@pytest.mark.parametrize("title", ["", "# Title\n\n"], ids=["lines-unchanged", "lines-moved"])
@pytest.mark.parametrize(("deleted", "last"), [((), "ok"), (("other/tool.py",), "fail_regressed")], ids=["unchanged", "one-deleted"])
def test_a_mention_omitted_in_both_scans_takes_no_place(tmp_path, capsys, deleted, last, title):
    guidance = _three("cd $BUILD\n")
    root = _tree(tmp_path, guidance, *_three_files(), "other/keep.txt")
    base = _base(capsys, root)
    _delete(root, *deleted)
    _write(root, {"AGENTS.md": title + guidance})
    code, data = _gate(capsys, root, base)
    assert code == len(deleted) and _counts(data) == (len(deleted), 0, 0)
    assert [c["status"] for c in data["claims"]] == ["ok", last]
    assert (data["baseline"]["n_added"], data["baseline"]["n_gone"]) == (0, 0)


@pytest.mark.parametrize("title", ["", "# Title\n\n"], ids=["lines-unchanged", "lines-moved"])
def test_a_deleted_module_still_fails_when_the_guidance_gained_a_mention_that_resolves(tmp_path, capsys, title):
    root = _tree(tmp_path, "```bash\npython -m tool\n```\n", "tool.py", "sub/keep.txt")
    base = _base(capsys, root)
    _delete(root, "tool.py")
    _write(root, {"AGENTS.md": title + "```bash\npython -m tool\ncd sub\npython -m tool\n```\n", "sub/tool.py": ""})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0)
    assert [c["status"] for c in data["claims"]] == ["fail_regressed", "ok"]


@pytest.mark.parametrize(("before", "after", "deleted"), [
    ("python -m tool\ncd sub\npython -m tool\n", "python -m tool\ncd sub\n# then\npython -m tool\n", "sub/tool.py"),
    ("(cd sub && python -m tool) && python -m tool\n", "(cd sub && python -m tool)\npython -m tool\n", "tool.py"),
], ids=["a-line-between", "one-line-split"])
def test_a_deleted_module_still_fails_when_the_guidance_changed_between_two_mentions(tmp_path, capsys, before, after, deleted):
    root = _tree(tmp_path, f"```bash\n{before}```\n", "tool.py", "sub/tool.py", "sub/keep.txt")
    base = _base(capsys, root)
    _delete(root, deleted)
    _write(root, {"AGENTS.md": f"```bash\n{after}```\n"})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0)
    assert sorted(c["status"] for c in data["claims"]) == ["fail_regressed", "ok"]


def test_two_mentions_on_one_line_keep_the_order_of_the_scan(tmp_path, capsys):
    root = _tree(tmp_path, "```bash\n(cd sub && python -m tool) && python -m tool\n```\n", "tool.py", "sub/tool.py", "sub/keep.txt")
    base = _base(capsys, root)
    _delete(root, "tool.py")
    data = _gate(capsys, root, base)[1]
    assert [(c["status"], c["match"]) for c in data["claims"]] == [("ok", "sub/tool.py"), ("fail_regressed", "tool.py")]


OTHER_FIRST = "(cd other && python -m tool) && python -m tool\n"


@pytest.mark.parametrize("title", ["", "# Title\n\n"], ids=["lines-unchanged", "lines-moved"])
@pytest.mark.parametrize("line", [OTHER_FIRST, "python -m tool && (cd other && python -m tool)\n"], ids=["explained-first", "explained-last"])
def test_a_mention_omitted_in_both_scans_on_the_same_line_takes_no_place(tmp_path, capsys, line, title):
    guidance = f"```bash\n{line}```\n"
    root = _write(_tree(tmp_path, guidance, "tool.py", "other/keep.txt"), {".gitignore": "/other/tool.py\n"})
    base = _base(capsys, root)
    _write(root, {"AGENTS.md": title + guidance})
    code, data = _gate(capsys, root, base)
    assert code == 0 and (data["baseline"]["n_added"], data["baseline"]["n_gone"]) == (0, 0)
    assert OMITTED not in [c["status"] for c in data["claims"]]
    _delete(root, "tool.py")
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0) and [(c["status"], c["match"]) for c in data["claims"]] == [("fail_regressed", "tool.py")]


def test_a_mention_on_the_same_line_takes_the_baseline_claim_whose_file_it_tried(tmp_path, capsys):
    root = _tree(tmp_path, "```bash\n(cd other && python -m tool) && (cd $BUILD && python -m tool)\n```\n", "other/tool.py")
    base = _base(capsys, root)
    _delete(root, "other/tool.py")
    _write(root, {".gitignore": "/other/tool.py\n", "other/keep.txt": ""})
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and data["claims"] == [] and data["baseline"]["n_gone"] == 1


def test_a_directory_claim_put_back_is_gone_when_a_file_takes_the_directorys_name(tmp_path, capsys):
    root = _tree(tmp_path, "Run `pytest data/set@v2/`.\n", "conftest.py", "data/set@v2/x.py")
    base = _base(capsys, root)
    _delete(root, "conftest.py", "data/set@v2")
    _write(root, {"data/set@v2": ""})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0) and [(c["status"], c["match"]) for c in data["claims"]] == [("fail_regressed", "data/set@v2")]


def test_a_directory_claim_put_back_is_held_by_a_link_to_a_directory(tmp_path, capsys):
    root = _tree(tmp_path, "Run `pytest data/set@v2/`.\n", "conftest.py", "data/set@v2/x.py")
    base = _base(capsys, root)
    _delete(root, "conftest.py", "data/set@v2")
    _write(root, {"AGENTS.md": "```bash\ncd other && pytest data/set@v2/\n```\n", "other/keep.txt": "", "real/x.py": ""})
    (root / "data" / "set@v2").symlink_to("../real", target_is_directory=True)  # from other/ the command misses, so the baseline's directory is checked
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and data["claims"] == []


def test_an_adapter_that_is_off_keeps_the_file_each_mention_on_a_line_tried(tmp_path, capsys):
    guidance = "```bash\n(cd other && pytest data/set@v2) && (cd sub && pytest data/set@v2)\n```\n"
    root = _tree(tmp_path, guidance, "conftest.py", "other/data/set@v2", "sub/keep.txt")
    base = _base(capsys, root)
    _delete(root, "conftest.py", "other/data/set@v2")
    _write(root, {".gitignore": "/other/data/set@v2\n", "other/keep.txt": ""})
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 0, 0) and data["claims"] == [] and data["baseline"]["n_gone"] == 1


def test_mentions_past_the_claims_of_their_line_take_no_place_from_a_later_line(tmp_path, capsys):
    line = "(cd a && python -m tool) && (cd b && python -m tool) && python -m tool\n"
    root = _tree(tmp_path, f"```bash\n{line}python -m tool\n```\n", "tool.py", "a/keep.txt", "b/keep.txt")
    base = _base(capsys, root)
    code, data = _gate(capsys, root, base)
    assert code == 0 and (data["baseline"]["n_added"], data["baseline"]["n_gone"]) == (0, 0)


def test_a_baseline_claim_with_no_match_goes_to_the_mention_on_its_line_that_nothing_explains(tmp_path, capsys):
    root = _write(_tree(tmp_path, f"```bash\n{OTHER_FIRST}```\n", "tool.py", "other/keep.txt"), {".gitignore": "/other/tool.py\n"})
    base = _base(capsys, root)
    report = json.loads(base.read_text(encoding="utf-8"))
    claim, = report["claims"]
    claim["status"] = "fail_regressed"  # as a later report holds a guess with one match that stopped resolving
    del claim["match"]
    base.write_text(json.dumps(report), encoding="utf-8")
    _delete(root, "tool.py")
    code, data = _gate(capsys, root, base)
    assert code == 0 and _counts(data) == (0, 1, 0) and [c["status"] for c in data["claims"]] == ["fail_regressed"]


def test_a_word_of_a_command_whose_adapter_is_off_keeps_its_place_on_the_line(tmp_path, capsys):
    root = _tree(tmp_path, "Run `pytest --pyargs nopkg mypkg`, then see `keep.txt`.\n", "mypkg/__init__.py", "conftest.py")
    base = _base(capsys, root)
    _delete(root, "mypkg", "conftest.py")
    assert _places(_gate(capsys, root, base)[1]) == [(1, "mypkg", "fail_regressed"), (1, "keep.txt", "ok")]


def test_a_new_mention_beyond_those_of_the_baseline_does_not_fail(tmp_path, capsys):
    root = _tree(tmp_path, RUN, "tool.py")
    base = _base(capsys, root)
    _delete(root, "tool.py")
    _write(root, {"AGENTS.md": RUN + "\n" + RUN})
    assert _counts(_gate(capsys, root, base)[1]) == (1, 0, 0)


def test_a_claim_put_back_spends_its_baseline_occurrence_so_a_second_mention_does_not_fail(tmp_path, capsys):
    root = _tree(tmp_path, "```bash\npython -m tool\n```\n", "tool.py", "sub/tool/env.py")
    base = _base(capsys, root)
    _delete(root, "tool.py")
    _write(root, {"AGENTS.md": "```bash\npython -m tool\ncd sub\npython -m tool\n```\n"})
    code, data = _gate(capsys, root, base)
    assert code == 1 and _counts(data) == (1, 0, 0)
    assert _places(data) == [(2, "tool", "fail_regressed"), (4, "tool", "unresolved")]


def test_a_later_mention_takes_the_baseline_occurrence_no_claim_put_back_holds(tmp_path, capsys):
    one, two = "python -m tool\ncd sub\npython -m tool\n", "cd ..\ncd other\npython -m tool\n"
    root, static = _tree(tmp_path, f"```bash\n{one}```\n", "tool.py", "sub/tool.py", "sub/keep.txt", "other/tool/env.py"), tmp_path / "static.json"
    base = _base(capsys, root)
    _delete(root, "tool.py", "sub/tool.py")
    _write(root, {"AGENTS.md": f"```bash\n{one}{two}```\n"})
    own = {"file": "AGENTS.md", "line": 4, "kind": "script_path", "claim": "tool", "status": "unresolved_external", "why": "built by the image"}
    static.write_text(json.dumps({"schema": "repo_static.v1", "claims": [own]}), encoding="utf-8")
    code, data = _gate(capsys, root, base, "--static", str(static))
    assert code == 1 and _counts(data) == (2, 0, 0)
    assert [(c["line"], c["status"], c.get("match")) for c in data["claims"]] == [
        (2, "fail_regressed", "tool.py"), (4, "unresolved_external", None), (7, "fail_regressed", "sub/tool.py")]


def test_a_claim_the_repositorys_own_output_replaces_does_not_come_back(tmp_path, capsys):
    root, static = _tree(tmp_path, RUN, "tool.py"), tmp_path / "static.json"
    base = _base(capsys, root)
    _delete(root, "tool.py")
    own = {"file": "AGENTS.md", "line": 1, "kind": "module", "claim": "tool", "status": "ok", "why": "installed by the image"}
    static.write_text(json.dumps({"schema": "repo_static.v1", "claims": [own]}), encoding="utf-8")
    code, data = _gate(capsys, root, base, "--static", str(static))
    assert code == 0 and [(c["source"], c["status"]) for c in data["claims"]] == [("repository", "ok")]


SITES = {
    "action-span": ("See `data/set@v2`.\n", ("data/set@v2", "data/keep.txt"), "data/set@v2"),
    "action-script": ("```bash\nbash data/set@v2\n```\n", ("data/set@v2", "data/keep.txt"), "data/set@v2"),
    "action-requirements": ("Run `pip install -r data/set@v2`.\n", ("data/set@v2", "data/keep.txt"), "data/set@v2"),
    "action-pytest": ("Run `pytest data/set@v2`.\n", ("data/set@v2", "conftest.py"), "data/set@v2"),
    "suffix-pair": ("See `lib32/64`.\n", ("lib32/64",), "lib32"),
    "last-test-file": ("Run `pytest tests/test_x.py`.\n", ("tests/test_x.py", "tests/data.txt"), "tests/test_x.py"),
    "last-test-file-by-name": ("Run `python -m pytest test_x.py`.\n", ("tests/test_x.py", "tests/data.txt"), "tests/test_x.py"),
    "root-cmakelists": ("Run `cmake -S . -B build`.\n", ("CMakeLists.txt",), "CMakeLists.txt"),
    "attached-cmake-source": ("Run `cmake -S. -Bbuild`.\n", ("CMakeLists.txt",), "CMakeLists.txt"),
    "pyargs-directory": ("Run `pytest --pyargs mypkg`.\n", ("mypkg/__init__.py", "conftest.py"), "mypkg"),
}


@pytest.mark.parametrize("site", list(SITES))
def test_every_other_claim_the_scan_gives_only_while_its_file_exists_fails_and_is_known_next(tmp_path, capsys, site):
    guidance, files, deleted = SITES[site]
    root, second = _tree(tmp_path, guidance, *files), tmp_path / "second.json"
    base = _base(capsys, root)
    _delete(root, deleted)
    code, data = _gate(capsys, root, base, "--out", str(second))
    assert code == 1 and _counts(data) == (1, 0, 0)
    code, data = _gate(capsys, root, second)
    assert code == 0 and _counts(data) == (0, 1, 0)


def test_an_adapter_the_manifest_leaves_out_brings_no_claim_back(tmp_path, capsys):
    root = _tree(tmp_path, "Run `pytest tests/test_x.py`.\n", "tests/test_x.py", "Makefile")
    base = _base(capsys, root)
    _delete(root, "tests")
    manifest = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance: {instructions: all}\nbuild_systems: [make]\n"
    _write(root, {"repo.yaml": manifest})
    code, data = _gate(capsys, root, base, "--manifest", "repo.yaml")
    assert code == 0 and data["claims"] == [] and data["baseline"]["n_gone"] == 1


def test_words_the_scan_reads_as_no_path_and_installed_modules_give_nothing_with_a_baseline(tmp_path, capsys):
    root = _tree(tmp_path, "Run `pytest ~/a@b/c`, `python -m pip list`, `python -m venv x`, `python -m http.server` and use `actions/checkout@v4`.\n", "conftest.py")
    alone = _scan(capsys, root)[1]
    code, data = _gate(capsys, root, _base(capsys, root))
    assert code == 0 and alone["claims"] == data["claims"] == [] and data["baseline"]["n_gone"] == 0
