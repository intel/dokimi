# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1719: a path that starts with a dependency ``pyproject.toml`` declares says so, and ``dependencies = "ignore"`` settles it.

Each test cites the line of ``docs/repo-evaluation-contract.md`` it checks: the ``dependencies`` paragraph of the path
claims, and the ``.dokimi/scan.toml`` entry that holds ``dependencies``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dokimi.repos.l0 import braces
from dokimi.repos.l0.config import apply_config, parse_config
from dokimi.repos.l0.core import Claim
from dokimi.repos.l0.dependencies import recorded
from tests.scan_toml_helpers import by_claim, scan, write_tree

PYPROJECT = '[build-system]\nrequires = ["setuptools", "numpy>=2"]\n\n[project]\nname = "x"\nversion = "0"\ndependencies = ["numpy >=1.26.4"]\n'
AGENTS = ("### Notes\n\n- `pkg/tests` adapts NumPy's `numpy/random/tests`; the templates come from `numpy/_build_utils`.\n"
          "- Not a dependency: `scipy/stats`.\n")
TREE = {"pyproject.toml": PYPROJECT, "pkg/__init__.py": "x = 1\n", "pkg/tests/test_x.py": "def test_x(): pass\n", "AGENTS.md": AGENTS}
NOTE = "numpy is a dependency declared in pyproject.toml ([project].dependencies), so this is likely a path in that package"
DEP = {"name": "numpy", "source": "pyproject.toml", "table": "[project].dependencies"}


def _claims(capsys, root: Path, files: dict[str, str], toml: str | None = None, *flags: str) -> dict[str, Any]:
    return scan(capsys, write_tree(root, files), toml, *flags)[1]["data"]


def _one(capsys, tmp_path: Path, pyproject: str | None, line: str = "`numpy/random/tests`") -> dict[str, Any]:
    files = {"AGENTS.md": f"- {line}\n", "pkg/a.py": ""} | ({} if pyproject is None else {"pyproject.toml": pyproject})
    return by_claim(_claims(capsys, tmp_path, files))[line.strip("`")]


def test_a_path_that_starts_with_a_declared_dependency_names_it(tmp_path, capsys):
    # contract: "the reason ends with `numpy is a dependency declared in pyproject.toml (...)`" and the claim carries `dependency`
    claims = by_claim(_claims(capsys, tmp_path, TREE))
    for path in ("numpy/random/tests", "numpy/_build_utils"):
        assert claims[path]["status"] == "unresolved"
        assert claims[path]["why"] == f"tried {path}; {NOTE}"
        assert claims[path]["dependency"] == DEP
    assert claims["scipy/stats"]["why"] == "tried scipy/stats" and "dependency" not in claims["scipy/stats"]
    assert claims["pkg/tests"]["status"] == "ok" and "dependency" not in claims["pkg/tests"]


@pytest.mark.parametrize("pyproject, table", [
    ('[project]\nname = "x"\noptional-dependencies = {test = ["numpy"]}\n', "[project.optional-dependencies].test"),
    ('[build-system]\nrequires = ["numpy"]\n', "[build-system].requires"),
    ('[project]\nname = "x"\ndependencies = ["numpy"]\n[build-system]\nrequires = ["numpy"]\n', "[project].dependencies"),
    ('[project]\nname = "x"\ndependencies = ["numpy"]\n[project.optional-dependencies]\ndoc = ["numpy"]\n', "[project].dependencies"),
    ('[project.optional-dependencies]\nb = ["numpy"]\na = ["numpy"]\n[build-system]\nrequires = ["numpy"]\n',
     "[project.optional-dependencies].b"),
])
def test_each_declaring_table_is_read_and_the_first_in_order_is_named(tmp_path, capsys, pyproject, table):
    # contract: "`[project].dependencies`, each list of `[project.optional-dependencies]` and `[build-system].requires`, in that order"
    claim = _one(capsys, tmp_path, pyproject)
    assert claim["dependency"]["table"] == table
    assert f"({table})" in claim["why"]


