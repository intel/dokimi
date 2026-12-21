# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for the L0 scan (repos/l0): generic claim checks, build-system adapters, static merge."""

from __future__ import annotations

import json
import re
import subprocess
import warnings
from functools import partial
from pathlib import Path

import pytest

from dokimi.artifacts import load_artifact
from dokimi.commands._shared import print_scan_text
from dokimi.repos import parse_manifest
from dokimi.repos.l0 import branches, scan_repo
from dokimi.repos.source import READ_MANY_LIMIT, GitTree, WorkTree
from repo_eval_fixture import cli_parser
from tests.growth_timing import GROWTH_LIMIT, growth

MANIFEST = {
    "schema": "repo_manifest.v1",
    "id": "toy",
    "source": {"url": "https://github.com/acme/toy"},
    "eval_dir": "dev/evals",
    "guidance": {"globs": ["**/AGENTS.md"], "also_scan": ["CONTRIBUTING.md"]},
    "entry_points": {"grade": "true"},
    "tasks": "dev/evals/tasks",
    "build_systems": ["bazel", "make", "cmake", "pytest", "pre-commit"],
}

FENCE = "```"
AGENTS = f"""# Toy
See [the header](src/a.h), [gone](missing.md), [blob](https://github.com/acme/toy/blob/main/src/a.h),
[blob gone](https://github.com/acme/toy/tree/main/nowhere), [site](https://example.com/x) and [top](#toy).
Paths: `src/a.h`, `a.h`, `src/*.h`, `docs/*.xyz`, `src/*.xyz`, `src/missing.h`, `out/gen.h`, `inner/x.py`, `Makefile`, `<out>/a.h`, `{{run_dir}}/x.json`.
Names: `ToyWidget`, `GhostWidget`, `OnlyInDocs`.
Labels: `//lib:core`, `//lib:nope`, `//pkg2:gen_extra`, `//nopkg:x`, `@other//x:y`, `@toy//lib:core`,
`//lib/...`, `//conditions:default`.

{FENCE}bash
bazel build --config=opt //lib:core
bazel test --config=nope //lib:core
`make all`
make lib_foo
make ghost
make VERBOSE=1
cmake -S . -B build -DTOY_GPU=ON -DCMAKE_BUILD_TYPE=Release -DNOPE=1
pytest tests/test_x.py::test_one
python -m pytest tests/test_x.py::test_two
pre-commit run clang-format
pre-commit run ghost
$ python3 tools/missing.py
{FENCE}

{FENCE}starlark
my_macro(
    name = "x",
    anything = 1,
)
strict(
    name = "y",
    bogus = 2,
)
unknown_rule(name = "z")
{FENCE}
"""

FILES = {
    "AGENTS.md": AGENTS,
    "CONTRIBUTING.md": "Run `make all`.\n",
    "README.md": "OnlyInDocs\n",
    "MODULE.bazel": 'module(name = "toy")\n',
    ".bazelrc": "build:opt --copt=-O2\ntry-import %workspace%/user.bazelrc\n",
    "user.bazelrc": "build:fast --jobs=8\n",
    "BUILD": "",
    "defs.bzl": "def my_macro(name, srcs = [], **kwargs):\n    pass\n\ndef strict(name, deps = []):\n    pass\n",
    "lib/BUILD": 'cc_library(name = "core")\n',
    "pkg2/BUILD": 'load("//:defs.bzl", "my_macro")\nmy_macro(name = "gen")\n',
    "Makefile": "all:\n\techo all\nlib_%:\n\techo $@\n$(OBJ):\n\techo\n",
    "CMakeLists.txt": 'option(TOY_GPU "gpu" OFF)\n',
    ".pre-commit-config.yaml": "repos:\n- repo: local\n  hooks:\n  - id: clang-format\n",
    "tests/test_x.py": "def test_one():\n    pass\n",
    "pyproject.toml": "[tool.pytest.ini_options]\n",
    "src/a.h": "struct ToyWidget {};\n",
    "deep/inner/x.py": "",
    "dev/evals/tasks/t/task.json": "{}",
}


def _repo(root: Path, files: dict[str, str] = FILES) -> str:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "toy")
    return git("rev-parse", "HEAD")


def _statuses(payload: dict) -> dict[tuple[str, str], str]:
    return {(c["kind"], c["claim"]): c["status"] for c in payload["claims"]}


@pytest.fixture
def toy(tmp_path):
    root = tmp_path / "toy"
    sha = _repo(root)
    return root, sha


