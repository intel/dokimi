# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2089, with #2090 folded in: ``repo scan`` checks a dependency the guidance names, such as ``cmake`` or ``cython>=3.1.0``.

Contract: repo-evaluation-contract.md §8, the paragraph that starts "A code span that is a requirement".
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.scan_toml_helpers import by_claim, scan, write_tree

PYPROJECT = ('[build-system]\nrequires = ["meson-python>=0.13.0", "Cython>=3.1.0", "cmake"]\n\n'
             '[project]\nname = "toy"\nversion = "0.1"\ndependencies = ["numpy>=1.26"]\n')
AGENTS = "- Build deps (`pyproject.toml`): `meson-python`, `cython>=3.1.0`, `cmake`\n- Runtime deps: `numpy`\n"
BUILD, RUNTIME = "[build-system].requires", "[project].dependencies"
DEEP = "x = " + "[" * sys.getrecursionlimit() + "]" * sys.getrecursionlimit() + "\n"
LONG = "x = " + "1" * 5000 + "\n"


def deps(data: dict[str, Any]) -> dict[str, str]:
    return {c["claim"]: c["status"] for c in data["claims"] if c["kind"] == "dependency"}


def one(capsys, root: Path, line: str, pyproject: str = PYPROJECT, **files: str) -> dict[str, Any]:
    """The dependency claims of a scan of ``line``, by text."""
    data = scan(capsys, write_tree(root, {"AGENTS.md": f"{line}\n", "pyproject.toml": pyproject} | files), None)[1]["data"]
    return by_claim({"claims": [c for c in data["claims"] if c["kind"] == "dependency"]})


class Repo:
    """A tree scanned once as the baseline, then again after an edit."""

    def __init__(self, capsys, tmp_path: Path, agents: str = AGENTS, pyproject: str = PYPROJECT) -> None:
        self.capsys, self.root, self.base = capsys, tmp_path / "r", tmp_path / "base.json"
        write_tree(self.root, {"AGENTS.md": agents, "pyproject.toml": pyproject})
        self.first = scan(capsys, self.root, None, "--fail-on", "fail", "--out", str(self.base))

    def again(self, pyproject: str | None = None, *flags: str, agents: str | None = None) -> tuple[int, dict[str, Any]]:
        write_tree(self.root, {k: v for k, v in (("pyproject.toml", pyproject), ("AGENTS.md", agents)) if v is not None})
        code, doc = scan(self.capsys, self.root, None, "--fail-on", "fail", *(flags or ("--baseline", str(self.base))))
        return code, doc["data"]


def test_a_dropped_dependency_and_a_raised_floor_fail_the_gate(tmp_path, capsys):
    # #2090's reproduction: four claims `ok`; then `cython>=3.1.0` is `fail`, `cmake` is `fail_regressed` and the scan exits 1
    repo = Repo(capsys, tmp_path)
    code, doc = repo.first
    claims = by_claim({"claims": [c for c in doc["data"]["claims"] if c["kind"] == "dependency"]})
    assert code == 0
    assert {k: (c["status"], c["why"], c["dependency"]) for k, c in claims.items()} == {
        "meson-python": ("ok", f"pyproject.toml declares meson-python ({BUILD})", {"name": "meson-python", "source": "pyproject.toml", "table": BUILD}),
        "cython>=3.1.0": ("ok", f"pyproject.toml requires Cython>=3.1.0 ({BUILD})", {"name": "Cython", "source": "pyproject.toml", "table": BUILD}),
        "cmake": ("ok", f"pyproject.toml declares cmake ({BUILD})", {"name": "cmake", "source": "pyproject.toml", "table": BUILD}),
        "numpy": ("ok", f"pyproject.toml declares numpy ({RUNTIME})", {"name": "numpy", "source": "pyproject.toml", "table": RUNTIME})}

    changed = PYPROJECT.replace('"Cython>=3.1.0", "cmake"', '"Cython>=3.2"')
    code, data = repo.again(changed)
    assert (code, data["baseline"]["new"]) == (1, 2)
    assert deps(data) == {"meson-python": "ok", "cython>=3.1.0": "fail", "cmake": "fail_regressed", "numpy": "ok"}
    got = by_claim(data)
    assert got["cython>=3.1.0"]["why"] == f"pyproject.toml requires Cython>=3.2 ({BUILD})"
    assert got["cython>=3.1.0"]["dependency"] == {"name": "Cython", "source": "pyproject.toml", "table": BUILD}
    assert "pyproject.toml declares no cmake" in got["cmake"]["why"] and "dependency" not in got["cmake"]

    code, data = repo.again(None, "--out", str(tmp_path / "plain.json"))  # no baseline: nothing says `cmake` was one
    assert (code, deps(data)) == (1, {"meson-python": "ok", "cython>=3.1.0": "fail", "numpy": "ok"})


def test_a_regressed_dependency_stays_known_until_it_is_back(tmp_path, capsys):
    # contract: "a name the baseline report resolved in the same file, or holds as `fail_regressed`"
    repo = Repo(capsys, tmp_path)
    dropped = PYPROJECT.replace(', "cmake"', "")
    second = tmp_path / "second.json"
    assert repo.again(dropped, "--baseline", str(repo.base), "--out", str(second))[0] == 1
    code, data = repo.again(None, "--baseline", str(second))
    assert (code, deps(data)["cmake"], data["baseline"]["known"], data["baseline"]["new"]) == (0, "fail_regressed", 1, 0)
    code, data = repo.again(PYPROJECT, "--baseline", str(second))
    assert (code, deps(data)["cmake"], data["baseline"]["fixed"]) == (0, "ok", 1)