@pytest.mark.parametrize("requirement, path", [
    ("Scikit_Learn>=1", "scikit-learn/x"), ("scikit-learn", "Scikit_Learn/x"), ("ruamel.yaml", "ruamel-yaml/x"),
    ("ruamel-yaml", "ruamel.yaml/x"), ("a__b..c", "a-b-c/x")])
def test_names_are_compared_as_pep_503_normalizes_them(tmp_path, capsys, requirement, path):
    # contract: "both names compared as PEP 503 normalizes a project name"
    claim = _one(capsys, tmp_path, f'[project]\nname = "x"\ndependencies = ["{requirement}"]\n', f"`{path}`")
    assert claim["dependency"]["name"] == requirement.split(">")[0]


@pytest.mark.parametrize("requirement", [
    "numpy[extra,more] >=1", "numpy (>=1)", "numpy; python_version < '3.12'", "numpy @ https://example.org/numpy.whl",
    "numpy==1.*", "numpy~=1.2", "numpy!=1", "numpy<2,>=1", "  numpy  "])
def test_a_requirement_with_extras_a_marker_or_a_url_is_read_by_its_name(tmp_path, capsys, requirement):
    # contract: "the name of a requirement is read as PEP 508 words it, before extras, a version, a marker or a url"
    claim = _one(capsys, tmp_path, f'[project]\nname = "x"\ndependencies = [{requirement!r}]\n')
    assert claim["dependency"]["name"] == "numpy"


@pytest.mark.parametrize("pyproject", [
    "not = [toml", "", "[project]\ndependencies = 'numpy'\n", "[project]\ndependencies = [1, 2]\n",
    "[project]\ndependencies = [['numpy']]\n", "[project]\ndependencies = {numpy = 1}\n", "[project]\noptional-dependencies = ['numpy']\n",
    "[project]\noptional-dependencies = {a = 'numpy'}\n", "[build-system]\nrequires = 'numpy'\n", "project = 'numpy'\n",
    "[build-system]\nrequires = [3, 'numpy$', '-numpy', 'numpy x', '', 'numpy.']\n", "[project]\ndependencies = ['numpy']\n[project]\n"])
def test_a_broken_or_wrong_shaped_pyproject_leaves_the_verdict(tmp_path, capsys, pyproject):
    # contract: "a `pyproject.toml` that is missing, not TOML or of the wrong shape, and a requirement that is no name, are skipped"
    claim = _one(capsys, tmp_path, pyproject)
    assert claim["status"] == "unresolved" and claim["why"] == "tried numpy/random/tests" and "dependency" not in claim


def test_a_pyproject_nested_too_deep_to_parse_leaves_the_verdict(tmp_path, capsys):
    # contract: "a `pyproject.toml` that is ... not TOML ... [is] skipped": a deep nesting does not stop the scan
    claim = _one(capsys, tmp_path, "x = " + "[" * 10000 + "]" * 10000 + '\n[project]\ndependencies = ["numpy"]\n')
    assert claim["status"] == "unresolved" and claim["why"] == "tried numpy/random/tests" and "dependency" not in claim


def test_a_pyproject_holding_an_integer_past_the_digit_limit_leaves_the_verdict(tmp_path, capsys):
    # contract: "a `pyproject.toml` that is ... not TOML ... [is] skipped": a 5000-digit integer does not stop the scan (#2173)
    claim = _one(capsys, tmp_path, "n = " + "9" * 5000 + '\n[project]\ndependencies = ["numpy"]\n', "`numpy/random/x.py`")
    assert claim["status"] == "unresolved" and claim["why"] == "tried numpy/random/x.py" and "dependency" not in claim


def test_a_string_where_a_list_of_requirements_belongs_is_not_read_letter_by_letter(tmp_path, capsys):
    # contract: "a `pyproject.toml` that is ... of the wrong shape ... [is] skipped"
    claim = _one(capsys, tmp_path, '[project]\ndependencies = "numpy"\n', "`n/x`")
    assert claim["status"] == "unresolved" and claim["why"] == "tried n/x" and "dependency" not in claim