def test_generic_checks_and_adapters(toy):
    root, sha = toy
    payload = scan_repo(GitTree(root / ".git", sha), parse_manifest(MANIFEST))
    got = _statuses(payload)
    expected = {
        ("link", "src/a.h"): "ok",
        ("link", "missing.md"): "fail",
        ("link", "https://github.com/acme/toy/blob/main/src/a.h"): "ok",
        ("link", "https://github.com/acme/toy/tree/main/nowhere"): "fail",
        ("path", "src/a.h"): "ok",
        ("path", "a.h"): "ok_basename",
        ("path", "src/*.h"): "ok",
        ("path", "docs/*.xyz"): "unresolved",  # no docs/: like out/gen.h, a build may create it
        ("path", "src/*.xyz"): "fail",  # src/ exists and holds no such file: like src/missing.h
        ("path", "src/missing.h"): "fail",  # src/ exists, so the file is gone, not yet to be built
        ("path", "out/gen.h"): "unresolved",  # no out/ anywhere: a build may create it
        ("path", "inner/x.py"): "ok_suffix",  # deep/inner/x.py
        ("path", "Makefile"): "ok",
        ("path", "<out>/a.h"): "ok",  # a.h exists below some directory
        ("path", "{run_dir}/x.json"): "unresolved",  # the root is not in the tree
        ("identifier", "ToyWidget"): "ok",
        # not in the code: a bare name may be external, so unresolved unless .dokimi/scan.toml opts in (#851)
        ("identifier", "GhostWidget"): "unresolved_identifier",
        ("identifier", "OnlyInDocs"): "unresolved_identifier",  # prose is not code
        ("bazel_label", "//lib:core"): "ok",
        ("bazel_label", "//lib:nope"): "fail",
        ("bazel_label", "//pkg2:gen_extra"): "unresolved",  # pkg2/BUILD calls a macro
        ("bazel_label", "//nopkg:x"): "fail",
        ("bazel_label", "@other//x:y"): "unresolved",
        ("bazel_label", "@toy//lib:core"): "ok",
        ("bazel_label", "//lib/..."): "ok",
        ("bazel_config", "opt"): "ok",
        ("bazel_config", "nope"): "fail",
        ("shell_fence", "`make all`"): "fail",
        ("make_target", "all"): "ok",
        ("make_target", "lib_foo"): "ok",
        ("make_target", "ghost"): "unresolved",  # $(OBJ) rules are not expanded
        ("make_var", "VERBOSE=1"): "fail",
        ("cmake_var", "TOY_GPU"): "ok",
        ("cmake_var", "CMAKE_BUILD_TYPE"): "ok",
        ("cmake_var", "NOPE"): "fail",
        ("pytest_path", "tests/test_x.py"): "ok",
        ("pytest_node", "tests/test_x.py::test_one"): "ok",
        ("pytest_node", "tests/test_x.py::test_two"): "fail",
        ("precommit_hook", "clang-format"): "ok",
        ("precommit_hook", "ghost"): "fail",
        ("script_path", "tools/missing.py"): "unresolved",
        ("starlark_macro", "my_macro"): "ok",
        ("starlark_kwarg", "my_macro(anything=)"): "unresolved",
        ("starlark_kwarg", "strict(bogus=)"): "fail",
        ("starlark_macro", "unknown_rule"): "unresolved",
    }
    assert {k: got.get(k) for k in expected} == expected
    assert not any(k[1] in ("https://example.com/x", "#toy", "//conditions:default") for k in got)
    assert payload["files"] == ["AGENTS.md", "CONTRIBUTING.md"]
    assert payload["counts"]["total"] == len(payload["claims"])
    assert payload["by_source"]["repository"] is None and payload["static"] is None
    line = next(c["line"] for c in payload["claims"] if c["claim"] == "nope")
    assert AGENTS.splitlines()[line - 1].startswith("bazel test --config=nope")


def test_work_tree_and_git_tree_agree(toy):
    root, sha = toy
    manifest = parse_manifest(MANIFEST)
    from_git = scan_repo(GitTree(root / ".git", sha), manifest)
    from_dir = scan_repo(WorkTree(root), manifest)
    assert from_git["claims"] == from_dir["claims"]


def test_adapters_are_detected_when_not_declared(toy):
    root, sha = toy
    raw = {k: v for k, v in MANIFEST.items() if k != "build_systems"}
    payload = scan_repo(GitTree(root / ".git", sha), parse_manifest(raw))
    assert payload["adapters_detected"] is True
    assert payload["adapters"] == ["bazel", "make", "cmake", "pytest", "pre-commit"]


def test_undeclared_adapter_makes_no_claims(toy):
    root, sha = toy
    payload = scan_repo(GitTree(root / ".git", sha), parse_manifest(dict(MANIFEST, build_systems=["make"])))
    kinds = {c["kind"] for c in payload["claims"]}
    assert "make_target" in kinds
    assert not kinds & {"bazel_label", "bazel_config", "cmake_var", "pytest_node", "precommit_hook"}


def test_static_output_is_merged_and_replaces_framework_claims(toy):
    root, sha = toy
    line = next(n for n, text in enumerate(AGENTS.splitlines(), 1) if text.startswith("Paths:"))
    static = {"schema": "repo_static.v1", "files": ["AGENTS.md"],
              "claims": [{"file": "AGENTS.md", "line": line, "status": "fail", "kind": "path",
                          "claim": "src/a.h", "why": "repository policy"},
                         {"file": "AGENTS.md", "line": 1, "status": "ok_policy", "claim": "Toy"}]}
    payload = scan_repo(GitTree(root / ".git", sha), parse_manifest(MANIFEST), static)
    assert payload["static"] == {"errors": [], "claims": 2, "superseded": 1, "extra": {"files": ["AGENTS.md"]}}
    replaced = [c for c in payload["claims"] if c["claim"] == "src/a.h" and c["line"] == line]
    assert [(c["source"], c["status"]) for c in replaced] == [("repository", "fail")]
    assert payload["by_source"]["repository"] == {"ok": 1, "unresolved": 0, "fail": 1, "total": 2}
    framework = payload["by_source"]["framework"]["total"]
    assert payload["counts"]["total"] == framework - 1 + 2


def test_invalid_static_output_is_reported_not_merged(toy):
    root, sha = toy
    payload = scan_repo(GitTree(root / ".git", sha), parse_manifest(MANIFEST),
                        {"schema": "repo_static.v1", "claims": [{"file": "AGENTS.md", "status": "bad"}]})
    assert payload["static"]["errors"] and payload["static"]["claims"] == 0
    assert all(c["source"] == "framework" for c in payload["claims"])


@pytest.mark.outcome("cjm-repo-scan")
def test_scan_command_writes_a_valid_artifact(toy, tmp_path, capsys):
    root, sha = toy
    manifest_file = tmp_path / "m.json"
    manifest_file.write_text(json.dumps(MANIFEST), encoding="utf-8")
    out = tmp_path / "readiness.json"
    argv = ["repo", "scan", f"{root}@{sha}", "--manifest-file", str(manifest_file), "--out", str(out)]
    args = cli_parser().parse_args(argv)
    args.func(args)
    printed = capsys.readouterr().out
    assert "toy: 1 guidance file and 1 also_scan doc in " in printed and "FAIL AGENTS.md:" in printed
    data = load_artifact("repo_readiness", out)
    assert data["schema_version"] == "repo_readiness.v1" and data["repo"]["sha"] == sha

    args = cli_parser().parse_args(argv + ["--fail-on", "fail"])
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    assert capsys.readouterr().err == ""  # the scan is complete: the FAIL lines say why


