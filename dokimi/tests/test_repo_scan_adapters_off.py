# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1750: `repo scan` says once per adapter that is off when the guidance names its commands.

With the `pytest`, `make`, `cmake`, `bazel` or `pre-commit` adapter off, such a command or a Bazel label gives no claim; the report's
`adapters_off`, a line after the header and an `info` finding `adapter-off` name the places and why the adapter is
off, and no count, status or exit code changes (contract §8, the adapters table).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.artifacts import schema_errors
from repo_eval_fixture import cli_parser

MANIFEST = """schema: repo_manifest.v1
id: toy
source: {url: https://github.com/example/toy}
guidance:
  globs: [AGENTS.md]
"""
AGENTS = "# Toy\n\nRead `CHANGELOG.md`.\n\nRun `make lint` and `pytest tests/test_x.py`.\n"
PYTEST_OFF = "no pytest.ini, tox.ini, conftest.py, test file, [tool.pytest] or [tool:pytest]"
MAKE_NOTE = ("make commands at AGENTS.md:5 are not checked: the make adapter is off (no GNUmakefile, makefile or "
             "Makefile at the root); list it in build_systems")
PYTEST_NOTE = (f"pytest commands at AGENTS.md:5 are not checked: the pytest adapter is off ({PYTEST_OFF}); "
               "list it in build_systems")