def test_an_extra_that_names_the_project_itself_does_not_hide_its_stale_paths(tmp_path, capsys):
    # contract: "the project's own `[project].name` is not a dependency"
    pyproject = '[project]\nname = "My_Pkg"\n[project.optional-dependencies]\nall = ["my-pkg[cli]"]\ncli = ["click"]\n'
    files = {"pyproject.toml": pyproject, "src/my_pkg/__init__.py": "", "src/my_pkg/core.py": "",
             "AGENTS.md": "- `my_pkg/core.py`\n- `my_pkg/gone.py`\n- `click/x.py`\n"}
    claims = by_claim(_claims(capsys, tmp_path, files, 'dependencies = "ignore"\n'))
    assert claims["my_pkg/gone.py"]["status"] == "unresolved" and claims["my_pkg/gone.py"]["why"] == "tried my_pkg/gone.py"
    assert "dependency" not in claims["my_pkg/gone.py"] and claims["my_pkg/core.py"]["status"] == "ok_suffix"
    assert claims["click/x.py"]["status"] == "unresolved_ignored" and claims["click/x.py"]["dependency"]["name"] == "click"


def test_no_pyproject_leaves_the_verdict(tmp_path, capsys):
    # contract: "a tree without `pyproject.toml` ... keeps the reason of any other unresolved path"
    claim = _one(capsys, tmp_path, None)
    assert claim["status"] == "unresolved" and claim["why"] == "tried numpy/random/tests" and "dependency" not in claim


def test_a_pyproject_that_is_not_utf8_leaves_the_verdict(tmp_path, capsys):
    # contract: "a `pyproject.toml` that is ... unreadable ... is skipped"
    write_tree(tmp_path, {"AGENTS.md": "- `numpy/random/tests`\n"})
    (tmp_path / "pyproject.toml").write_bytes(b"[project]\ndependencies = ['numpy']\n\xff\xfe\n")
    claim = by_claim(scan(capsys, tmp_path, None)[1]["data"])["numpy/random/tests"]
    assert claim["why"] == "tried numpy/random/tests" and "dependency" not in claim


def test_only_the_pyproject_at_the_root_is_read(tmp_path, capsys):
    # contract: "`pyproject.toml` at the root of the tree"
    files = {"AGENTS.md": "- `numpy/random/tests`\n", "sub/pyproject.toml": PYPROJECT, "sub/a.py": ""}
    assert "dependency" not in by_claim(_claims(capsys, tmp_path, files))["numpy/random/tests"]


def test_a_directory_of_the_tree_with_the_name_keeps_the_verdict(tmp_path, capsys):
    # contract: "A path whose first part is a directory or file of the tree is judged as any other path"
    files = {**TREE, "numpy/__init__.py": "", "numpy/random/__init__.py": ""}
    claims = by_claim(_claims(capsys, tmp_path, files))
    assert claims["numpy/random/tests"]["status"] == "fail" and claims["numpy/random/tests"]["why"].startswith("numpy/random/ exists")
    assert "dependency" not in claims["numpy/random/tests"]
    assert claims["numpy/_build_utils"]["why"] == "numpy/ exists but numpy/_build_utils does not"


def test_a_directory_of_the_tree_at_the_files_own_base_keeps_the_verdict(tmp_path, capsys):
    # contract: "A path whose first part is a directory or file of the tree" at any base the path is tried from
    files = {**TREE, "pkg/numpy/x.py": "", "pkg/AGENTS.md": "- `numpy/random/tests`\n"}
    claims = _claims(capsys, tmp_path, files)["claims"]
    inner = next(c for c in claims if c["file"] == "pkg/AGENTS.md")
    assert "dependency" not in inner
    outer = next(c for c in claims if c["file"] == "AGENTS.md" and c["claim"] == "numpy/random/tests")
    assert outer["dependency"] == DEP