@pytest.mark.outcome("cjm-repo-scan")
@pytest.mark.parametrize("files, err", [
    # every claim passes and the guidance is there: the gate passes
    ({"AGENTS.md": "# Clean\n\nNothing here to check.\n", "CONTRIBUTING.md": "Read first.\n"}, None),
    # no guidance file: nothing is checked, so the gate fails with zero failed claims, and says why
    ({"README.md": "Read first.\n"},
     "✗ scan incomplete: guidance/also_scan matches no file: CONTRIBUTING.md; no guidance file to scan\n"),
])
def test_fail_on_fail_follows_the_result_not_the_flag(tmp_path, capsys, files, err):
    root = tmp_path / "clean"
    sha = _repo(root, files)
    manifest_file = tmp_path / "m.json"
    manifest_file.write_text(json.dumps(MANIFEST), encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", f"{root}@{sha}", "--manifest-file", str(manifest_file),
                                      "--fail-on", "fail"])
    if err:
        with pytest.raises(SystemExit) as exc:
            args.func(args)
        assert exc.value.code == 1
        assert capsys.readouterr().err == err
    else:
        args.func(args)
        assert capsys.readouterr().err == ""


def _scan_argv(tmp_path: Path, files: dict[str, str]) -> list[str]:
    """`repo scan` of a new repository holding ``files``, with guidance globs for AGENTS.md and
    CLAUDE.md and CONTRIBUTING.md in ``also_scan``."""
    root = tmp_path / "r"
    sha = _repo(root, files)
    manifest_file = tmp_path / "m.json"
    guidance = {"globs": ["**/AGENTS.md", "**/CLAUDE.md"], "also_scan": ["CONTRIBUTING.md"]}
    manifest_file.write_text(json.dumps(dict(MANIFEST, guidance=guidance)), encoding="utf-8")
    return ["repo", "scan", f"{root}@{sha}", "--manifest-file", str(manifest_file)]


def _exit_code(argv: list[str]) -> int | str | None:
    args = cli_parser().parse_args(argv)
    try:
        args.func(args)
    except SystemExit as exc:
        return exc.code
    return None


CLEAN = "# Clean\n\nNothing here to check.\n"
NO_CLAUDE = "guidance glob matches no file: **/CLAUDE.md"


def test_a_missing_also_scan_file_is_named_as_the_cause(tmp_path, capsys):
    argv = _scan_argv(tmp_path, {"AGENTS.md": CLEAN})
    reason = "guidance/also_scan matches no file: CONTRIBUTING.md"
    out = tmp_path / "readiness.json"
    assert _exit_code(argv + ["--out", str(out)]) is None
    captured = capsys.readouterr()
    assert captured.err == ""  # without --fail-on fail the reason is only in the summary
    lines = captured.out.splitlines()
    assert lines[1:6] == ["  claims: 0 (ok 0, unresolved 0, fail 0)", "  settings: none (defaults)", f"  warning: {NO_CLAUDE}",
                          f"  warning: {reason}", f"  incomplete: {reason} (repo scan --fail-on fail exits 1)"]
    data = load_artifact("repo_readiness", out)
    assert data["warnings"] == [NO_CLAUDE, reason]
    assert data["incomplete"] is True and data["incomplete_reasons"] == [reason]

    assert _exit_code(argv + ["--fail-on", "fail"]) == 1
    assert capsys.readouterr().err == f"✗ scan incomplete: {reason}\n"


def test_an_invalid_static_file_still_says_why_an_incomplete_scan_fails(tmp_path, capsys):
    argv = _scan_argv(tmp_path, {"AGENTS.md": CLEAN})
    static = tmp_path / "bad.json"
    static.write_text(json.dumps({"schema": "nope"}), encoding="utf-8")
    reason = "guidance/also_scan matches no file: CONTRIBUTING.md"
    assert _exit_code(argv + ["--static", str(static), "--fail-on", "fail"]) == 1
    err = capsys.readouterr().err.splitlines()
    assert any(line.startswith("✗ --static output not merged: ") for line in err)
    assert f"✗ scan incomplete: {reason}" in err


def test_a_glob_that_matches_nothing_alone_keeps_the_scan_complete(tmp_path, capsys):
    argv = _scan_argv(tmp_path, {"AGENTS.md": CLEAN, "CONTRIBUTING.md": "Read first.\n"})
    out = tmp_path / "readiness.json"
    assert _exit_code(argv + ["--out", str(out), "--fail-on", "fail"]) is None
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert f"  warning: {NO_CLAUDE}" in lines
    assert not [line for line in lines if line.startswith("  incomplete:")] and captured.err == ""
    data = load_artifact("repo_readiness", out)
    assert data["warnings"] == [NO_CLAUDE]
    assert data["incomplete"] is False and data["incomplete_reasons"] == []


COUNT_FILES = {"AGENTS.md": CLEAN, "CONTRIBUTING.md": CLEAN, "ci/README.md": CLEAN}


def _count_argv(tmp_path: Path, globs: list[str], also_scan: list[str]) -> list[str]:
    """`repo scan` of ``COUNT_FILES`` with the given guidance globs and ``also_scan`` entries (#1876)."""
    root = tmp_path / "r"
    sha = _repo(root, COUNT_FILES)
    manifest_file = tmp_path / "m.json"
    manifest = dict(MANIFEST, id="count-repro", guidance={"globs": globs, "also_scan": also_scan})
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    return ["repo", "scan", f"{root}@{sha}", "--manifest-file", str(manifest_file)]


