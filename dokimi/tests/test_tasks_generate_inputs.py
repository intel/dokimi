# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval tasks generate --from replay|prs|history` exits 2 on an input it cannot use (#2191).

``docs/quickstart.md`` ("Exit codes"): a missing, unreadable or malformed input file is 2. The inputs are the prompt
file, the manifest (from the tree or ``--manifest-file``) and a local source directory. A git failure stays 1.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from dokimi import cli
from dokimi.commands.tasks_inputs import read_prompt_file
from dokimi.repos import SourceError
from tests.cli_refusal import refusal

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

_MODES = pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs mode bits that refuse a read")
KINDS = ["replay", "prs", "history"]
MANIFEST = '{"schema":"repo_manifest.v1","id":"x","guidance":{"instructions":"all"}}'


def _commit(repo):
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                  "commit", "-q", "--allow-empty", "-m", "i"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _make(path, shape):
    """Put the bad file ``shape`` names at ``path`` (nothing for ``missing``)."""
    if shape == "directory":
        path.mkdir()
        (path / "x").write_text("x", encoding="utf-8")
    elif shape == "unreadable":
        path.write_text(MANIFEST, encoding="utf-8")
        path.chmod(0)
    elif shape == "dangling-link":
        try:
            path.symlink_to("nothing-here")  # relative: an absolute target would leave a pinned tree
        except OSError:
            pytest.skip("this file system cannot hold a symlink")
    elif shape != "missing":
        path.write_bytes({"empty": b"", "blank": b" \n\n", "not-utf8": b"\xff\xfe\x00{", "cut-off": b'{"a": [1, 2',
                          "list": b"[]", "string": b'"text"'}[shape])


def _run(monkeypatch, capsys, tmp_path, kind, source, *extra):
    prs = tmp_path / "prs.json"
    prs.write_text('[{"number": 7, "reviewThreads": [], "mergeCommit": null}]', encoding="utf-8")
    flags = {"replay": ["--threads", str(prs)], "prs": ["--prs", str(prs)], "history": []}[kind]
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "tasks", "generate", source, "--from", kind, *flags,
                                     "--out-dir", str(tmp_path / "out"), *extra])
    with refusal() as outcome:
        cli.main()
    assert not (tmp_path / "out").exists()
    return outcome.code, capsys.readouterr().err