def test_a_nested_guidance_file_names_the_dependency_when_no_base_has_the_directory(tmp_path, capsys):
    # contract: "a path starts with a dependency ... at any base the path is tried from"
    files = {"pyproject.toml": PYPROJECT, "pkg/AGENTS.md": "- `numpy/random/tests`\n", "pkg/a.py": ""}
    claim = _claims(capsys, tmp_path, files)["claims"][0]
    assert claim["dependency"] == DEP and claim["why"].startswith("tried ") and f"; {NOTE}" in claim["why"]


def test_a_gitignored_path_keeps_the_gitignore_reason_and_gets_no_dependency(tmp_path, capsys):
    # contract: "a path a `.gitignore` rule made `unresolved` keeps that reason and has no `dependency`"
    files = {**TREE, ".gitignore": "numpy/\n"}
    claim = by_claim(_claims(capsys, tmp_path, files))["numpy/random/tests"]
    assert claim["gitignore"] == ".gitignore:1 (`numpy/`)" and "dependency" not in claim and "is a dependency" not in claim["why"]


def test_a_fail_claim_is_not_touched(tmp_path, capsys):
    # contract: "A `fail` claim is not touched"
    files = {**TREE, "pkg/AGENTS.md": "- `pkg/tests/gone.py`\n"}
    data = _claims(capsys, tmp_path, files, 'dependencies = "ignore"\n')
    claim = by_claim(data)["pkg/tests/gone.py"]
    assert claim["status"] == "fail" and "dependency" not in claim


def test_the_ignore_policy_settles_each_dependency_claim_and_counts_it(tmp_path, capsys):
    # contract: "`dependencies = "ignore"` makes each such claim `unresolved_ignored`"
    _, doc = scan(capsys, write_tree(tmp_path, TREE), 'dependencies = "ignore"\n')
    data, claims = doc["data"], by_claim(doc["data"])
    for path in ("numpy/random/tests", "numpy/_build_utils"):
        assert claims[path]["status"] == "unresolved_ignored"
        assert claims[path]["why"] == ('ignored by .dokimi/scan.toml (`dependencies = "ignore"`): numpy is a dependency '
                                       f"declared in pyproject.toml; was: tried {path}; {NOTE}")
    assert claims["scipy/stats"]["status"] == "unresolved"
    assert data["counts"]["ignored"] == 2 and data["counts"]["unresolved"] == 3 and data["incomplete"] is False  # as for `gitignored`
    assert doc["summary"]["claims"]["ignored"] == 2


def test_the_ignore_reason_names_the_scan_toml_that_was_read(tmp_path, capsys):
    # contract: "a reason that begins `ignored by` and the path of the `scan.toml` read"
    _, doc = scan(capsys, write_tree(tmp_path, {**TREE, ".github/dokimi/scan.toml": 'dependencies = "ignore"\n'}), None)
    claim = by_claim(doc["data"])["numpy/random/tests"]
    assert claim["status"] == "unresolved_ignored"
    assert claim["why"].startswith('ignored by .github/dokimi/scan.toml (`dependencies = "ignore"`): numpy is a dependency')


def test_scan_config_lists_the_setting_with_its_hit_count(tmp_path, capsys):
    # contract: "The `scan_config` block lists `dependencies` and `dependencies_hits`"
    block = _claims(capsys, tmp_path, TREE, 'dependencies = "ignore"\n')["scan_config"]
    assert (block["dependencies"], block["dependencies_hits"]) == ("ignore", 2)


@pytest.mark.parametrize("toml", [None, 'dependencies = "unresolved"\n'])
def test_the_default_keeps_a_dependency_claim_unresolved(tmp_path, capsys, toml):
    # contract: "`dependencies = "unresolved"` (the default) leaves such a claim `unresolved`, with the note"
    data = _claims(capsys, tmp_path, TREE, toml)
    claims = by_claim(data)
    assert [claims[c]["status"] for c in ("numpy/random/tests", "numpy/_build_utils", "scipy/stats")] == ["unresolved"] * 3
    assert "ignored" not in data["counts"] and data["scan_config"]["dependencies_hits"] == 0
    assert data["scan_config"]["dependencies"] == "unresolved"
    assert claims["numpy/random/tests"]["dependency"] == DEP