def test_a_new_mention_of_an_undeclared_name_is_no_claim_under_a_baseline(tmp_path, capsys):
    # contract: "a bare one is no claim, since it may be a tool (`git`, `docker`)"
    repo = Repo(capsys, tmp_path)
    code, data = repo.again(agents=AGENTS + "- Dev deps: `git`, `docker`\n")
    assert code == 0 and set(deps(data)) == {"meson-python", "cython>=3.1.0", "cmake", "numpy"}


def test_a_dropped_requirement_with_a_version_regresses(tmp_path, capsys):
    # contract: "that no table declares now is `unresolved` too"
    repo = Repo(capsys, tmp_path, "Deps: `numpy>=1.26`. Then `n>0`.\n")
    assert deps(repo.first[1]["data"]) == {"numpy>=1.26": "ok"}
    dropped = PYPROJECT.replace('"numpy>=1.26"', "")
    code, data = repo.again(dropped)
    assert (code, deps(data)) == (1, {"numpy>=1.26": "fail_regressed"})
    code, data = repo.again(None, "--out", str(tmp_path / "plain.json"))
    assert (code, deps(data)) == (0, {"numpy>=1.26": "unresolved"})


@pytest.mark.parametrize("line, span", [
    ("Deps: `ruamel.yaml>=0.18`", "ruamel.yaml>=0.18"),
    ("Deps: `ruamel.yaml>=0.18`, `numpy>=1.26`", "numpy>=1.26"),
    ("Deps: `ruamel.yaml`, `numpy`", "numpy"),
    ("Deps (ruamel.yaml): `numpy>=1.26`", "numpy>=1.26"),
    ("- Deps of `ruamel.yaml>=0.18`:\n  - `numpy>=1.26`", "numpy>=1.26"),
])
def test_a_dropped_dependency_whose_name_reads_as_a_file_still_regresses(tmp_path, capsys, line, span):
    # contract: "so dropping `ruamel.yaml` from the file does not drop the claim", also from the next baseline
    head = '[project]\nname = "toy"\nversion = "0.1"\ndependencies = '
    repo = Repo(capsys, tmp_path, f"{line}\n", head + '["ruamel.yaml>=0.18", "numpy>=1.26"]\n')
    assert deps(repo.first[1]["data"])[span] == "ok"
    second = tmp_path / "second.json"
    code, data = repo.again(head + "[]\n", "--baseline", str(repo.base), "--out", str(second))
    assert (code, deps(data)[span]) == (1, "fail_regressed")
    code, data = repo.again(None, "--baseline", str(second))
    assert (code, deps(data)[span], data["baseline"]["new"]) == (0, "fail_regressed", 0)


@pytest.mark.parametrize("named, files", [
    ("requirements.txt", {"sub/requirements.txt": ""}),
    ("sub/requirements.txt", {}),
])
def test_a_line_reworded_to_name_another_file_does_not_regress(tmp_path, capsys, named, files):
    # contract: a file the tree has, or a path, still turns the line to the other file
    repo = Repo(capsys, tmp_path, "Deps: `cmake`\n")
    write_tree(repo.root, files)
    code, data = repo.again(PYPROJECT.replace(', "cmake"', ""), agents=f"Deps in `{named}`: `cmake`\n")
    assert (code, deps(data)) == (0, {})


def test_a_line_that_names_a_deleted_pyproject_and_another_file_is_still_about_it(tmp_path, capsys):
    # contract: "neither is a name with no `/` ... other than `pyproject.toml`"
    repo = Repo(capsys, tmp_path, "- Deps of requirements.txt:\n  - as in pyproject.toml: `cmake`\n")
    assert deps(repo.first[1]["data"]) == {"cmake": "ok"}
    write_tree(repo.root, {"requirements.txt": ""})
    (repo.root / "pyproject.toml").unlink()
    code, data = repo.again()
    assert (code, deps(data)) == (1, {"cmake": "fail_regressed"})


def test_a_line_reworded_to_be_about_no_dependency_does_not_regress(tmp_path, capsys):
    # contract: "a bare one where the text says dependency"
    repo = Repo(capsys, tmp_path, "- Build deps: `cmake`\n")
    code, data = repo.again(PYPROJECT.replace(', "cmake"', ""), agents="- Run `cmake`\n")
    assert (code, deps(data)) == (0, {})


@pytest.mark.parametrize("line", [
    "list each one in the `cmake` group of `dependabot.yml`", "Don't edit the leftover `numpy` branches in `setup`",
    "run `cmake` with the environment active", "see requirements.txt and `numpy`", "[x](docs/deps) `numpy`", "set no_deps for `numpy`",
    "`requires` lists `numpy`", "``requires`` lists `numpy`", "an independent `numpy`", "`n>0` and `Py_REFCNT > 2`"])
def test_a_name_in_prose_about_something_else_is_no_claim(tmp_path, capsys, line):
    # contract: "A span is one only where the text says it is a dependency"
    assert one(capsys, tmp_path, line) == {}