def _repo(tmp_path, kind):
    """A repository and the source string for ``kind``: history needs it pinned."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.yaml").write_text(MANIFEST, encoding="utf-8")
    _commit(repo)
    return repo, f"{repo}@HEAD" if kind == "history" else str(repo)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("shape", "message"), [
    ("missing", "Error: cannot read the prompt file {path}: "),
    ("directory", "Error: cannot read the prompt file {path}: "),
    pytest.param("unreadable", "Error: cannot read the prompt file {path}: ", marks=_MODES),
    ("dangling-link", "Error: cannot read the prompt file {path}: "),
    ("empty", "Error: the prompt file {path} is empty"),
    ("blank", "Error: the prompt file {path} is empty"),
    ("not-utf8", "Error: the prompt file {path} is not UTF-8 text: "),
])
def test_a_prompt_file_that_cannot_be_used_exits_2(kind, shape, message, tmp_path, monkeypatch, capsys):
    _, source = _repo(tmp_path, kind)
    path = tmp_path / "prompt.md"
    _make(path, shape)
    code, err = _run(monkeypatch, capsys, tmp_path, kind, source, "--manifest", "m.yaml", "--prompt-file", str(path))
    assert code == 2
    assert err.startswith(message.format(path=path))


@pytest.mark.skipif(not os.path.exists("/dev/null"), reason="needs /dev/null")
def test_a_prompt_file_that_is_a_device_is_refused_before_it_is_read(tmp_path, monkeypatch, capsys):
    _, source = _repo(tmp_path, "replay")
    code, err = _run(monkeypatch, capsys, tmp_path, "replay", source, "--prompt-file", "/dev/null")
    assert code == 2
    assert err.strip() == "Error: --prompt-file /dev/null: not a file"


@pytest.mark.skipif(not os.path.exists("/dev/fd"), reason="needs /dev/fd")
def test_a_prompt_file_that_is_a_pipe_is_read():
    read, write = os.pipe()
    try:
        os.write(write, b"Do it.\n")
        os.close(write)
        assert read_prompt_file(f"/dev/fd/{read}", "default") == "Do it."
    finally:
        os.close(read)


BAD_MANIFESTS = ["missing", "directory", "dangling-link", "empty", "not-utf8", "cut-off", "list", "string"]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("shape", BAD_MANIFESTS)
def test_a_manifest_in_the_tree_that_cannot_be_used_exits_2(kind, shape, tmp_path, monkeypatch, capsys):
    repo, source = _repo(tmp_path, kind)
    _make(repo / "bad.yaml", shape)
    _commit(repo)
    code, err = _run(monkeypatch, capsys, tmp_path, kind, source, "--manifest", "bad.yaml")
    assert code == 2
    assert err.splitlines()[0] == "Error: bad.yaml: invalid repo_manifest.v1:"


@_MODES
@pytest.mark.parametrize("kind", ["replay", "prs"])
def test_an_unreadable_manifest_in_a_working_tree_exits_2(kind, tmp_path, monkeypatch, capsys):
    repo, source = _repo(tmp_path, kind)
    _make(repo / "bad.yaml", "unreadable")
    code, err = _run(monkeypatch, capsys, tmp_path, kind, source, "--manifest", "bad.yaml")
    assert code == 2
    assert err.splitlines()[0] == "Error: bad.yaml: invalid repo_manifest.v1:"


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("shape", [*BAD_MANIFESTS, pytest.param("unreadable", marks=_MODES)])
def test_a_manifest_file_that_cannot_be_used_exits_2(kind, shape, tmp_path, monkeypatch, capsys):
    _, source = _repo(tmp_path, kind)
    path = tmp_path / "bad.yaml"
    _make(path, shape)
    code, err = _run(monkeypatch, capsys, tmp_path, kind, source, "--manifest-file", str(path))
    assert code == 2
    first = err.splitlines()[0]  # a schema error names the tree path of the manifest, not the file
    assert first.startswith("Error: ") and first.endswith(": invalid repo_manifest.v1:")


@_MODES
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("mode", [0, 0o444])
@pytest.mark.parametrize("pinned", [False, True])
def test_a_source_directory_that_cannot_be_searched_exits_2_before_the_input_files(kind, mode, pinned, tmp_path,
                                                                                   monkeypatch, capsys):
    if kind == "history" and not pinned:
        pytest.skip("history needs a pinned source")
    repo, _ = _repo(tmp_path, kind)
    source = f"{repo}@HEAD" if pinned else str(repo)
    repo.chmod(mode)
    try:
        code, err = _run(monkeypatch, capsys, tmp_path, kind, source, "--prompt-file", str(tmp_path / "missing.md"))
    finally:
        repo.chmod(0o755)
    assert code == 2
    assert err.strip() == f"Error: {str(repo)!r} is a directory that cannot be searched (no execute permission)"


@_MODES
@pytest.mark.parametrize("kind", KINDS)
def test_a_source_under_a_directory_that_cannot_be_traversed_exits_2(kind, tmp_path, monkeypatch, capsys):
    """Python 3.14 answers "not a directory" here; before it, the stat raises."""
    top = tmp_path / "top"
    (top / "repo").mkdir(parents=True)
    _commit(top / "repo")
    top.chmod(0)
    try:
        code, err = _run(monkeypatch, capsys, tmp_path, kind, f"{top / 'repo'}@HEAD")
    finally:
        top.chmod(0o755)
    assert code == 2
    assert err.startswith("Error: ") and str(top / "repo") in err


@pytest.mark.parametrize("kind", KINDS)
def test_a_git_failure_while_the_manifest_is_read_stays_exit_1(kind, tmp_path, monkeypatch, capsys):
    def failed(tree, path):
        raise SourceError("git show failed: unreachable")

    _, source = _repo(tmp_path, kind)
    monkeypatch.setattr("dokimi.repos.load_manifest", failed)
    code, err = _run(monkeypatch, capsys, tmp_path, kind, source)
    assert code == 1
    assert err.strip() == "✗ git show failed: unreachable"