@pytest.mark.parametrize("value", ['"bogus"', "true"])
def test_another_value_is_a_config_error_that_drops_the_settings(tmp_path, capsys, value):
    # contract: "Any other value is an error, as for `identifiers`" (and a file with an error discards every setting)
    code, doc = scan(capsys, write_tree(tmp_path, TREE), f'identifiers = "fail"\ndependencies = {value}\n', "--fail-on", "fail")
    data = doc["data"]
    assert data["incomplete"] is True and any("dependencies must be one of unresolved, ignore" in e for e in data["scan_config"]["errors"])
    assert by_claim(data)["numpy/random/tests"]["status"] == "unresolved"
    assert data["scan_config"]["identifiers"] == "unresolved" and code == 1


def test_the_key_is_known_and_a_typo_is_not():
    # contract: "a file with any error (bad TOML, an unknown key ...)"
    assert parse_config('dependencies = "ignore"\n').errors == ()
    assert "unknown key(s) dependency" in parse_config('dependency = "ignore"\n').errors[0]


def test_an_ignore_entry_that_also_matches_is_applied_first_and_counts_for_one_rule_only(tmp_path, capsys):
    # contract: "An `[[ignore]]` entry that also matches a claim is applied first, and a claim counts for that rule only"
    toml = 'dependencies = "ignore"\n[[ignore]]\npattern = "numpy/random/*"\nreason = "numpy tests"\n'
    block = _claims(capsys, tmp_path, TREE, toml)
    claims = by_claim(block)
    assert "`numpy/random/*`: numpy tests" in claims["numpy/random/tests"]["why"]
    assert block["scan_config"]["ignore"][0]["hits"] == 1 and block["scan_config"]["dependencies_hits"] == 1


def test_only_a_framework_claim_still_unresolved_is_settled():
    # contract: "A `fail` claim ... not touched": only the scan's own `unresolved` claims with a `dependency` are settled
    dep = {"name": "numpy", "source": "pyproject.toml", "table": "[project].dependencies"}
    claims = [{"source": s, "status": st, "kind": "path", "claim": f"{s}-{st}", "dependency": dep}
              for s, st in [("framework", "unresolved"), ("repository", "unresolved"), ("framework", "fail")]]
    claims.append({"source": "framework", "status": "unresolved", "kind": "path", "claim": "plain"})
    block = apply_config(claims, parse_config('dependencies = "ignore"\n'))
    assert [c["status"] for c in claims] == ["unresolved_ignored", "unresolved", "fail", "unresolved"]
    assert block["dependencies_hits"] == 1


def test_a_brace_claim_keeps_the_dependency_of_its_alternatives(tmp_path, capsys):
    # contract: "the claim carries `dependency`", a brace claim too
    claim = by_claim(_claims(capsys, tmp_path, {**TREE, "AGENTS.md": "- `numpy/random/{a,b}.py`\n"}))["numpy/random/{a,b}.py"]
    assert claim["status"] == "unresolved" and claim["dependency"] == DEP and claim["why"].startswith("numpy/random/a.py: tried ")


def test_a_literal_configuration_path_of_a_dependency_still_fails(tmp_path, capsys):
    # contract: "a path a `.gitignore` rule ... keeps that reason": the dependency note does not change a verdict other rules give (config path = fail)
    claim = by_claim(_claims(capsys, tmp_path, {**TREE, "AGENTS.md": "- `numpy/config.toml`\n"}, 'dependencies = "ignore"\n'))["numpy/config.toml"]
    assert claim["status"] == "fail" and claim["why"] == "numpy/config.toml does not exist" and "dependency" not in claim