@pytest.mark.parametrize("line", [
    "Run ``echo `requires` x`` with `cmake`.", "See [guide](requirements/guide.md) and run `cmake`.",
    "See [guide](docs/g.md 'requires') and run `cmake`.", "See [guide][requirements] and run `cmake`.",
    "See requirements-dev.txt and run `cmake`.", 'Run <span title="requires">the tool</span> `cmake`.',
    "Run <!-- requires --> the tool `cmake`.",
    # each of these would be a claim if the part named were read as prose
    "Run ``echo `requires` x`` `cmake`.", "See [the guide][requires] `cmake`.", "See docs/requirements: `cmake`.",
    'Run this <br title="requires:"> `cmake`.', "Run this <!-- deps: --> `cmake`."])
def test_a_word_markdown_does_not_show_as_prose_is_no_dependency_word(tmp_path, capsys, line):
    # contract: "outside code, raw HTML, link destinations and the words that are paths or file names"
    repo = Repo(capsys, tmp_path, f"{line}\n")
    assert deps(repo.first[1]["data"]) == {}
    code, data = repo.again(PYPROJECT.replace(', "cmake"', ""))
    assert (code, deps(data)) == (0, {})


@pytest.mark.parametrize("line", [
    "The `pytest` job of `.github/workflows/ci.yml` is required for merging.", "Merging requires the `pytest` check.",
    "Running `pytest` is required before a PR.", "The required `pytest` job runs first.", "`pytest` is not required.",
    "This no longer requires `numpy>=2`.", "It does not require `numpy>=2`.", "It doesn\u2019t require `numpy>=2`.",
    "Not required: `numpy>=2`",
    "`pytest` is a required status check.", "A required check: `pytest`",
    "`pytest` is a required dependency check.", "`pytest` is a required check of the dependencies.",
"Deps are listed there. `pytest` runs them.",
    "- The `pytest` check is required\n  - `pytest`", "- Dependencies:\n  - the `pytest` job",
    "On `numpy>=2` the C ABI changed.", "`pixi.toml` pins `numpy>=2.1`", "Bug: `pytest<7` prints a warning",
    "CI job installs `setuptools==69.0` first", "Runtime deps in `pixi.toml`: `numpy>=2.1`",
    "Deps of [the feedstock](conda-recipe/meta.yaml): `numpy>=2.1`", "Deps in sub/pyproject.toml: `numpy>=2.1`",
    "- `environment.yml` deps:\n  - `numpy>=2.1`"])
def test_a_dependency_word_that_does_not_apply_to_the_span_makes_no_claim(tmp_path, capsys, line):
    # contract: "A span is one only where the text says it is a dependency" and "names a file of requirements other than"
    toml = '[project]\ndependencies = ["numpy>=1.20,<3", "pytest", "setuptools"]\n'
    assert one(capsys, tmp_path, line, toml) == {}


@pytest.mark.parametrize("line", [
    "This requires `numpy`.", "The build requires at least a recent `numpy` to run", "A dependency on `numpy`, for arrays",
    "`numpy` is required.", "The `numpy` is a runtime dependency", "- [ ] `numpy` (required)", "`numpy` required to build",
    "**Build dependencies**: a C compiler, `numpy`", "Requirements for the build: `numpy` and `cmake`", "| Build deps | `numpy` |",
    "Deps: [`numpy`](https://numpy.org) 2 or newer", "Building requires [`numpy`](https://numpy.org).",
    "Deps: SciPy (`scipy`) and NumPy (`numpy`)", "Deps (mirrored in `environment.yml`, see `pyproject.toml`): `numpy`",
    "Deps (`./pyproject.toml`): `numpy`", "Deps: `ruamel.yaml`, `numpy`", "- Dependencies\n  - `numpy`",
    "- Deps: `cmake`,\n  `numpy`", "- The build requires\n  - `numpy` for arrays",
    "- `environment.yml`:\n  - deps of `pyproject.toml`: `numpy`", "Deps: `numpy`, see below",
    "- This project requires at least\n  `numpy`",
    "`numpy` and `cmake` are required dependencies.", "`numpy` is required and the requirements file lists it",
    "Required build dependencies: `numpy`", "**Required dependencies**: `numpy`", "The required build dependency is `numpy`.",
    "- Required dependencies\n  - `numpy`"])
def test_a_dependency_word_that_applies_to_the_span_makes_a_claim(tmp_path, capsys, line):
    # contract: "labels the list the span is in, leads to it or is said of it"
    toml = '[project]\ndependencies = ["numpy", "ruamel.yaml"]\n'
    assert "numpy" in one(capsys, tmp_path, line, toml)


@pytest.mark.parametrize("line, old, new", [
    ("On `numpy>=1.26` the C ABI changed.", "numpy>=1.26", "numpy>=2"),
    ("The `pytest` job of `.github/workflows/ci.yml` is required for merging.", ', "pytest"', "")])
def test_an_edit_of_pyproject_leaves_a_mention_that_calls_nothing_a_dependency(tmp_path, capsys, line, old, new):
    # contract: "A span is one only where the text says it is a dependency", under --baseline too
    toml = PYPROJECT.replace('"numpy>=1.26"', '"numpy>=1.26", "pytest"')
    write_tree(tmp_path / "r", {".github/workflows/ci.yml": "on: push\njobs:\n  pytest:\n    runs-on: x\n    steps:\n      - run: echo\n"})
    repo = Repo(capsys, tmp_path, f"{line}\n", toml)
    code, data = repo.again(toml.replace(old, new))
    assert (repo.first[0], code, deps(data)) == (0, 0, {})