@pytest.mark.parametrize("globs, also_scan, counts", [
    (["AGENTS.md"], ["CONTRIBUTING.md", "ci/README.md"], "1 guidance file and 2 also_scan docs"),
    (["AGENTS.md"], ["CONTRIBUTING.md"], "1 guidance file and 1 also_scan doc"),
    (["AGENTS.md", "CONTRIBUTING.md"], [], "2 guidance files"),
    (["NOPE.md"], ["CONTRIBUTING.md"], "0 guidance files and 1 also_scan doc"),
    (["*.md"], ["CONTRIBUTING.md"], "2 guidance files"),  # a file both match is guidance, counted once
])
def test_the_first_line_of_a_scan_counts_guidance_files_and_also_scan_docs_apart(tmp_path, capsys, globs, also_scan, counts):
    assert _exit_code(_count_argv(tmp_path, globs, also_scan)) is None
    assert capsys.readouterr().out.splitlines()[0].startswith(f"count-repro: {counts} in ")


def test_files_lists_every_file_read_and_also_scan_files_the_docs_among_them(tmp_path, capsys):
    argv = _count_argv(tmp_path, ["AGENTS.md"], ["CONTRIBUTING.md", "ci/README.md"])
    out = tmp_path / "readiness.json"
    assert _exit_code(argv + ["--out", str(out)]) is None
    capsys.readouterr()
    data = load_artifact("repo_readiness", out)
    assert data["files"] == ["AGENTS.md", "CONTRIBUTING.md", "ci/README.md"]
    assert data["also_scan_files"] == ["CONTRIBUTING.md", "ci/README.md"]

    assert _exit_code(argv + ["--json"]) is None
    summary = json.loads(capsys.readouterr().out)["summary"]
    assert (summary["files"], summary["also_scan_files"]) == (3, 2)


def test_the_json_summary_has_no_also_scan_files_fact_without_docs(tmp_path, capsys):
    assert _exit_code(_count_argv(tmp_path, ["AGENTS.md", "CONTRIBUTING.md"], []) + ["--json"]) is None
    summary = json.loads(capsys.readouterr().out)["summary"]
    assert summary["files"] == 2 and "also_scan_files" not in summary


def test_a_file_named_by_also_is_guidance_even_when_also_scan_matches_it(toy):
    root, sha = toy
    manifest = parse_manifest(dict(MANIFEST, guidance={"globs": ["NOPE.md"], "also_scan": ["CONTRIBUTING.md"]}))
    tree = GitTree(root / ".git", sha)
    payload = scan_repo(tree, manifest, also=("CONTRIBUTING.md",))
    assert (payload["files"], payload["also_scan_files"]) == (["CONTRIBUTING.md"], [])
    payload = scan_repo(tree, manifest, also=("AGENTS.md",))
    assert (payload["files"], payload["also_scan_files"]) == (["AGENTS.md", "CONTRIBUTING.md"], ["CONTRIBUTING.md"])


def test_a_report_without_also_scan_files_prints_every_file_as_guidance(toy, capsys):
    root, sha = toy
    manifest = parse_manifest(MANIFEST)
    payload = scan_repo(GitTree(root / ".git", sha), manifest)
    assert payload["also_scan_files"] == ["CONTRIBUTING.md"]
    del payload["also_scan_files"]
    print_scan_text(manifest, payload, [])
    assert capsys.readouterr().out.startswith("toy: 2 guidance files in ")


def _pre_commit(args: str, hook: str = "no-commit-to-branch") -> dict[str, str]:
    """dpnp's `.pre-commit-config.yaml` shape: the hook's `args:` on line 17, as there."""
    fillers = "".join(f"    -   id: filler-{i}\n" for i in range(11))
    return {".pre-commit-config.yaml": "repos:\n-   repo: https://github.com/pre-commit/pre-commit-hooks\n"
                                       f"    rev: v5.0.0\n    hooks:\n{fillers}    -   id: {hook}\n        args: {args}\n"}


def _path_verdict(tmp_path: Path, claim: str, files: dict[str, str], guide: str = "AGENTS.md") -> tuple[str, str]:
    root = tmp_path / "b"
    sha = _repo(root, {guide: f"Work on a branch, not on `{claim}`.\n", **files})
    payload = scan_repo(GitTree(root / ".git", sha), parse_manifest(MANIFEST))
    return next((c["status"], c["why"]) for c in payload["claims"] if c["claim"] == claim)


_DPNP = '[--branch, "master", --pattern, "maintenance/.*"]'
_PUSH = {".github/workflows/ci.yml": 'name: ci\non:\n  push:\n    branches: [main, "release/**"]\njobs: {}\n'}