@pytest.mark.parametrize("line", ["`{numpy,scipy}/random/tests`", "`{scipy,numpy}/random/tests`"])
def test_a_brace_claim_with_an_unexplained_alternative_is_not_settled(tmp_path, capsys, line):
    # contract: "a brace claim carries `dependency` only when every alternative that is not `ok` starts with a declared dependency"
    claim = _one(capsys, tmp_path, PYPROJECT + "\n", line)
    assert claim["status"] == "unresolved" and "dependency" not in claim and "scipy/random/tests: tried" in claim["why"]
    data = _claims(capsys, tmp_path, {**TREE, "AGENTS.md": f"- {line}\n"}, 'dependencies = "ignore"\n')
    assert by_claim(data)[line.strip("`")]["status"] == "unresolved" and data["scan_config"]["dependencies_hits"] == 0


@pytest.mark.parametrize("line", ["`{numpy,cache}/tests`", "`{cache,numpy}/tests`"])
@pytest.mark.parametrize("toml", ['gitignored = "ignore"\n', 'dependencies = "ignore"\n', 'gitignored = "ignore"\ndependencies = "ignore"\n'])
def test_a_brace_claim_of_a_dependency_and_a_gitignored_path_is_not_settled_by_one_reason(tmp_path, capsys, line, toml):
    # contract: a brace claim is ignored by a policy only when that policy explains every alternative that is not `ok`
    data = _claims(capsys, tmp_path, {**TREE, ".gitignore": "cache/\n", "AGENTS.md": f"- {line}\n"}, toml)
    claim = by_claim(data)[line.strip("`")]
    assert claim["status"] == "unresolved" and "dependency" not in claim and "gitignore" not in claim and NOTE not in claim["why"]
    assert data["scan_config"]["dependencies_hits"] == data["scan_config"]["gitignored_hits"] == 0


@pytest.mark.parametrize("toml, plain, settled", [('gitignored = "ignore"\n', "{cache,build}/tests", "gitignore"),
                                                   ('dependencies = "ignore"\n', "{numpy,scipy}/tests", "dependency")])
@pytest.mark.parametrize("mixed", ["{cache,numpy}/tests", "{numpy,cache}/tests"])
@pytest.mark.parametrize("first", [True, False])
def test_a_mixed_brace_does_not_unsettle_another_brace_of_the_scan(tmp_path, capsys, toml, plain, settled, mixed, first):
    # contract: a brace claim is ignored by a policy when that policy explains every alternative that is not `ok`, whatever else the scan holds
    pyproject = PYPROJECT.replace('"numpy >=1.26.4"', '"numpy", "scipy"')
    order = [plain, mixed] if first else [mixed, plain]
    files = {**TREE, "pyproject.toml": pyproject, ".gitignore": "cache/\nbuild/\n", "AGENTS.md": "".join(f"- `{c}`\n" for c in order)}
    claims = by_claim(data := _claims(capsys, tmp_path, files, toml))
    assert claims[plain]["status"] == "unresolved_ignored" and settled in claims[plain]
    assert claims[mixed]["status"] == "unresolved" and braces.MIXED in claims[mixed]["why"]
    assert data["scan_config"][f"{toml.split()[0]}_hits"] == 1


@pytest.mark.parametrize("line", ["`{cache,other}/tests`", "`{other,cache}/tests`"])
def test_a_brace_claim_with_a_gitignored_and_an_unexplained_alternative_is_not_settled(tmp_path, capsys, line):
    # contract: as above, for `gitignored = "ignore"` and a path no rule explains
    data = _claims(capsys, tmp_path, {**TREE, ".gitignore": "cache/\n", "AGENTS.md": f"- {line}\n"}, 'gitignored = "ignore"\n')
    assert by_claim(data)[line.strip("`")]["status"] == "unresolved" and data["scan_config"]["gitignored_hits"] == 0