@pytest.mark.parametrize("word", ["dep", "Deps", "dependency", "DEPENDENCIES", "require", "requires", "required", "requirement", "requirements"])
def test_each_dependency_word_makes_a_bare_name_a_claim(tmp_path, capsys, word):
    # contract: the list of the words, "whole words, in any case, outside code spans"
    assert set(one(capsys, tmp_path, f"build-{word}: `numpy`")) == {"numpy"}


def test_the_word_may_be_on_the_item_the_line_continues_or_is_nested_in(tmp_path, capsys):
    # contract: "on its line, on the opening line of the list item it continues, or on the opening line of an item that one is nested in"
    text = ("- Build deps:\n  `cmake`\n  - nested\n    - deeper: `meson-python`\n      `Cython`\n"
            "- Other:\n  `numpy`\n  - `cmake`\n\nThe deps.\n\n`cmake`\n")
    data = scan(capsys, write_tree(tmp_path, {"AGENTS.md": text, "pyproject.toml": PYPROJECT}), None)[1]["data"]
    assert [(c["line"], c["claim"]) for c in data["claims"] if c["kind"] == "dependency"] == [(2, "cmake"), (4, "meson-python"), (5, "Cython")]


@pytest.mark.parametrize("span, declared, status, why", [
    ("numpy", "numpy>=1.26", "ok", "declares numpy"), ("Numpy", "numpy", "ok", "declares numpy"),
    ("ruamel-yaml", "ruamel.yaml", "ok", "declares ruamel.yaml"),
    ("numpy[x]", "numpy", "ok", "declares numpy"),
    ("numpy >= 1.26", "numpy>=1.26", "ok", "requires numpy>=1.26"), ("numpy>=1.26", "numpy (>=1.26)", "ok", "requires numpy>=1.26"),
    ("numpy<3,>=1.26", "numpy >=1.26, <3", "ok", "requires numpy>=1.26,<3"),
    ("numpy>=1.26", "numpy[x]>=1.26; python_version > '3'", "ok", "requires numpy>=1.26"),
    ("numpy (>=1.26)", "numpy>=1.26", "ok", "requires numpy>=1.26"),
    ("numpy>=1.26", "numpy>=2", "fail", "requires numpy>=2"), ("numpy>=1.26", "numpy", "fail", "requires numpy with no version"),
    ("numpy>=1.26", "numpy>=1.26,<3", "fail", "requires numpy>=1.26,<3"), ("numpy>=2.0", "numpy>=2", "fail", "requires numpy>=2"),
    ("numpy==1.*", "numpy==1.*", "ok", "requires numpy==1.*"), ("numpy===1a", "numpy===1a", "ok", "requires numpy===1a"),
    ("numpy~=1.2", "numpy~=1.2", "ok", "requires numpy~=1.2"), ("numpy!=1", "numpy!=1", "ok", "requires numpy!=1"),
    ("numpy<=1", "numpy<1", "fail", "requires numpy<1"), ("numpy>1", "numpy>1", "ok", "requires numpy>1"),
])
def test_the_verdict_of_a_declared_name(tmp_path, capsys, span, declared, status, why):
    # contract: "compared as text, not as versions: blanks dropped, the clauses in any order, extras and markers left out"
    claims = one(capsys, tmp_path, f"Deps: `{span}`", f'[project]\ndependencies = ["{declared}"]\n')
    assert {k: (c["status"], c["why"]) for k, c in claims.items()} == {span: (status, f"pyproject.toml {why} ({RUNTIME})")}


def test_any_declaration_of_the_name_may_match(tmp_path, capsys):
    # contract: "it is `ok` when it equals that of any declaration of the name, naming that table, else `fail`, naming what is declared"
    toml = '[project]\ndependencies = ["numpy>=1.26"]\n[build-system]\nrequires = ["numpy>=2"]\n'
    claims = one(capsys, tmp_path, "Deps: `numpy>=2`, `numpy>=3`", toml)
    assert {k: (c["status"], c["why"], c["dependency"]["table"]) for k, c in claims.items()} == {
        "numpy>=2": ("ok", f"pyproject.toml requires numpy>=2 ({BUILD})", BUILD),
        "numpy>=3": ("fail", f"pyproject.toml requires numpy>=1.26 ({RUNTIME}), numpy>=2 ({BUILD})", RUNTIME)}


@pytest.mark.parametrize("url", ["numpy @ https://example.invalid/n.whl", "numpy >= $x"])
def test_a_declaration_with_no_version_to_compare_is_unresolved(tmp_path, capsys, url):
    # contract: "A name declared only by a URL ... has no version to compare: `unresolved`, with no `dependency` field"
    claims = one(capsys, tmp_path, "Deps: `numpy`, `numpy>=1`", f'[project]\ndependencies = ["{url}"]\n')
    assert {k: (c["status"], c["why"], "dependency" in c) for k, c in claims.items()} == {
        "numpy": ("ok", f"pyproject.toml declares numpy ({RUNTIME})", True),
        "numpy>=1": ("unresolved", f"pyproject.toml declares numpy with no version to compare ({RUNTIME})", False)}
    both = one(capsys, tmp_path, "Deps: `numpy>=1`", f'[project]\ndependencies = ["{url}", "numpy>=2"]\n')
    assert (both["numpy>=1"]["status"], both["numpy>=1"]["why"]) == ("fail", f"pyproject.toml requires numpy>=2 ({RUNTIME})")


