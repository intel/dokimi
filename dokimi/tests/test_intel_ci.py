# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""ci/ and .github/workflows/intel-ci.yml: concurrency, package lists, data checks and the matrix."""

from __future__ import annotations

import email
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from dokimi import config, intents, registry
from dokimi.runner import spec

_REPO = Path(__file__).resolve().parents[2]
_WORKFLOWS = _REPO / ".github" / "workflows"
pytestmark = pytest.mark.skipif(not (_REPO / "ci" / "build.py").is_file(),
                                reason="not a checkout: ci/ is next to the project")


def _workflow(name: str) -> dict:
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


def test_every_push_and_tag_run_keeps_its_own_concurrency_group() -> None:
    """Each main push is tested: a shared group would drop a queued one, so group as ci.yml does. The prefix is a
    literal: inside the release gate's call github.workflow is the caller's name, shared by every called workflow."""
    ci, intel = _workflow("ci.yml")["concurrency"], _workflow("intel-ci.yml")["concurrency"]
    assert intel["cancel-in-progress"] == ci["cancel-in-progress"]
    assert ci["group"].startswith("ci-") and ci["group"].endswith("|| github.event.pull_request.number || github.run_id }}")
    assert intel["group"] == "intel-ci-${{ github.event.pull_request.number || github.run_id }}"


def _requirements(specs: list[str]) -> dict[str, Requirement]:
    parsed = (Requirement(s) for s in specs if s.strip() and not s.lstrip().startswith("#"))
    return {canonicalize_name(r.name): r for r in parsed}


def test_the_test_cells_install_every_test_requirement() -> None:
    """A conda test cell gets only the package and config.yml's list, so that list carries the suite's own."""
    project = _REPO / "dokimi"
    suite = _requirements((project / "requirements-test.txt").read_text(encoding="utf-8").splitlines())
    package = _requirements(tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
                            ["project"]["dependencies"])
    listed = _requirements(yaml.safe_load((_REPO / "ci" / "config.yml").read_text(encoding="utf-8"))
                           ["test"]["requires"])
    missing = {name: str(r.specifier) for name, r in suite.items()
               if name not in package and name not in ("pytest-cov", "diff-cover")
               and (name not in listed or listed[name].specifier != r.specifier)}
    assert missing == {}