def test_a_brace_claim_whose_alternatives_all_start_with_a_dependency_is_settled(tmp_path, capsys):
    # contract: as above, every alternative that is not `ok` is backed by a declared dependency
    pyproject = PYPROJECT.replace('"numpy >=1.26.4"', '"numpy", "scipy"')
    files = {**TREE, "pyproject.toml": pyproject, "AGENTS.md": "- `{numpy,scipy}/random/tests`\n"}
    data = _claims(capsys, tmp_path, files, 'dependencies = "ignore"\n')
    assert by_claim(data)["{numpy,scipy}/random/tests"]["status"] == "unresolved_ignored" and data["scan_config"]["dependencies_hits"] == 1


@pytest.mark.parametrize("content", [b"\xff\xfe\x00 binary", None])
def test_a_diagnostic_after_the_reason_keeps_the_dependency(tmp_path, capsys, content):
    # contract: "the claim carries `dependency`", also when the scan adds a diagnostic to its reason (a file it could not read)
    write_tree(tmp_path, TREE)
    pre_commit = tmp_path / ".pre-commit-config.yaml"
    if content is None:
        pre_commit.symlink_to("missing.yaml")  # dangling
    else:
        pre_commit.write_bytes(content)
    data = scan(capsys, tmp_path, 'dependencies = "ignore"\n')[1]["data"]
    claim = by_claim(data)["numpy/random/tests"]
    assert ".pre-commit-config.yaml was not read" in claim["why"] and claim["status"] == "unresolved_ignored"
    assert data["scan_config"]["dependencies_hits"] == 2


def test_a_directory_claim_of_a_dependency_names_it(tmp_path, capsys):
    # contract: "a path starts with a dependency": `numpy/` names the directory of the package itself
    claim = _one(capsys, tmp_path, PYPROJECT, "`numpy/`")
    assert claim["status"] == "unresolved" and claim["dependency"] == DEP and claim["why"] == f"tried numpy; {NOTE}"
    data = _claims(capsys, tmp_path, {**TREE, "AGENTS.md": "- `numpy/`\n"}, 'dependencies = "ignore"\n')
    assert by_claim(data)["numpy/"]["status"] == "unresolved_ignored"


def test_a_directory_claim_matching_a_directory_elsewhere_keeps_its_basename_verdict(tmp_path, capsys):
    # contract: "A path whose first part is a directory or file of the tree is judged as any other path"
    claim = by_claim(_claims(capsys, tmp_path, {**TREE, "AGENTS.md": "- `numpy/`\n", "vendor/numpy/a.py": ""}))["numpy/"]
    assert claim["status"] == "ok_basename" and "dependency" not in claim


def test_a_recorded_reason_gives_its_dependency_only_to_an_unresolved_claim():
    # contract: the note and the field belong to an `unresolved` claim only
    seen = {"tried numpy/x": DEP}
    assert recorded(seen, "unresolved", "tried numpy/x; a file was not read") == DEP
    assert recorded(seen, "unresolved", "numpy/x: tried numpy/x") == DEP
    assert recorded(seen, "ok", "tried numpy/x") is None and recorded(seen, "fail", "tried numpy/x") is None
    assert recorded(seen, "unresolved", "tried numpy/x/y") is None and recorded({}, "unresolved", "tried numpy/x") is None


def test_a_claim_writes_its_dependency_only_when_set():
    # contract: "the claim carries `dependency` ... only when set"
    assert "dependency" not in Claim("a.md", 1, "path", "x", "ok", "why").to_dict()
    assert Claim("a.md", 1, "path", "x", "unresolved", "why", dependency=DEP).to_dict()["dependency"] == DEP


def test_a_name_that_differs_from_its_distribution_keeps_the_verdict(tmp_path, capsys):
    # contract: "an import name that differs from its distribution name (`sklearn` for `scikit-learn`) keeps the reason"
    pyproject = '[project]\nname = "x"\ndependencies = ["scikit-learn", "PyYAML"]\n'
    claims = by_claim(_claims(capsys, tmp_path, {"pyproject.toml": pyproject, "AGENTS.md": "- `sklearn/utils` and `yaml/nodes`\n", "a.py": ""}))
    assert [claims[c]["why"] for c in ("sklearn/utils", "yaml/nodes")] == ["tried sklearn/utils", "tried yaml/nodes"]