def test_an_undeclared_name_with_a_version_is_unresolved_on_a_dependency_line(tmp_path, capsys):
    # contract: "with a clause it is `unresolved` there (`pyproject.toml declares no foo`)"
    claims = one(capsys, tmp_path, "Deps: `foo>=1`, `foo`, `git`")
    assert {k: (c["status"], c["why"]) for k, c in claims.items()} == {"foo>=1": ("unresolved", "pyproject.toml declares no foo")}


@pytest.mark.parametrize("span", ["python", "Python>=3.9", "toy", "TOY>=1", "a=1", "KEY=VALUE", "numpy; x", "numpy @ https://x.invalid/a",
                                  "numpy>=", "numpy>=x", "numpy (", "numpy (>=1", "numpy >=1)", "numpy scipy", "numpy>=1 scipy", "-numpy", "vector<int>"])
def test_a_span_that_is_no_dependency_gives_no_claim(tmp_path, capsys, span):
    # contract: "a requirement and nothing else", and "No claim: `python` ... and the project's own name"
    toml = '[project]\nname = "toy"\ndependencies = ["numpy>=1", "python", "toy[x]>=1"]\n'
    assert one(capsys, tmp_path, f"Deps: `{span}`", toml) == {}


def test_a_span_that_gave_another_claim_gives_no_second(tmp_path, capsys):
    # contract: "No claim: ... a span that already gave a claim (an identifier such as `mkl_devel` or `PyYAML`, a path such as `ruamel.yaml`)"
    data = scan(capsys, write_tree(tmp_path, {"AGENTS.md": "Deps: `mkl_devel`, `ruamel.yaml`, `cmake`\n- **a.sh** needs deps\n", "a.sh": "",
                                              "pyproject.toml": '[project]\ndependencies = ["mkl_devel", "ruamel.yaml", "cmake", "a.sh"]\n'}), None)[1]["data"]
    assert [(c["kind"], c["claim"]) for c in data["claims"]] == [
        ("identifier", "mkl_devel"), ("path", "ruamel.yaml"), ("dependency", "cmake"), ("path", "a.sh")]


@pytest.mark.parametrize("dynamic, claimed", [("dependencies", False), ("optional-dependencies", False), ("version", True)])
def test_a_dynamic_dependency_list_leaves_an_undeclared_name_unclaimed(tmp_path, capsys, dynamic, claimed):
    # contract: "when `[project].dynamic` lists `dependencies` or `optional-dependencies`, a name the file does not declare, under `--baseline` too"
    repo = Repo(capsys, tmp_path, "Deps: `cmake`, `foo>=1`\n")
    code, data = repo.again(f'[project]\ndynamic = ["{dynamic}"]\n')
    assert (code, deps(data)) == ((1, {"cmake": "fail_regressed", "foo>=1": "unresolved"}) if claimed else (0, {}))


def test_a_dependency_moved_to_a_group_or_an_extra_stays_ok(tmp_path, capsys):
    # contract: "then each list of `[dependency-groups]` ... named `[dependency-groups].<group>`"
    repo = Repo(capsys, tmp_path, "Test deps: `ruff`\n", '[project.optional-dependencies]\ntest = ["ruff"]\n')
    code, data = repo.again('[dependency-groups]\nall = [{include-group = "test"}]\ntest = ["ruff>=1"]\n')
    assert (code, deps(data)) == (0, {"ruff": "ok"})
    assert by_claim(data)["ruff"]["dependency"] == {"name": "ruff", "source": "pyproject.toml", "table": "[dependency-groups].test"}


def test_a_group_changes_no_path_note(tmp_path, capsys):
    # contract: "the note on a path or a dotted name does not read the groups"
    files = {"AGENTS.md": "`numpy/random` and `numpy.random.x`\n", "pyproject.toml": '[dependency-groups]\na = ["numpy"]\n'}
    [claim] = scan(capsys, write_tree(tmp_path, files), None)[1]["data"]["claims"]
    assert (claim["claim"], claim["why"]) == ("numpy/random", "tried numpy/random") and "dependency" not in claim


@pytest.mark.parametrize("toml, reason", [("[x", "pyproject.toml is not valid TOML"), (LONG, "pyproject.toml cannot be parsed"), (DEEP, "pyproject.toml ")])
def test_a_pyproject_that_cannot_be_parsed_declares_nothing(tmp_path, capsys, toml, reason):
    # contract: "declares nothing either, and the reason of an `unresolved` name is then that"
    repo = Repo(capsys, tmp_path, "Deps: `cmake`, `git`, `numpy>=1.26`\n")
    code, data = repo.again(toml, "--out", str(tmp_path / "plain.json"))
    assert (code, deps(data)) == (0, {"numpy>=1.26": "unresolved"})
    assert by_claim(data)["numpy>=1.26"]["why"].startswith(reason)
    code, data = repo.again()
    assert (code, deps(data)) == (1, {"cmake": "fail_regressed", "numpy>=1.26": "fail_regressed"})
    assert reason in by_claim(data)["cmake"]["why"] and "declares no" not in by_claim(data)["cmake"]["why"]