def _script(name: str, monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """A ci/ script as a module; build.py imports matrix.py from next to it."""
    monkeypatch.syspath_prepend(str(_REPO / "ci"))
    spec = importlib.util.spec_from_file_location(f"ci_{name}", _REPO / "ci" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_collects_from_a_scratch_directory_inside_a_broken_one(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a broken/ below the scratch directory is conda-build's: one above it, in TMPDIR, is not."""
    build = _script("build", monkeypatch)
    out, scratch = tmp_path / "out", tmp_path / "broken" / "tmp" / "scratch"
    (scratch / "linux-64").mkdir(parents=True)
    (scratch / "linux-64" / "dokimi-0.2.0-0.conda").write_bytes(b"new")
    assert build.collect(scratch, out) == [out / "dokimi-0.2.0-0.conda"]


def test_build_lists_only_the_packages_it_built(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """A package an earlier build left in --output is neither reported nor rewritten as this build's."""
    build = _script("build", monkeypatch)
    out, scratch = tmp_path / "out", tmp_path / "scratch" / "wheel"
    out.mkdir()
    scratch.mkdir(parents=True)
    (out / "dokimi-0.1.0-py3-none-any.whl").write_bytes(b"old")
    (scratch / "dokimi-0.2.0-py3-none-any.whl").write_bytes(b"new")
    assert build.collect(scratch.parent, out) == [out / "dokimi-0.2.0-py3-none-any.whl"]


def test_build_leaves_a_package_under_a_broken_directory_in_place(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """conda-build moves a package that fails its tests to broken/: collect neither moves nor lists it."""
    build = _script("build", monkeypatch)
    out, scratch = tmp_path / "out", tmp_path / "scratch"
    (scratch / "broken").mkdir(parents=True)
    (scratch / "linux-64").mkdir()
    failed = scratch / "broken" / "dokimi-0.2.0-py_0.conda"
    failed.write_bytes(b"failed")
    (scratch / "linux-64" / "dokimi-0.2.0-py_0.tar.bz2").write_bytes(b"built")
    assert build.collect(scratch, out) == [out / "dokimi-0.2.0-py_0.tar.bz2"]
    assert failed.read_bytes() == b"failed"
    assert not (out / failed.name).exists()


def test_build_refuses_two_packages_of_one_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Moved flat, the second would overwrite the first: collect names both and moves no package at all."""
    build = _script("build", monkeypatch)
    out, scratch = tmp_path / "out", tmp_path / "scratch"
    linux, noarch = (scratch / "conda" / "linux-64", scratch / "conda" / "noarch")
    for subdir in (linux, noarch):
        subdir.mkdir(parents=True)
        (subdir / "dokimi-0.2.0-0.conda").write_bytes(subdir.name.encode())
    (linux / "dokimi-0.1.0-0.conda").write_bytes(b"other")
    with pytest.raises(build.BuildError) as error:
        build.collect(scratch, out)
    assert str(error.value) == (f"two packages named dokimi-0.2.0-0.conda: {linux / 'dokimi-0.2.0-0.conda'}"
                                f" and {noarch / 'dokimi-0.2.0-0.conda'}")
    assert list(out.iterdir()) == []
    assert (linux / "dokimi-0.2.0-0.conda").read_bytes() == b"linux-64"
    assert (noarch / "dokimi-0.2.0-0.conda").read_bytes() == b"noarch"
    assert (linux / "dokimi-0.1.0-0.conda").read_bytes() == b"other"


def test_the_data_check_covers_the_files_of_the_test_it_replaces(monkeypatch: pytest.MonkeyPatch) -> None:
    """ci/test.py deselects test_default_data_files_ship_in_the_wheel: it checks the same files."""
    shown = subprocess.run([sys.executable, "-c", _script("test", monkeypatch).CHECK_DATA],
                           cwd=_REPO / "dokimi", capture_output=True, text=True, check=True)
    files = (registry._DEFAULT_REGISTRY, intents._DEFAULT_INTENTS, config.DEFAULT_PRODUCTS_PATH,
             spec.DEFAULT_SCHEMA_PATH)
    assert {Path(p).resolve() for p in shown.stdout.splitlines()} == {p.resolve() for p in files}


def test_the_matrix_holds_only_linux_the_workflow_runs_on(tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """intel-ci.yml's jobs run on Linux runners, so a recipe for every platform gets Linux cells only."""
    matrix = _script("matrix", monkeypatch)
    (tmp_path / "meta.yaml").write_text("package:\n  name: dokimi\n", encoding="utf-8")
    (tmp_path / "conda_build_config.yaml").write_text("python:\n  - 3.12\n", encoding="utf-8")
    cells = matrix.build_matrix("conda-build", tmp_path / "meta.yaml", "")["include"]
    assert [cell["platform"] for cell in cells] == ["linux"]


def test_a_pull_request_builds_the_newest_regular_python_only(tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """Other events build every declared version; a PR the newest one that is not free-threaded,
    or, when only free-threaded ones are declared, the newest of those rather than no build."""
    matrix = _script("matrix", monkeypatch)
    pythons = [matrix.Python(v, v) for v in ("3.11", "3.13", "3.14", "3.14t")]
    assert [p.version for p in matrix.for_event(pythons, "push")] == ["3.11", "3.13", "3.14", "3.14t"]
    assert [p.version for p in matrix.for_event(pythons, "pull_request")] == ["3.14"]
    only_free_threaded = [matrix.Python("3.14t", "3.14t")]
    assert [p.version for p in matrix.for_event(only_free_threaded, "pull_request")] == ["3.14t"]


def _pull_request_cells(*system: str) -> list[dict]:
    out = subprocess.run([sys.executable, str(_REPO / "ci" / "matrix.py"), "--event", "pull_request", *system],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)["include"]


def test_the_pull_request_matrix_still_runs_the_required_check() -> None:
    """main's ruleset requires `Linux Python 3.14`, intel-ci.yml's conda build job for the PR's one cell."""
    assert [f'{c["name"]} Python {c["python"]}' for c in _pull_request_cells()] == ["Linux Python 3.14"]
    assert [c["python"] for c in _pull_request_cells("--system", "wheel")] == ["3.14"]


@pytest.mark.parametrize(("line", "platforms"), [
    ("skip: true  # [win]", ["linux", "macos"]),
    ("skip: true  # [win]  # windows not supported", ["linux", "macos"]),
    ("skip: True  # [not linux]", ["linux"]),
    ("skip: true  # [py<311]", ["linux", "windows", "macos"]),
])
def test_a_skip_selector_rules_out_its_platform_as_conda_build_reads_it(
        line: str, platforms: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A comment after the selector keeps it a selector, as in conda-build's sel_pat."""
    matrix = _script("matrix", monkeypatch)
    recipe = tmp_path / "meta.yaml"
    recipe.write_text(f"package:\n  name: dokimi\nbuild:\n  {line}\n", encoding="utf-8")
    assert matrix.from_conda_recipe(recipe) == platforms


def _pyproject(tmp_path: Path, classifiers: list[str], requires: str = "") -> Path:
    path = tmp_path / "pyproject.toml"
    path.write_text(f"[project]\nname = 'dokimi'\nrequires-python = {requires!r}\n"
                    f"classifiers = {classifiers!r}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(("requires", "minors", "excluded"), [
    (">=3.11", [11, 14], ""),
    (">3.10", [10], ""),
    (">=3.10, <3.15", [10, 14], ""),
    (">=3.11", [10, 11], "3.10"),
    ("<3.13", [12, 13], "3.13"),
    ("<=3.13", [13], "3.13"),
    (">=3.10,!=3.12.*", [10, 12, 13], "3.12"),
    ("~=3.12", [11, 12], "3.11"),
    ("~=3.12.1", [12, 13], "3.13"),
    ("==3.12.*", [12, 13], "3.13"),
])
def test_every_classified_python_is_one_requires_python_admits(
        requires: str, minors: list[int], excluded: str, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """A classifier is tested on its newest patch release: >3.10 admits 3.10.1, <3.13 no 3.13."""
    matrix = _script("matrix", monkeypatch)
    path = _pyproject(tmp_path, [f"Programming Language :: Python :: 3.{m}" for m in minors],
                      requires)
    if not excluded:
        assert [python.version for python in matrix.from_pyproject(path)] == [
            f"3.{m}" for m in minors]
        return
    with pytest.raises(matrix.DeclarationError, match=f"classifies {excluded}, which"):
        matrix.from_pyproject(path)


@pytest.mark.parametrize(("classifiers", "platforms"), [
    (["Operating System :: POSIX"], ["linux"]),
    (["Operating System :: POSIX :: Linux"], ["linux"]),
    (["Operating System :: POSIX :: BSD :: FreeBSD", "Operating System :: POSIX :: Linux"],
     ["linux"]),
    (["Operating System :: Microsoft :: Windows :: Windows 11"], ["windows"]),
    (["Operating System :: POSIX :: BSD :: FreeBSD"], None),
])
def test_a_posix_sub_classifier_names_its_own_system_not_linux(
        classifiers: list[str], platforms: list[str] | None, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Only bare POSIX, POSIX :: Linux or Unix mean Linux; a FreeBSD-only project has no cells."""
    matrix = _script("matrix", monkeypatch)
    path = _pyproject(tmp_path, classifiers)
    if platforms is not None:
        assert matrix.from_os_classifiers(path) == platforms
        return
    with pytest.raises(matrix.DeclarationError, match="names no Operating System"):
        matrix.from_os_classifiers(path)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_wheel_requires_land_in_the_metadata_headers(newline: str,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Requires-Dist goes before the blank line that starts the description, LF or CRLF."""
    build = _script("build", monkeypatch)
    metadata = newline.join(["Metadata-Version: 2.4", "Name: dokimi", "", "Description.", ""])
    text = build.with_requirements(metadata, ["mkl", "numpy >=2"])
    message = email.message_from_string(text)
    assert message.get_all("Requires-Dist") == ["mkl", "numpy >=2"]
    assert message.get_payload().strip() == "Description."
    assert text.count(newline * 2) == 1 and ("\r\n" in text) == (newline == "\r\n")


def _renovate_and_exact_pins(config_text: str) -> tuple[dict[str, str], dict[str, str]]:
    """The pins renovate's ci/config.yml regex finds and the `==` pins of the test list, both by canonical name."""
    text = (_REPO / ".github" / "renovate.json5").read_text(encoding="utf-8")
    manager = text[text.index('managerFilePatterns: ["/^ci/config'):]
    literal = re.search(r"matchStrings: \[(\".*\")\]", manager)
    assert literal is not None
    pattern = re.compile(json.loads(literal.group(1)).replace("(?<", "(?P<"))
    found: dict[str, str] = {canonicalize_name(m["depName"]): m["currentValue"] for m in pattern.finditer(config_text)}
    exact = {n: str(next(iter(r.specifier)).version) for n, r in _requirements(
        yaml.safe_load(config_text)["test"]["requires"]).items()
        if str(r.specifier).startswith("==")}
    return found, exact


def test_renovate_bumps_the_exact_pins_in_ci_config() -> None:
    """The pins in ci/config.yml must equal requirements-test.txt, so renovate's regex has to find each one."""
    found, exact = _renovate_and_exact_pins((_REPO / "ci" / "config.yml").read_text(encoding="utf-8"))
    assert found == exact
    assert "mypy" in found


def test_renovate_finds_a_mixed_case_exact_pin_under_its_canonical_name() -> None:
    """The regex reads "PyYAML ==6.0.1" as written, the test list as pyyaml: both sides key it by canonical name."""
    found, exact = _renovate_and_exact_pins(
        'test:\n  requires:\n    - "pytest >=9"\n    - "PyYAML ==6.0.1"\n    - "Foo_Bar ==1.2"\n')
    assert found == exact == {"pyyaml": "6.0.1", "foo-bar": "1.2"}


def _renovate_patterns(file_pattern: str) -> list[re.Pattern[str]]:
    """The matchStrings of every renovate regex manager whose managerFilePatterns is file_pattern."""
    text = (_REPO / ".github" / "renovate.json5").read_text(encoding="utf-8")
    patterns = []
    for block in text.split(f'managerFilePatterns: ["{file_pattern}"]')[1:]:
        literal = re.search(r"matchStrings: \[(\".*\")\]", block)
        assert literal is not None
        patterns.append(re.compile(json.loads(literal.group(1)).replace("(?<", "(?P<")))
    return patterns


def test_renovate_bumps_every_miniforge_and_conda_build_pin_of_intel_ci() -> None:
    """Each setup-miniconda step and the conda-build install carry one pin, and renovate's regexes find them all."""
    path = _WORKFLOWS / "intel-ci.yml"
    text = path.read_text(encoding="utf-8")
    steps = [step for job in _workflow("intel-ci.yml")["jobs"].values() for step in job["steps"]]
    miniforge = [str(step["with"]["miniforge-version"]) for step in steps
                 if str(step.get("uses", "")).startswith("conda-incubator/setup-miniconda@")]
    conda_build = re.findall(r'"conda-build ==([^"]+)"', text)
    found = [m["currentValue"] for pattern in _renovate_patterns(r"/^\\.github/workflows/intel-ci\\.yml$/")
             for m in pattern.finditer(text)]
    assert len(miniforge) == 3 and len(set(miniforge)) == 1 and len(conda_build) == 1
    assert sorted(found) == sorted([*miniforge, *conda_build])
    assert "conda-build ==" in next(step["run"] for step in steps if step.get("name") == "Install conda-build")