def _repo(root: Path, files: dict[str, str], manifest: str = MANIFEST) -> Path:
    for rel, text in {".github/dokimi/repo.yaml": manifest, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(root: Path, capsys, *flags: str) -> str:
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"), *flags])
    args.func(args)
    return capsys.readouterr().out


def _doc(root: Path, capsys) -> dict:
    return json.loads(_scan(root, capsys, "--json"))


def _off(root: Path, capsys) -> dict[str, dict]:
    return {x["adapter"]: x for x in _doc(root, capsys)["data"].get("adapters_off", [])}


def test_make_and_pytest_commands_with_their_adapters_off_get_one_note_each(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": AGENTS, "CHANGELOG.md": "- `make docs`\n"})
    doc = _doc(root, capsys)
    assert doc["data"]["adapters_off"] == [
        {"adapter": "make", "places": ["AGENTS.md:5"], "count": 1,
         "reason": "no GNUmakefile, makefile or Makefile at the root"},
        {"adapter": "pytest", "places": ["AGENTS.md:5"], "count": 1, "reason": PYTEST_OFF}]
    assert schema_errors("repo_readiness.v1", doc["data"]) == []
    lines = _scan(root, capsys).splitlines()
    assert lines[1:3] == [f"  {MAKE_NOTE}", f"  {PYTEST_NOTE}"]  # right after the header, `adapters: none (detected)`
    findings = [f for s in doc["subjects"] for f in s["findings"] if f["code"] == "adapter-off"]
    assert findings == [{"level": "info", "code": "adapter-off", "message": MAKE_NOTE, "file": "AGENTS.md", "line": 5},
                        {"level": "info", "code": "adapter-off", "message": PYTEST_NOTE, "file": "AGENTS.md", "line": 5}]


def test_the_note_changes_no_count_status_or_exit_code(tmp_path, capsys):
    with_commands = _doc(_repo(tmp_path / "a", {"AGENTS.md": AGENTS, "CHANGELOG.md": ""}), capsys)
    without = _doc(_repo(tmp_path / "b", {"AGENTS.md": "# Toy\n\nRead `CHANGELOG.md`.\n", "CHANGELOG.md": ""}), capsys)
    assert with_commands["data"]["counts"] == without["data"]["counts"] == {"ok": 1, "unresolved": 0, "fail": 0, "total": 1}
    assert with_commands["data"]["incomplete"] is False and with_commands["data"]["warnings"] == []
    gate = cli_parser().parse_args(["repo", "scan", str(tmp_path / "a"), "--manifest",
                                    str(tmp_path / "a/.github/dokimi/repo.yaml"), "--fail-on", "fail"])
    gate.func(gate)  # a failed gate exits 1 (SystemExit), which fails the test
    assert "make commands at AGENTS.md:5" in capsys.readouterr().out


def test_a_cmake_command_with_the_adapter_off(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "```sh\ncmake -S . -B build -DUSE_X=ON\n```\n"})
    assert _off(root, capsys) == {"cmake": {"adapter": "cmake", "places": ["AGENTS.md:2"], "count": 1,
                                            "reason": "no CMakeLists.txt at the root"}}


def test_a_bazel_label_and_command_with_the_adapter_off(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": "- The library is `//src:lib`.\n\n```sh\nbazel test //tests:all\n```\n"})
    off = _off(root, capsys)
    assert off == {"bazel": {"adapter": "bazel", "places": ["AGENTS.md:1", "AGENTS.md:4"], "count": 2,
                             "reason": "no MODULE.bazel, WORKSPACE, WORKSPACE.bazel or .bazelrc at the root"}}
    assert ("  bazel commands and labels at AGENTS.md:1 and AGENTS.md:4 are not checked: the bazel adapter is off (no "
            "MODULE.bazel, WORKSPACE, WORKSPACE.bazel or .bazelrc at the root); list it in build_systems"
            ) in _scan(root, capsys).splitlines()


@pytest.mark.parametrize("fence, places", [
    ('```starlark\nload("//tools:defs.bzl", "my_macro")\n```\n', ["AGENTS.md:1"]),
    ('```python\ncc_library(name = "x", deps = ["//src:gone"])\n```\n', ["AGENTS.md:1"]),  # reads as BUILD code
    ("```python\nprint(run())\n```\n", None),  # plain Python: no Bazel to check
])
def test_a_fence_of_build_code_with_the_adapter_off(tmp_path, capsys, fence, places):
    off = _off(_repo(tmp_path, {"AGENTS.md": fence}), capsys)
    assert (off["bazel"]["places"] if off else None) == places


@pytest.mark.parametrize("files", [
    {"Makefile": "lint:\n\techo lint\n"},  # make detected
    {"pytest.ini": "[pytest]\n"},  # pytest detected
])
def test_an_adapter_that_is_on_gets_no_note(tmp_path, capsys, files):
    off = _off(_repo(tmp_path, {"AGENTS.md": AGENTS, **files}), capsys)
    assert set(off) == {"make", "pytest"} - {"make" if "Makefile" in files else "pytest"}


def test_with_build_systems_the_reason_is_the_manifest(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": AGENTS, "Makefile": "lint:\n\techo\n"}, MANIFEST + "build_systems: [cmake]\n")
    off = _off(root, capsys)
    assert {a: x["reason"] for a, x in off.items()} == {"make": "the manifest's build_systems does not list it",
                                                        "pytest": "the manifest's build_systems does not list it"}


def test_a_command_in_a_file_the_scan_does_not_read_gives_no_note(tmp_path, capsys):
    files = {"AGENTS.md": "# Toy\n\nRead `CHANGELOG.md`.\n", "CHANGELOG.md": "- `make docs` and `pytest t/test_a.py`\n"}
    doc = _doc(_repo(tmp_path, files), capsys)
    assert "adapters_off" not in doc["data"]
    assert doc["data"]["referenced_unscanned"][0]["file"] == "CHANGELOG.md"  # read once more for its counts, no note


def test_the_note_names_two_places_and_counts_the_rest(tmp_path, capsys):
    agents = "".join(f"- `make t{i}`\n" for i in range(1, 6)) + "- `make t1`\n"
    root = _repo(tmp_path, {"AGENTS.md": agents})
    assert _off(root, capsys)["make"]["count"] == 6
    assert ("  make commands at AGENTS.md:1, AGENTS.md:2 and 4 more are not checked: the make adapter is off (no "
            "GNUmakefile, makefile or Makefile at the root); list it in build_systems") in _scan(root, capsys).splitlines()


@pytest.mark.parametrize("command, adapter", [
    ("make -j4", None),  # options only: nothing a make adapter would check
    ("python setup.py build", None),  # python is the pytest adapter's only as `python -m pytest`
    ("python -m pytest tests/test_a.py", "pytest"),
    ("python3 setup.py build", None),
    ("python tools/gen.py --out docs/api.md", None),  # a script's own arguments are not pytest's
    ("pre-commit run ruff", "pre-commit"),  # a hook id is the word the adapter checks (#2227)
    ("pre-commit run --all-files", None),  # options only: names no hook
    ("pre-commit install", None),
    ("pre-commit run", None),  # no hook id after run
    ("pre-commit try-repo ../hooks ruff", None),  # only `run` takes a hook id there
    ('pre-commit run "$HOOK"', None),  # a computed hook id is no hook the scan can name
    ("pre-commit run ${HOOK}", None),
    ("make -j4 && git diff src/x.py", None),  # a command no adapter reads
])
def test_which_commands_count(tmp_path, capsys, command, adapter):
    off = _off(_repo(tmp_path, {"AGENTS.md": f"- `{command}`\n"}), capsys)
    assert list(off) == ([adapter] if adapter else [])


PRECOMMIT_NOTE = ("pre-commit commands at AGENTS.md:3 are not checked: the pre-commit adapter is off (no "
                  ".pre-commit-config.yaml at the root); list it in build_systems")
HOOK_LINE = "# Toy\n\nRun `pre-commit run gone-hook --all-files` and `make lint`.\n"


def test_a_pre_commit_hook_with_the_adapter_off_gets_one_note(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": HOOK_LINE})
    doc = _doc(root, capsys)
    assert doc["data"]["adapters_off"] == [
        {"adapter": "make", "places": ["AGENTS.md:3"], "count": 1,
         "reason": "no GNUmakefile, makefile or Makefile at the root"},
        {"adapter": "pre-commit", "places": ["AGENTS.md:3"], "count": 1,
         "reason": "no .pre-commit-config.yaml at the root"}]
    assert schema_errors("repo_readiness.v1", doc["data"]) == []
    assert f"  {PRECOMMIT_NOTE}" in _scan(root, capsys).splitlines()
    findings = [f["message"] for s in doc["subjects"] for f in s["findings"] if f["code"] == "adapter-off"]
    assert PRECOMMIT_NOTE in findings


def test_the_same_hook_named_twice_is_one_note_with_two_places(tmp_path, capsys):
    agents = "- `pre-commit run gone-hook`\n- `pre-commit run gone-hook`\n"
    off = _off(_repo(tmp_path, {"AGENTS.md": agents}), capsys)
    assert off["pre-commit"]["places"] == ["AGENTS.md:1", "AGENTS.md:2"] and len(off) == 1


@pytest.mark.parametrize("files, manifest", [
    ({".pre-commit-config.yaml": "repos: []\n"}, MANIFEST),  # detected
    ({}, MANIFEST + "build_systems: [pre-commit]\n"),  # listed in the manifest
])
def test_a_pre_commit_adapter_that_is_on_gets_no_note(tmp_path, capsys, files, manifest):
    off = _off(_repo(tmp_path, {"AGENTS.md": HOOK_LINE, **files}, manifest), capsys)
    assert "pre-commit" not in off


def test_with_build_systems_the_pre_commit_reason_is_the_manifest(tmp_path, capsys):
    root = _repo(tmp_path, {"AGENTS.md": HOOK_LINE, ".pre-commit-config.yaml": "repos: []\n"},
                 MANIFEST + "build_systems: [make]\n")
    assert _off(root, capsys)["pre-commit"]["reason"] == "the manifest's build_systems does not list it"


def test_a_report_entry_of_another_shape_gives_no_note():
    from dokimi.repos.l0.adapters_off import adapters_off_notes

    good = {"adapter": "make", "places": ["A.md:2"], "reason": "r"}
    bad = ["x", {"adapter": "make", "places": "A.md:2"}, {"adapter": "make", "places": []}]
    assert adapters_off_notes({"adapters_off": [*bad, good]}) == [
        ("make commands at A.md:2 are not checked: the make adapter is off (r); list it in build_systems", "A.md:2")]
    assert adapters_off_notes({"adapters_off": bad}) == [] and adapters_off_notes({}) == []