def test_a_missing_pyproject_makes_a_claim_only_of_what_the_baseline_resolved(tmp_path, capsys):
    # contract: "a tree with no root `pyproject.toml` gives no claim but for a name the baseline resolved"
    repo = Repo(capsys, tmp_path, "Deps: `cmake`, `foo>=1`\n")
    (repo.root / "pyproject.toml").rename(tmp_path / "gone.toml")
    code, data = repo.again(None, "--out", str(tmp_path / "plain.json"))
    assert (code, deps(data)) == (0, {})
    code, data = repo.again()
    assert (code, deps(data)) == (1, {"cmake": "fail_regressed"})
    assert "the tree has no pyproject.toml" in by_claim(data)["cmake"]["why"]


def test_only_the_root_pyproject_is_read(tmp_path, capsys):
    # contract: "against the root `pyproject.toml`"
    assert one(capsys, tmp_path, "Deps: `numpy`", "", **{"sub/pyproject.toml": PYPROJECT, "sub/AGENTS.md": "Deps: `numpy`\n"}) == {}


@pytest.mark.parametrize("toml", [
    "[build-system]\nrequires = 'numpy'\n[project]\ndependencies = {numpy = 1}\ndynamic = 'dependencies'\n[dependency-groups]\na = 'numpy'\n",
    "project = 1\nbuild-system = []\ndependency-groups = ['numpy']\n", "[project]\ndependencies = [1, ['numpy'], '$numpy']\noptional-dependencies = ['numpy']\n",
    "[dependency-groups]\na = [1, {include-group = 'numpy'}]\n"])
def test_a_table_of_the_wrong_shape_declares_nothing(tmp_path, capsys, toml):
    # contract: "A table or a list of the wrong shape declares nothing"
    claims = one(capsys, tmp_path, "Deps: `numpy`, `numpy>=1`", toml)
    assert {k: c["why"] for k, c in claims.items()} == {"numpy>=1": "pyproject.toml declares no numpy"}


def test_an_ignore_entry_settles_a_failed_dependency(tmp_path, capsys):
    # contract: "An `[[ignore]]` entry of `scan.toml` ... turns a matching claim that is not `ok` ... into `unresolved_ignored`"
    root = write_tree(tmp_path, {"AGENTS.md": "Deps: `numpy>=2`\n", "pyproject.toml": PYPROJECT})
    toml = '[[ignore]]\nkind = "dependency"\npattern = "numpy*"\nreason = "the next release"\n'
    assert deps(scan(capsys, root, None)[1]["data"]) == {"numpy>=2": "fail"}
    assert deps(scan(capsys, root, toml)[1]["data"]) == {"numpy>=2": "unresolved_ignored"}


@pytest.mark.parametrize("line", [
    "Never add a dependency on `numpy<2`.", "Never pin a required `numpy<2`.", "Deps: never `numpy<2`.",
    "The build does not use a dependency on `numpy<2`."])
def test_a_wrong_version_the_sentence_denies_does_not_fail(tmp_path, capsys, line):
    # contract: "may say the thing is not there. It then carries no `dependency` field"
    claim = one(capsys, tmp_path, line)["numpy<2"]
    assert (claim["status"], claim["why"], "dependency" in claim) == (
        "unresolved", f"pyproject.toml requires numpy>=1.26 ({RUNTIME}); a negation stands before the span, so the line may not say it is there", False)


@pytest.mark.parametrize("line", [
    "will pull in the required build dependencies, including `mkl-devel` and `numpy`, and build `mkl_umath`.",
    "Build dependencies, such as `mkl-devel` and `numpy`, come from conda.", "Build dependencies such as `mkl-devel`, `numpy`.",
    "Two requirements, namely `mkl-devel` and `numpy`.", "The dependencies, which it lists, include `numpy`. Deps, includes `mkl-devel`, `numpy`."])
def test_a_dependency_noun_leads_to_the_examples_after_its_comma(tmp_path, capsys, line):
    # contract: "or after one of the nouns and a comma, `including`, `include`, `includes`, `such as` or `namely`"
    toml = '[project]\ndependencies = ["numpy", "mkl-devel"]\n'
    assert set(one(capsys, tmp_path, line, toml)) == {"mkl-devel", "numpy"}


@pytest.mark.parametrize("line", [
    "All checks are required, including `numpy`.", "This is not a dependency, such as `numpy`.",
    "CI is required for merging, including the `numpy` job.", "Dependencies, including the `numpy` job, are listed."])
def test_examples_of_something_else_are_no_claim(tmp_path, capsys, line):
    # contract: "after one of the nouns and a comma" and "names something else"
    assert one(capsys, tmp_path, line) == {}


@pytest.mark.parametrize("line", [
    "Deps in `sub\\pyproject.toml`: `numpy>=2`", "Deps in sub\\pyproject.toml: `numpy>=2`",
    "Deps in `.\\sub\\pyproject.toml`: `numpy>=2`", "Deps in `sub\\requirements.txt`: `numpy>=2`",
    "Deps in [it](sub\\pyproject.toml): `numpy>=2`", "See docs\\requirements: `cmake`.",
])
def test_a_path_written_with_backslashes_is_read_as_a_path(tmp_path, capsys, line):
    # contract: "a path written with `\\` is read as one written with `/`"
    assert one(capsys, tmp_path, line) == {}