@pytest.mark.parametrize("claim, files, why", [
    ("maintenance/*", _pre_commit(_DPNP), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    ("maintenance/*", _pre_commit("[--pattern=maintenance/.*]"), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    # what the hook's argparse also reads: a value attached to `-p`/`-b`, and a prefix of the long option
    ("maintenance/*", _pre_commit("[-pmaintenance/.*]"), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    ("maintenance/*", _pre_commit("[--pat, maintenance/.*]"), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    ("release/1.x", _pre_commit("[--bra=release/1.x]"), "branch of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    ("release/1.x", _pre_commit("[-b=release/1.x]"), "branch of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    # an arg that is not a string, and an option whose value is not one, are passed over
    ("maintenance/*", _pre_commit("[7, -b, 8, --pattern, 'maintenance/.*']"),
     "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    # `maintenance/\w+` matches `maintenance/*` only once its `*` is filled in
    ("maintenance/*", _pre_commit("[-p, 'maintenance/\\w+']"), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    # a repeat with no repeat inside, or of an alternation whose branches start apart, does not backtrack exponentially
    ("release/12", _pre_commit("[-p, 'release/[0-9]+']"), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    ("maintenance/abcd", _pre_commit("[-p, 'maintenance/(ab|cd)+']"), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    # each pass of the repeat ends at a `.`, which the digits do not take: one way to match, though `[0-9]+` is in a repeat
    ("release/1.2.3", _pre_commit("[-p, 'release/([0-9]+\\.)+[0-9]+']"), "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    ("release/1.x", _pre_commit("\n        -   --branch\n        -   release/1.x"),
     "branch of no-commit-to-branch (.pre-commit-config.yaml:19)"),
    ("release/*", _PUSH, "branch filter of on.push (.github/workflows/ci.yml:4)"),
    # `.x` is an extension the tree uses, so `release/1.x` reads as a file, but a name equal to it still counts
    ("release/1.x", {**_pre_commit("[--branch, release/1.x]"), "src/gen.x": ""},
     "branch of no-commit-to-branch (.pre-commit-config.yaml:17)"),
    # and so does a filter entry that excludes it, without its `!`
    ("release/1.x", {".github/workflows/ci.yml": "on: {push: {branches: ['**', '!release/1.x']}}\n", "src/gen.x": ""},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
    ("dependabot/*", {".github/workflows/pr.yaml": "on:\n  pull_request:\n    branches-ignore:\n      - 'dependabot/**'\n"},
     "branch filter of on.pull_request (.github/workflows/pr.yaml:4)"),
    # a branch a `!` entry excludes is still a branch: the entry names it, not `**`, which names no path
    ("release/x", {".github/workflows/ci.yml": "on: {push: {branches: ['**', '!release/**']}}\n"},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
    ("release/*", {".github/workflows/pr.yml": "on:\n  pull_request_target:\n    branches: ['release/**']\n"},
     "branch filter of on.pull_request_target (.github/workflows/pr.yml:3)"),
    ("release/*", {".github/workflows/after.yml": "on: {workflow_run: {workflows: [ci], branches: ['release/**']}}\n"},
     "branch filter of on.workflow_run (.github/workflows/after.yml:1)"),
    ("release/*", {".github/workflows/queue.yml": "on: {merge_group: {branches: ['release/**']}}\n"},
     "branch filter of on.merge_group (.github/workflows/queue.yml:1)"),
    ("release/v*", {".github/workflows/ci.yml": '"on": {push: {branches: ["release/v*"]}}\n'},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
    # GitHub's `[...]`, `+` and `?`: one character of a set, one or more and zero or one of the one before
    ("release/v1", {".github/workflows/ci.yml": "on: {push: {branches: ['release/v[12]']}}\n"},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
    ("release/12.x", {".github/workflows/ci.yml": "on: {push: {branches: ['release/[0-9]+.x']}}\n"},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
    ("release/1.x", {".github/workflows/ci.yml": "on: {push: {branches: ['release/v?1.x']}}\n"},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
    # re.compile raises OverflowError and RecursionError, not re.error, for these two: the filter still counts
    ("maintenance/*", {**_pre_commit("[-p, 'maintenance/a{999999999999}', -p, 'maintenance/" + "(" * 3000 + ")" * 3000
                                     + "']"), ".github/workflows/ci.yml": "on: {push: {branches: ['maintenance/**']}}\n"},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
    # 3000 `?` fold into one, so the filter compiles (nested, they were past what re.compile parses)
    ("release/a", {".github/workflows/ci.yml": "on: {push: {branches: ['release/a" + "?" * 3000 + "']}}\n"},
     "branch filter of on.push (.github/workflows/ci.yml:1)"),
])
def test_a_branch_name_or_pattern_the_repository_configures_is_ok(tmp_path, claim, files, why):
    """https://github.com/intel/dokimi/issues/410: `maintenance/*` names the branches a hook protects, not a path."""
    assert _path_verdict(tmp_path, claim, files) == ("ok", why)


_NO_GLOB = "glob {} matches nothing in the tree; a build may create it"


@pytest.mark.parametrize("claim, files, verdict", [
    ("feature/*", {**_pre_commit(_DPNP), **_PUSH}, ("unresolved", _NO_GLOB.format("feature/*"))),
    # a last segment with an extension some tracked file has is a file: a pattern does not name it
    ("release/CHANGELOG.md", _PUSH, ("unresolved", "tried release/CHANGELOG.md")),
    ("maintenance/*.yaml", _pre_commit(_DPNP), ("unresolved", _NO_GLOB.format("maintenance/*.yaml"))),
    ("release/1.x", {**_pre_commit("[--pattern, 'release/.*']"), "src/gen.x": ""}, ("unresolved", "tried release/1.x")),
    # a root `maintenance/` makes it a path: one stale glob still fails
    ("maintenance/*.zzz", {**_pre_commit(_DPNP), "maintenance/notes.md": ""},
     ("fail", "maintenance/ exists but nothing in it matches *.zzz")),
    # and keeps one the path rules leave `unresolved` a path too
    ("tools/old/x", {**_pre_commit("[-p, 'tools/.*']"), "tools/keep/a": ""}, ("unresolved", "tried tools/old/x")),
    ("maintenance/*", _pre_commit(_DPNP, hook="forbid-new-submodules"), ("unresolved", _NO_GLOB.format("maintenance/*"))),
    ("maintenance/*", _pre_commit("--pattern maintenance/.*"), ("unresolved", _NO_GLOB.format("maintenance/*"))),
    # `--patterns` is no prefix of `--pattern`, and `-x` takes no value of the hook's
    ("maintenance/*", _pre_commit("[--patterns, maintenance/.*, -xmaintenance/.*]"), ("unresolved", _NO_GLOB.format("maintenance/*"))),
    ("maintenance/*", _pre_commit("[--pattern, 'maintenance/(.*']"), ("unresolved", _NO_GLOB.format("maintenance/*"))),
    # a pattern that backtracks exponentially is refused, even where it matches: `re` would stall on the long claim
    ("maintenance/aab", _pre_commit("[--pattern, 'maintenance/(a+)+b']"), ("unresolved", "tried maintenance/aab")),
    ("maintenance/" + "a" * 24 + "c", _pre_commit("[--pattern, 'maintenance/(a+)+b']"),
     ("unresolved", "tried maintenance/" + "a" * 24 + "c")),
    ("maintenance/aa", _pre_commit("[--pattern, 'maintenance/(a*)*']"), ("unresolved", "tried maintenance/aa")),
    ("maintenance/aaa", _pre_commit("[--pattern, 'maintenance/(a|aa)+']"), ("unresolved", "tried maintenance/aaa")),
    ("maintenance/aab", _pre_commit("[--pattern, 'maintenance/(a?a?)+b']"), ("unresolved", "tried maintenance/aab")),
    # `İ` and `i` are one character to a case-insensitive `re`, so both alternatives can take an `i`
    ("maintenance/iib", _pre_commit("[--pattern, 'maintenance/(?i:(i|İi)+)b']"), ("unresolved", "tried maintenance/iib")),
    ("maintenance/*", {".pre-commit-config.yaml": "repos: [{hooks: [{id: no-commit-to-branch, args: [-p, 'maintenance/.*']\n"},
     ("unresolved", _NO_GLOB.format("maintenance/*"))),
    ("release/*", {".github/workflows/ci.yml": "env: {D: 2026-02-30}\non: {push: {branches: ['release/**']}}\n"},
     ("unresolved", _NO_GLOB.format("release/*"))),
    # a control character YAML refuses before parsing, in either file
    ("maintenance/*", {".pre-commit-config.yaml": _pre_commit(_DPNP)[".pre-commit-config.yaml"] + "# \x01\n"},
     ("unresolved", _NO_GLOB.format("maintenance/*"))),
    ("release/*", {".github/workflows/ci.yml": "on: {push: {branches: ['release/**']}}\n# \x01\n"},
     ("unresolved", _NO_GLOB.format("release/*"))),
    ("release/1.x", {".github/workflows/ci.yml": "on: push\njobs: {x: {steps: [{run: git push origin release/1.x}]}}\n"},
     ("unresolved", "tried release/1.x")),
    ("src/gone.py", {".github/workflows/ci.yml": "on: {push: {branches: ['**']}}\n"}, ("unresolved", "tried src/gone.py")),
    ("release/1.x/notes", {".github/workflows/ci.yml": "on: {push: {branches: ['release/*']}}\n"},  # `*` stops at `/`
     ("unresolved", "tried release/1.x/notes")),
    # `\*` is a literal star; a backwards range makes `[9-0]` literal text too
    ("release/*", {".github/workflows/ci.yml": "on: {push: {branches: ['release/\\*']}}\n"},
     ("unresolved", _NO_GLOB.format("release/*"))),
    ("release/v1", {".github/workflows/ci.yml": "on: {push: {branches: ['release/v[9-0]']}}\n"},
     ("unresolved", "tried release/v1")),
])
def test_a_path_like_claim_no_branch_source_names_keeps_its_path_verdict(tmp_path, claim, files, verdict):
    """No match, a file extension the tree uses, a root directory, another hook's id, a string `args`, a bad regex, malformed YAML, a `run:` script
    a filter whose pattern does not start with the claim's first directory, a `*` across `/`, an escaped `*` and a
    backwards range: today's verdict."""
    assert _path_verdict(tmp_path, claim, files) == verdict


@pytest.mark.parametrize("guide, claim, held, verdict", [
    ("sub/AGENTS.md", "release/gone", "sub/release/a", ("fail", "sub/release/ exists but sub/release/gone does not")),
    ("sub/AGENTS.md", "release/v*", "sub/release/a", ("fail", "sub/release/ exists but nothing in it matches v*")),
    ("AGENTS.md", "release/notes", "pkg/release/notes", ("ok", "branch filter of on.push (.github/workflows/ci.yml:4)")),
])
def test_a_branch_filter_names_only_a_path_that_would_be_unresolved(tmp_path, guide, claim, held, verdict):
    """A `fail` found the path's directory at a base: `release/**` does not wave it through. An `ok_suffix`, the path below
    another directory (`pkg/release/notes`), is read as the branch the filter names first (#2087)."""
    assert _path_verdict(tmp_path, claim, {held: "", **_PUSH}, guide) == verdict


@pytest.mark.parametrize("target, verdict", [
    ("src/pkg", ("unresolved", "tried tools/old/x")),
    ("src/pkg/keep", ("ok", "branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)")),
])
def test_a_root_link_to_a_directory_keeps_a_path_below_it_a_path(tmp_path, target, verdict):
    """A link `tools` to a directory is the root directory `tools/` a checkout makes; a link to a file is no directory."""
    (tmp_path / "b").mkdir()
    (tmp_path / "b/tools").symlink_to(target)
    assert _path_verdict(tmp_path, "tools/old/x", {**_pre_commit("[-p, 'tools/.*']"), "src/pkg/keep": ""}) == verdict


def test_a_branch_source_the_scan_does_not_read_is_named_in_the_reason(tmp_path):
    """A binary `.pre-commit-config.yaml` and a workflow over the read limit could hold `maintenance/*`: the reason says so."""
    big = "on: {push: {branches: ['maintenance/**']}}\n" + "#" * READ_MANY_LIMIT + "\n"
    files = {".pre-commit-config.yaml": _pre_commit(_DPNP)[".pre-commit-config.yaml"] + "\0", ".github/workflows/ci.yml": big}
    assert _path_verdict(tmp_path, "maintenance/*", files) == (
        "unresolved", _NO_GLOB.format("maintenance/*") + f"; .github/workflows/ci.yml was not read ({len(big)} bytes, "
        "over the 2 MB read limit); .pre-commit-config.yaml was not read (binary (a NUL byte))")


def test_a_hook_pattern_that_does_not_backtrack_gives_a_source_to_match():
    """https://github.com/intel/dokimi/issues/420: the refused shapes are the `unresolved` cases of the path table above."""
    kept = branches._hook_source("--pattern", "maintenance/(a+)b", 17)
    assert kept is not None and kept.names("maintenance/aab", ["maintenance/aab"])


@pytest.mark.parametrize("pattern, refused", [
    ("maintenance/(a+)+b", True), ("(a*)*", True), ("(a|aa)+", True), ("(?:a{2,})+", True), ("(a+?)*", True),
    ("(ab|a)+", True), ("(\\w|ab)+", True), ("((?=a+)b)+", True), ("(?i)(A|ab)+", True), ("(x)?(?(1)a)+", True),
    ("(a{1,5})+", True), ("(a+){1,100}", True), ("(a|aa){2,30}", True),
    ("maintenance/.*", False), ("release/[0-9]+", False), ("maintenance/(ab|cd)+", False), ("(a|b)+", False),
    ("^(?!main$).*", False), ("release/(v|rc)[0-9]+", False), ("(a+)b(c+)", False), ("(a{2})+", False), ("(ab?)+", False),
    # an item of the repeat that can be skipped or repeated, and be followed by what it takes
    ("maintenance/(a?a?)+b", True), ("(a?a)+", True), ("(a+b?)+", True), ("([a-z]+/?)+", True), ("((ab)?a)+", True),
    # a skippable item counts in what follows, the outer pass follows a nested repeat, a branch can start with `?`
    ("maintenance/(?:a+a?b)+c", True), ("maintenance/(?:(?:ab?)+b)+c", True), ("maintenance/(?:a?b|b)+c", True),
    # the second `a?` is past the span the check reads after the first one, in a group of its own
    ("(?:(a?" + "".join(chr(0x4E00 + k) + "?" for k in range(70)) + "a?b)c)+", True),
    # `İ` is `i` to a case-insensitive `re`; so are the Kelvin sign and `k`
    ("maintenance/(?i:(i|\u0130i)+)b", True), ("maintenance/(?i:\u0130|ii)+b", True),
    ("maintenance/(?i:([i\u212a]|[\u0130J]i)+)b", True), ("(?i:[\u0130x]a|[i-j]b)+", True),
    # each pass ends at a character the item does not take
    ("release/([0-9]+\\.)+[0-9]+", False), ("(\\.[0-9]+)+", False), ("(a(bc)?)+", False), ("(v?[0-9]+\\.)+", False),
    ("(a+b)+", False), ("(ab*)+", False),
])
def test_a_nested_repeat_or_overlapping_alternation_in_a_repeat_is_refused(pattern, refused):
    """A repeat that can run more than once around one whose count varies, or around branches that can start alike
    or be empty, at any depth, lazy or not."""
    assert branches._backtracks(pattern) is refused


@pytest.mark.parametrize("unit", ["ab?", "(a)b?", "(?:ab?)"])
def test_the_refusal_check_copies_a_number_of_parse_tokens_linear_in_the_pattern(monkeypatch, unit):
    """A long accepted pattern is read once per item, not once per item over the rest of the pattern."""
    sre = branches._SRE
    original = sre.SubPattern.__getitem__
    copied = []

    def counting(self, index):
        out = original(self, index)
        if isinstance(index, slice):
            copied[-1] += len(out)
        return out

    monkeypatch.setattr(sre.SubPattern, "__getitem__", counting)
    totals = []
    for n in (200, 400):
        copied.append(0)
        assert branches._backtracks("maintenance/(?:" + unit * n + ")+c") is False
        totals.append(copied[-1])
    assert totals[1] <= 2.5 * totals[0]


def test_a_long_run_of_items_that_can_be_skipped_in_a_repeat_is_refused_after_a_bounded_read(monkeypatch):
    """Each skippable item does not read all the others up to the next one that cannot be skipped."""
    original, calls = branches._first, [0]

    def counting(sub):
        calls[0] += 1
        return original(sub)

    monkeypatch.setattr(branches, "_first", counting)
    totals = []
    for n in (300, 600):
        calls[0] = 0
        assert branches._backtracks("maintenance/(?:" + "".join(chr(0x4E00 + k) + "?" for k in range(n)) + "a)+")
        totals.append(calls[0])
    assert totals[1] <= 2.5 * totals[0]


def test_reading_a_hook_pattern_warns_once_as_compiling_it_does():
    """The parse for the refusal does not repeat the FutureWarning of `re.compile` (a nested set)."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert branches._hook_source("--pattern", "maintenance/[[x]]+", 17) is not None
    assert len([w for w in caught if issubclass(w.category, FutureWarning)]) == 1


def test_a_backslash_in_a_branch_filter_escapes_the_next_character():
    """`release/c\\+\\+` is GitHub's filter for the branch `release/c++`, not `+` repeating a `\\`."""
    rx = branches._filter_regex(r"release/c\+\+")
    assert rx.match("release/c++") and not rx.match("release/c") and not rx.match("release/c\\\\")


@pytest.mark.parametrize("pattern, regex", [
    ("release/a++++++b", r"release/a+b\Z"),
    ("release/a??b", r"release/a?b\Z"),
    ("release/a?+b", r"release/a*b\Z"),
    ("release/a+?b", r"release/a*b\Z"),
    ("release/*+b", r"release/[^/]*b\Z"),
    ("release/**?", r"release/.*\Z"),
])
def test_stacked_quantifiers_of_a_branch_filter_fold_into_one(pattern, regex):
    """Nested, `release/a++++++b` backtracks exponentially on `release/aaaaaaaaaaac`; folded, it matches the same branches."""
    assert branches._filter_regex(pattern).pattern == regex


def test_a_branch_filter_with_many_stars_matches_in_linear_time():
    """With `re`, `[^/]*a` per star backtracks polynomially: about 4 s here for 80 `a` and a `c`."""
    glob = branches._filter_regex("release/*a*a*a*a*a*a*b")
    ratio, matched = growth(lambda k: partial(glob.match, "release/" + "a" * k + "c"), 5)
    assert ratio < GROWTH_LIMIT
    assert not matched
    assert glob.match("release/" + "a" * 80 + "b")


@pytest.mark.parametrize("pattern", ["release/*", "release/**", "release/v?1.x", "release/[0-9]+.x", "release/a?+b",
                                     "release/v[9-0]+", r"release/c\+\+", "!release/*-rc?", "release/a?b?*x"])
@pytest.mark.parametrize("text", ["release/1.x", "release/v1.x", "release/12.x", "release/.x", "release/b", "release/aab",
                                  "release/v[9-0]]]", "release/c++", "release/x/y", "release/2-rc", "release/2-r", "release/",
                                  "hotfix/1.x"])
def test_a_branch_filter_matches_what_its_regex_matches(pattern, text):
    """Walked atom by atom, a filter names the same branches as the regex it reads as."""
    glob = branches._filter_regex(pattern)
    assert glob.match(text) == bool(re.fullmatch(glob.pattern, text))


class _Counted(list):
    """The atoms of a filter, counting each one read."""

    reads = 0

    def __getitem__(self, i):
        self.reads += 1
        return super().__getitem__(i)

    def __iter__(self):
        for x in super().__iter__():
            self.reads += 1
            yield x


class _CountedText(str):
    """A claim, counting each character read."""

    reads = 0

    def __iter__(self):
        for ch in super().__iter__():
            self.reads += 1
            yield ch


_LONG_FILTER = "release/" + "a" * 2000 + "c"


@pytest.mark.parametrize("text, chars", [("release/" + "a" * 2000 + "b", 2009), ("release/x" + "a" * 2000, 9),
                                         ("hotfix/" + "a" * 2000, 1)])
def test_a_long_branch_filter_reads_each_atom_a_few_times_per_character(text, chars):
    """Per character, the walk reads only the atoms the claim can be at, and stops at the character that leaves the filter:
    not every atom of the filter for every character of the claim (4 million reads for the first claim)."""
    glob = branches._filter_regex(_LONG_FILTER)
    glob._atoms = atoms = _Counted(glob._atoms)
    claim = _CountedText(text)
    assert not glob.match(claim)
    assert claim.reads == chars
    assert atoms.reads <= 3 * chars + 1


def test_read_many_fetches_missing_blobs_of_a_partial_clone(toy, tmp_path):
    root, sha = toy
    subprocess.run(["git", "-C", str(root), "config", "uploadpack.allowFilter", "true"], check=True)
    clone = tmp_path / "partial.git"
    subprocess.run(["git", "clone", "-q", "--bare", "--filter=blob:none", f"file://{root}", str(clone)],
                   check=True, capture_output=True)
    packs = lambda: len(list((clone / "objects" / "pack").glob("*.pack")))  # noqa: E731
    before = packs()
    tree = GitTree(clone, sha)
    texts = tree.read_many(["src/a.h", "AGENTS.md", "absent.txt"])
    assert texts == {"src/a.h": FILES["src/a.h"], "AGENTS.md": AGENTS}
    assert packs() == before + 1  # one fetch for both blobs, not one per blob or per tree entry
    tree.read_many(["src/a.h"])
    assert packs() == before + 1  # nothing left to fetch


def test_read_many_returns_every_path_of_a_shared_blob(tmp_path):
    root = tmp_path / "dup"
    root.mkdir()
    for name, text in {"a.md": "same\n", "b.md": "same\n", "e1.py": "", "e2.py": ""}.items():
        (root / name).write_text(text)
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--no-gpg-sign", "-m", "x"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
                         capture_output=True, text=True).stdout.strip()
    texts = GitTree(root / ".git", sha).read_many(["a.md", "b.md", "e1.py", "e2.py"])
    assert texts == {"a.md": "same\n", "b.md": "same\n", "e1.py": "", "e2.py": ""}


def test_git_text_reads_stay_strict_for_a_blob_that_is_not_utf8(tmp_path):
    root = tmp_path / "bad"
    root.mkdir()
    (root / "AGENTS.md").write_bytes(b"guide caf\xe9\nline\n")
    git = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True,  # noqa: E731
                                    text=True).stdout.strip()
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "bad")
    with pytest.raises(UnicodeDecodeError):
        GitTree(root / ".git", git("rev-parse", "HEAD")).read_text("AGENTS.md")


def test_a_git_timeout_raises_even_unchecked(monkeypatch, tmp_path):
    """``check=False`` reads a failed git as its output (ls-files, the promisor config); a
    hung git produced none, and read as "no files" or "not a partial clone" it would pass."""
    from dokimi import process
    from dokimi.repos import source

    monkeypatch.setattr(process, "git", lambda *a, **k: process.reply(timed_out=True))
    with pytest.raises(source.SourceError, match="timed out"):
        source._git(tmp_path, "ls-files", "-z", check=False)


@pytest.mark.parametrize(("path", "status"), [
    ("config/gone.yaml", "fail"), ("dokimi/sub/gone.yaml", "fail"),
    ("other-repo/.github/workflows/ci.yml", "unresolved"), ("path/to/config.yaml", "unresolved"),
    ("settings.yaml", "unresolved"),
])
def test_a_missing_config_path_fails_only_where_this_tree_could_hold_it(tmp_path, path, status):
    """A deeper path under an absent top directory names a sibling repository's file or a placeholder."""
    from tests.test_repo_l0_cases import _scan, _verdicts

    got = _verdicts(_scan(tmp_path, f"Edit `{path}`.\n", {"dokimi/x.yaml": ""}))
    assert got[("path", path)] == status, got