@pytest.mark.parametrize("line", ["Deps in `.\\pyproject.toml`: `numpy>=2`", "The pyproject\\.toml requires `numpy>=2`"])
def test_the_root_pyproject_written_with_a_backslash_is_still_the_root_one(tmp_path, capsys, line):
    # `.\` is the directory of the root file and `\.` a Markdown escape
    assert one(capsys, tmp_path, line)["numpy>=2"]["status"] == "fail"


@pytest.mark.parametrize("line", [
    'See [guide](https://example.com\n"requires:") and run `cmake`.', 'See [guide](\nhttps://example.com "requires:") and run `cmake`.',
    'See [guide](https://example.com "x\nrequires:") and run `cmake`.', "See [guide](https://example.com\n'requires:') and run `cmake`.",
    '![logo](logo.png\n"requires:") and run `cmake`.', '> See [guide](https://example.com\n> "requires:") and run `cmake`.',
    'See [guide](<a b>\n"requires:") and run `cmake`.', 'See [guide](https://example.com "a) requires:") and run `cmake`.',
    'See [guide][g] `cmake`.\n\n[g]: https://example.com "x\nrequires: `cmake`"',
    '[g]: https://example.com "x\nrequires: `cmake`"\n[g]: https://example.com "y\nrequires: `cmake`"',
    'See [guide][the\nrequires:] `cmake`.\n\n[the requires:]: https://example.com',
])
def test_what_a_link_hides_on_any_line_is_no_dependency_word(tmp_path, capsys, line):
    # contract: "link destinations and titles (also a title on another line than its link), ... link reference definitions"
    repo = Repo(capsys, tmp_path, f"{line}\n")
    assert deps(repo.first[1]["data"]) == {}
    code, data = repo.again(PYPROJECT.replace(', "cmake"', ""))
    assert deps(data) == {}


@pytest.mark.parametrize("line", [
    'It requires [`cmake`](g.md "about").', 'See [guide](g.md\n"about"). Deps: `cmake`',
    "See [guide][g]. Deps: `cmake`\n\n[g]: g.md", "[deps: `cmake`](g.md)",
])
def test_a_dependency_word_beside_a_link_still_applies(tmp_path, capsys, line):
    assert list(one(capsys, tmp_path, line, **{"g.md": ""})) == ["cmake"]


def test_a_file_a_link_names_still_turns_the_line_to_it(tmp_path, capsys):
    # contract: a line that names a file of requirements other than `pyproject.toml` "is about the other file"
    line = 'Deps of [the list](requirements.txt "pins"): `cmake`'
    assert one(capsys, tmp_path, line, **{"requirements.txt": ""}) == {}


@pytest.mark.parametrize("line", [
    "Deps in pyproject.toml: `cmake`", "**Deps in pyproject.toml:** `cmake`", "Requirements of ./pyproject.toml: `cmake`",
])
def test_a_file_name_before_the_colon_of_a_label_leaves_the_label(tmp_path, capsys, line):
    # contract: "A label is one of these words before a colon ..., a noun among them also with `for`, `of`, `at`, `in`"
    assert list(one(capsys, tmp_path, line)) == ["cmake"]


@pytest.mark.parametrize("line", [
    "`cmake` is used to install dependencies.", "`cmake` is used to build what is required.", "`cmake` is how we pin dependencies.",
    "`cmake` is the tool that reads the requirements.", "`cmake` and `numpy` are run to check each dependency.",
])
def test_a_sentence_about_what_a_tool_does_with_dependencies_calls_it_none(tmp_path, capsys, line):
    # contract: "between `is` or `are` and that word stand only ..."
    repo = Repo(capsys, tmp_path, f"{line}\n")
    assert deps(repo.first[1]["data"]) == {}
    code, data = repo.again(PYPROJECT.replace(', "cmake"', ""))
    assert (code, deps(data)) == (0, {})


@pytest.mark.parametrize("words", [
    "is a dependency", "is also a build dependency", "is one of the runtime dependencies", "is still currently strictly required",
    "is both a build and test requirement", "is a hard, direct dependency", "is a core Python system dependency",
    "is only an optional run-time dep", "is now a soft build-time requirement", "is always a testing or dev dep", "is a development dependency",
    # ``required`` before the noun describes it
    "is a required dependency", "is a required build dependency of the project", "is one of the required runtime dependencies",
    "is also a required build and test requirement", "required dependency",
])
def test_a_predicate_of_those_words_still_calls_the_span_a_dependency(tmp_path, capsys, words):
    # contract: the words that may stand between `is` or `are` and the dependency word
    assert set(one(capsys, tmp_path, f"`cmake` {words}.")) == {"cmake"}


@pytest.mark.parametrize("line, statuses", [
    ("Never use `numpy>=2`. Deps: `numpy>=2`.", ["unresolved", "fail"]),
    ("Deps: `numpy>=2`. Never use `numpy>=2`.", ["fail", "unresolved"]),
    ("Never add a dependency on `numpy>=2`. See `numpy>=2` notes.", ["unresolved", "unresolved"]),
    ("Never add a dependency on `numpy>=2`. Deps: `numpy>=2`.", ["unresolved", "fail"]),
    # a title is no place in the prose: its claim is negated only when every place there is
    ('[a](g.md "`numpy>=2`") Never add a dependency on `numpy>=2`.', ["unresolved", "unresolved"]),
    ('Deps: `numpy>=2`. [a](g.md "`numpy>=2`")', ["fail", "fail"]),
])
def test_a_negation_counts_for_the_place_of_the_span_it_stands_before(tmp_path, capsys, line, statuses):
    # contract: "stands anywhere before that occurrence of the span in its sentence"
    root = write_tree(tmp_path, {"AGENTS.md": f"{line}\n", "pyproject.toml": PYPROJECT, "g.md": ""})
    code, doc = scan(capsys, root, None, "--fail-on", "fail")
    assert [c["status"] for c in doc["data"]["claims"] if c["kind"] == "dependency"] == statuses
    assert code == ("fail" in statuses)


@pytest.mark.parametrize("line", ["Deps: [guide](\tg.md) and `cmake`", "Deps: [guide]() `cmake`", "Deps: [guide]( ) `cmake`"])
def test_a_link_leaves_the_label_before_it(tmp_path, capsys, line):
    # contract: "A label is one of these words before a colon"
    assert list(one(capsys, tmp_path, line, **{"g.md": ""})) == ["cmake"]


def test_a_tab_before_a_destination_hides_its_title_still(tmp_path, capsys):
    # contract: "outside ... link destinations and titles"
    assert one(capsys, tmp_path, 'See [guide](\tg.md "requires:") and run `cmake`.', **{"g.md": ""}) == {}


def test_a_file_a_link_names_after_a_tab_still_turns_the_line_to_it(tmp_path, capsys):
    # contract: a line that names a file of requirements, "as a link" too, is about that file
    line = 'Deps of [the list](\trequirements.txt "pins"): `cmake`'
    assert one(capsys, tmp_path, line, **{"requirements.txt": ""}) == {}


def test_a_version_that_failed_keeps_a_name_that_reads_as_a_file_under_the_next_baseline(tmp_path, capsys):
    # contract: "or holds as failed or ignored, neither is a name with no `/` that no file or directory of the tree has"
    head = '[project]\nname = "toy"\nversion = "0.1"\ndependencies = '
    repo = Repo(capsys, tmp_path, "Deps: `ruamel.yaml>=0.18`\n", head + '["ruamel.yaml>=0.18"]\n')
    second = tmp_path / "second.json"
    code, data = repo.again(head + '["ruamel.yaml>=0.19"]\n', "--baseline", str(repo.base), "--out", str(second))
    assert (code, deps(data)) == (1, {"ruamel.yaml>=0.18": "fail"})
    code, data = repo.again(head + "[]\n", "--baseline", str(second))
    assert deps(data) == {"ruamel.yaml>=0.18": "unresolved"}


@pytest.mark.parametrize("text", ["- - `numpy<1`", "- - x\n  `numpy<1`"])
def test_an_item_around_another_on_its_line_lends_no_line_of_the_file_to_a_span(tmp_path, capsys, text):
    # contract: the word is on the line, or "on the opening line of the list item it continues or of an item that one is nested in"
    assert one(capsys, tmp_path, f"{text}\n\nDependencies:") == {}


@pytest.mark.parametrize("text", [
    "- Dependencies:\n  - - x\n    `numpy`", "- Dependencies:\n  - - x\n\n    `numpy`", "> - Dependencies:\n>   - - x\n>     `numpy`",
    "- Dependencies:\n  - > - x\n    `numpy`", "- Dependencies:\n  - - - x\n      `numpy`",
    "- Deps in `pixi.toml`:\n  - Deps in `pyproject.toml`:\n    - - x\n      `numpy`",
])
def test_a_later_line_of_an_item_around_another_is_still_nested_in_the_items_above(tmp_path, capsys, text):
    # contract: the word may be "on the opening line of the list item it continues or of an item that one is nested in"
    assert set(one(capsys, tmp_path, text)) == {"numpy"}


@pytest.mark.parametrize("text", [
    "- - Dependencies:\n  `numpy`", "- - Dependencies:\n\n  `numpy`", "- - - Dependencies:\n  `numpy`",
    "- - Runtime requires at least\n  `numpy`",  # the two lines are read as one, as for any opening line
])
def test_a_later_line_of_an_item_around_another_reads_the_line_the_two_open_on(tmp_path, capsys, text):
    # contract: "The opening line of a continued item and the line are also read as one"
    assert set(one(capsys, tmp_path, text)) == {"numpy"}


@pytest.mark.parametrize("text", [
    "- Deps in `pixi.toml`:\n  - Dependencies:\n    - - x\n      `numpy`",  # the nearest item above that names a file decides
    "- Dependencies:\n- Other:\n  - - x\n    `numpy`",  # a sibling of an item above lends no label
])
def test_an_item_around_another_reads_only_the_items_above_it_nearest_first(tmp_path, capsys, text):
    # contract: "The nearest of those lines and the line itself that names a file of requirements ... must name `pyproject.toml`"
    assert one(capsys, tmp_path, text) == {}
