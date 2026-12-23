# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1084: a committed link gets one verdict from a directory and from ``<dir>@HEAD``.

``GitTree`` refuses a link whose ``..`` goes above the root; ``WorkTree`` did so only when the resolved path
left the directory, so a link that came back in by the directory's own name
was read from the directory and refused from the revision.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.repos import links, source
from dokimi.repos.source import GitTree, SourceArgumentError, SourceError, WorkTree
from tests.cli_inprocess import run_main


def _repo(tmp_path: Path, links: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    (root / "real.yaml").write_text("version: 1\n", encoding="utf-8")
    (root / "sub" / "f.txt").write_text("f\n", encoding="utf-8")
    for name, text in links.items():
        try:
            os.symlink(text.replace("<root>", str(root)), root / name)
        except OSError:
            pytest.skip("this file system cannot hold a symlink")
    git = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True, text=True).stdout.strip()  # noqa: E731
    git("init", "-q")
    git("config", "user.email", "a@b.c")
    git("config", "user.name", "a")
    git("add", "-A")
    git("commit", "-qm", "c")
    return root


def _trees(root: Path):
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
    return [WorkTree(root), GitTree(root / ".git", sha)]


@pytest.mark.parametrize("text", ["../repo/real.yaml", "<out>/x", "../../x/../repo/real.yaml"])
def test_a_link_that_leaves_and_returns_escapes_in_both_trees(tmp_path, text):
    (tmp_path / "x").write_text("x\n", encoding="utf-8")
    text = text.replace("<out>", str(tmp_path))
    absolute = os.path.isabs(text)
    root = _repo(tmp_path, {"link.yaml": text} if absolute else {})
    if not absolute:
        (root / "sub" / "rt.yaml").symlink_to("../" + text)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-qm", "d"], cwd=root, check=True, capture_output=True)
    path = "link.yaml" if absolute else "sub/rt.yaml"
    # GitTree reads a committed link text as POSIX, so ``C:\...`` there is not absolute
    for tree in _trees(root) if text.startswith("/") or not absolute else [WorkTree(root)]:
        with pytest.raises(SourceArgumentError, match="path escapes the repository"):
            tree.resolve(path)


def test_an_absolute_link_into_the_directory_is_followed_by_the_directory(tmp_path):
    root = _repo(tmp_path, {"abs.yaml": "<root>/real.yaml"})
    assert WorkTree(root).resolve("abs.yaml") == "real.yaml"


def test_a_link_that_stays_inside_resolves_alike_in_both_trees(tmp_path):
    root = _repo(tmp_path, {"in.yaml": "real.yaml", "sub/up.yaml": "../real.yaml", "dirlink": "sub"})
    for tree in _trees(root):
        assert tree.resolve("in.yaml") == "real.yaml"
        assert tree.resolve("sub/up.yaml") == "real.yaml"
        assert tree.resolve("dirlink/f.txt") == "sub/f.txt"
        assert tree.resolve("dirlink/../real.yaml") == "real.yaml"


def test_a_dotdot_above_the_root_escapes_in_both_trees(tmp_path):
    root = _repo(tmp_path, {})
    for tree in _trees(root):
        with pytest.raises(SourceArgumentError, match="path escapes the repository"):
            tree.resolve("../repo/real.yaml")


def test_a_link_loop_is_refused_in_both_trees(tmp_path):
    """#1084: a link loop gets the same refusal from a directory and from a revision."""
    root = _repo(tmp_path, {"a": "b", "b": "a"})
    for tree in _trees(root):
        with pytest.raises(SourceArgumentError, match="too many levels|links to nothing"):
            tree.resolve("a")


def test_an_absolute_path_inside_the_directory_is_still_read(tmp_path):
    root = _repo(tmp_path, {})
    assert WorkTree(root).read_text(str(root / "real.yaml")) == "version: 1\n"


def test_an_absolute_path_to_a_link_that_leaves_and_returns_escapes(tmp_path):
    """#1084: an absolute input path is walked by its links too, not only checked where it lands."""
    root = _repo(tmp_path, {"link.yaml": "../repo/real.yaml"})
    with pytest.raises(SourceArgumentError, match="path escapes the repository"):
        WorkTree(root).read_text(str(root / "link.yaml"))


def test_a_chain_of_more_than_forty_links_still_refuses_a_link_that_leaves_and_returns(tmp_path):
    """#1084: a chain past the 40-link limit is refused, not resolved by where it lands."""
    links = {f"a{i}": f"a{i + 1}" for i in range(1, 41)} | {"a41": "../repo/real.yaml"}
    root = _repo(tmp_path, links)
    with pytest.raises(SourceArgumentError, match="path escapes the repository|too many levels"):
        WorkTree(root).read_text("a1")


def test_an_absolute_link_to_a_link_that_leaves_and_returns_escapes(tmp_path):
    """#1084: an absolute link does not hide a leave-and-return link farther along the chain."""
    root = _repo(tmp_path, {"inner.yaml": "../repo/real.yaml", "outer.yaml": "<root>/inner.yaml"})
    with pytest.raises(SourceArgumentError, match="path escapes the repository"):
        WorkTree(root).resolve("outer.yaml")


def test_an_absolute_path_through_a_link_goes_up_from_the_links_target(tmp_path):
    """#1084: ``link/..`` in an absolute path or link text ascends from the target of ``link``, as in a checkout."""
    root = _repo(tmp_path, {"link": "sub/deep", "outer.txt": "<root>/link/../f.txt"})
    (root / "sub" / "deep").mkdir()
    (root / "f.txt").write_text("root", encoding="utf-8")
    (root / "sub" / "f.txt").write_text("sub", encoding="utf-8")
    assert WorkTree(root).read_text(str(root / "link" / ".." / "f.txt")) == "sub"
    # Windows stores an absolute link text with its ``..`` already collapsed: the OS reads ``root/f.txt`` too
    assert WorkTree(root).read_text("outer.txt") == ("root" if os.name == "nt" else "sub")


@pytest.mark.skipif(os.sep == "\\", reason="a backslash separates components on Windows")
def test_a_backslash_in_a_link_text_is_a_filename_character(tmp_path):
    """#1084: on POSIX a backslash in a link's text is part of a name, so the link reads the file named so."""
    root = _repo(tmp_path, {"link": "a\\b.txt"})
    (root / "a").mkdir()
    (root / "a" / "b.txt").write_text("nested", encoding="utf-8")
    (root / "a\\b.txt").write_text("literal", encoding="utf-8")
    assert WorkTree(root).read_text("link") == "literal"


def test_a_checkout_alias_does_not_hide_a_leave_and_return_link(tmp_path):
    """#1084: ``alias -> repo`` is resolved without consuming the link text after it."""
    root = _repo(tmp_path, {"inner.yaml": "../repo/real.yaml"})
    os.symlink(root, tmp_path / "alias")
    os.symlink(str(tmp_path / "alias" / "inner.yaml"), root / "outer.yaml")
    tree = WorkTree(root)
    for path in (str(tmp_path / "alias" / "inner.yaml"), "outer.yaml"):
        with pytest.raises(SourceArgumentError, match="path escapes the repository"):
            tree.resolve(path)
    assert tree.read_text(str(tmp_path / "alias" / "real.yaml")) == "version: 1\n"


def test_an_alias_to_a_link_inside_the_directory_does_not_hide_a_leave_and_return_link(tmp_path):
    """#1084: ``alias -> repo/esc`` is walked through ``esc``, not resolved past it."""
    root = _repo(tmp_path, {"esc": "../repo/sub"})
    os.symlink(root / "esc", tmp_path / "alias")
    os.symlink(str(tmp_path / "alias" / "f.txt"), root / "outer.yaml")
    tree = WorkTree(root)
    for path in (str(tmp_path / "alias" / "f.txt"), "outer.yaml", "esc/f.txt"):
        with pytest.raises(SourceArgumentError, match="path escapes the repository"):
            tree.resolve(path)


def test_a_junction_out_of_the_tree_escapes(tmp_path, monkeypatch):
    """A Windows junction is not a symlink: it is followed by its target, which must lie under the root."""
    root = _repo(tmp_path, {})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    (root / "external").mkdir()
    real_readlink, real_lstat = os.readlink, os.lstat
    junction = lambda p: SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0xA0000003)  # noqa: E731
    monkeypatch.setattr(os, "lstat", lambda p: junction(p) if Path(p).name == "external" else real_lstat(p))
    monkeypatch.setattr(os, "readlink", lambda p: str(outside) if Path(p).name == "external" else real_readlink(p))
    with pytest.raises(SourceArgumentError, match="path escapes the repository"):
        WorkTree(root).read_text("external/secret.txt")


@pytest.mark.skipif(os.name != "nt", reason="a drive or a leading separator in a relative path is Windows only")
def test_a_path_with_another_drive_or_a_leading_separator_does_not_leave_the_directory(tmp_path):
    """``Q:x`` reads drive Q's current directory and ``\\x`` the current drive's root, not the directory."""
    root = _repo(tmp_path, {})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    free = [d for d in "QRSTUVWXYZ" if not Path(f"{d}:\\").exists()]
    if not free or subprocess.run(["subst", f"{free[0]}:", str(outside)], capture_output=True).returncode:
        pytest.skip("no drive letter to subst")
    try:
        for path in (f"{free[0]}:secret.txt", f"sub/{free[0]}:secret.txt", str(outside / "secret.txt")[2:]):
            with pytest.raises(SourceArgumentError, match="path escapes the repository"):
                WorkTree(root).read_text(path)
    finally:
        subprocess.run(["subst", f"{free[0]}:", "/d"], capture_output=True)


@pytest.mark.skipif(os.name != "nt", reason="a junction is Windows only")
def test_a_real_junction_out_of_the_tree_escapes(tmp_path):
    """A junction made by Windows itself, with no API stood in: Python 3.11 has no ``Path.is_junction``."""
    import _winapi

    root = _repo(tmp_path, {})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(root / "external"))  # type: ignore[attr-defined]  # Windows only
    with pytest.raises(SourceArgumentError, match="path escapes the repository"):
        WorkTree(root).read_text("external/secret.txt")


def test_an_extended_unc_link_text_is_the_share(monkeypatch):
    """``\\\\?\\UNC\\server\\share\\x`` is the share ``\\\\server\\share\\x``; cut by four characters it is the relative ``UNC\\server``."""
    link = Path("link")  # made before ``os.name`` changes: Python 3.11 cannot build a WindowsPath on POSIX
    with monkeypatch.context() as m:
        m.setattr(os, "readlink", lambda p: "\\\\?\\UNC\\server\\share\\repo\\real.yaml")
        m.setattr(os, "name", "nt")
        text = links.link_text(link)
    assert text == "\\\\server\\share\\repo\\real.yaml"


def test_a_windows_extended_prefix_is_dropped_from_a_link_text(monkeypatch):
    link = Path("link")  # made before ``os.name`` changes: Python 3.11 cannot build a WindowsPath on POSIX
    with monkeypatch.context() as m:
        m.setattr(os, "readlink", lambda p: "\\\\?\\repo\\real.yaml")
        m.setattr(os, "name", "nt")
        assert links.link_text(link) == "repo\\real.yaml"


@pytest.mark.skipif(os.name == "nt", reason="on Windows the prefix is the long-path prefix and is dropped")
def test_a_posix_link_text_with_the_prefix_is_kept_as_written(monkeypatch):
    """On POSIX ``\\\\?\\x`` is a file name: the walk reads the link text as written, as the overlay now does."""
    monkeypatch.setattr(os, "readlink", lambda p: "\\\\?\\x")
    assert links.link_text(Path("link")) == "\\\\?\\x"


def test_an_alias_to_the_checkout_root_itself_resolves_to_dot(tmp_path, monkeypatch):
    """A link whose target is only an anchor (``\\\\server\\share\\`` as the checkout root) leaves nothing to walk: it is the root."""
    root = _repo(tmp_path, {})
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    start = links._start
    with monkeypatch.context() as m:
        m.setattr(links, "link_text", lambda p: "ROOT")
        m.setattr(links, "_start", lambda text, here: (root, []) if text == "ROOT" else start(text, here))
        assert links._inside(root, str(alias)) == "."
        assert links._inside(root, str(alias) + "/sub") == "./sub"


@pytest.mark.parametrize("path", ["missing/../sub/f.txt", "real.yaml/../sub/f.txt"])
def test_a_dotdot_after_a_missing_name_or_a_file_is_no_path_in_both_trees(tmp_path, path):
    """#1084: as in a checkout (ENOENT / ENOTDIR), ``..`` goes up only from a directory."""
    root = _repo(tmp_path, {})
    for tree in _trees(root):
        with pytest.raises(SourceError, match="no such path"):
            tree.resolve(path)
        assert not tree.is_file(path)


def test_the_link_walk_lives_apart_so_source_stays_under_the_line_cap():
    """The walk is in ``links``; ``source`` re-exports the errors, and its 800-line cap (scripts/check_growth.py) holds."""
    assert source.walk_links is links.walk_links
    assert source.SourceArgumentError.__module__ == "dokimi.repos.source_errors"
    assert len(Path(source.__file__).read_text(encoding="utf-8").splitlines()) <= 800


def _cli(*args: str) -> subprocess.CompletedProcess:
    """In this process: a fresh interpreter's start alone outlasted a 15 s bound on a busy runner. A read
    blocked on a FIFO is still bounded, by pytest-timeout's SIGALRM, which interrupts it."""
    return run_main(list(args), cwd=Path(__file__).resolve().parents[1])


def test_a_link_to_a_file_with_a_trailing_slash_names_no_file_in_both_trees(tmp_path):
    """#1272: ``nul.md -> real.yaml/`` is ENOTDIR in a checkout, so neither tree resolves it."""
    root = _repo(tmp_path, {"nul.md": "real.yaml/", "dirlink": "sub/"})
    for tree in _trees(root):
        with pytest.raises(SourceError):
            tree.resolve("nul.md")
        assert tree.resolve("dirlink", dirs=True) == "sub"  # a trailing slash on a directory is fine


def test_a_link_to_a_file_followed_by_slash_dot_names_no_file_in_both_trees(tmp_path):
    """#1272: ``nul.md -> real.yaml/.`` is ENOTDIR in a checkout too; ``dirlink -> sub/.`` still names the directory."""
    root = _repo(tmp_path, {"nul.md": "real.yaml/.", "dot.md": "./real.yaml/./.", "dirlink": "sub/."})
    for tree in _trees(root):
        for name in ("nul.md", "dot.md"):
            with pytest.raises(SourceError):
                tree.resolve(name)
        assert tree.resolve("dirlink", dirs=True) == "sub"


def test_a_link_chain_ending_in_a_slash_names_no_file(tmp_path):
    """#1272: the slash of the last link counts through a chain of links."""
    root = _repo(tmp_path, {"a": "b/", "b": "real.yaml"})
    for tree in _trees(root):
        with pytest.raises(SourceError):
            tree.resolve("a")


def test_link_text_that_is_not_utf8_is_refused_not_a_decode_error(tmp_path):
    """#1272: a committed link whose text is ``ff fe 78`` raises ``SourceArgumentError``, not ``UnicodeDecodeError``."""
    root = _repo(tmp_path, {})
    git = lambda *a, data=None: subprocess.run(["git", "-c", "user.name=n", "-c", "user.email=a@b", *a], cwd=root,  # noqa: E731
                                               input=data, check=True, capture_output=True).stdout.decode().strip()
    oid = git("hash-object", "-w", "--stdin", data=b"\xff\xfex")
    git("update-index", "--add", "--cacheinfo", f"120000,{oid},AGENTS.md")
    git("commit", "-qm", "link")
    tree = GitTree(root / ".git", git("rev-parse", "HEAD"))
    with pytest.raises(SourceArgumentError):
        tree.resolve("AGENTS.md")
    skipped: dict[str, str] = {}
    assert tree.read_many(["AGENTS.md"], skipped=skipped) == {}
    assert "AGENTS.md" in skipped


def test_scan_of_a_revision_with_a_non_utf8_link_reports_it(tmp_path):
    """#1272: ``repo scan <dir>@HEAD`` names the link as not scanned and exits 0, with no traceback."""
    root = _repo(tmp_path, {})
    git = lambda *a, data=None: subprocess.run(["git", "-c", "user.name=n", "-c", "user.email=a@b", *a], cwd=root,  # noqa: E731
                                               input=data, check=True, capture_output=True).stdout.decode().strip()
    oid = git("hash-object", "-w", "--stdin", data=b"\xff\xfex")
    git("update-index", "--add", "--cacheinfo", f"120000,{oid},AGENTS.md")
    git("commit", "-qm", "link")
    run = _cli("repo", "scan", f"{root}@HEAD")
    assert "Traceback" not in run.stderr + run.stdout, run.stderr
    assert run.returncode == 0, run.stderr + run.stdout
    assert "guidance file not scanned: AGENTS.md" in run.stdout + run.stderr


@pytest.mark.skipif(os.name == "nt", reason="a bytes link target is not portable to Windows")
def test_a_directory_link_with_non_utf8_text_raises_no_decode_error(tmp_path):
    """#1272: a path through ``.github/instructions -> r\\xe9al`` gives a refusal, not ``UnicodeDecodeError``."""
    root = tmp_path / "repo"
    (root / ".github").mkdir(parents=True)
    os.symlink(b"r\xe9al", os.fsencode(root / ".github" / "instructions"))
    (root / "AGENTS.md").write_text("See [x](.github/instructions/a.instructions.md)\n", encoding="utf-8")
    git = lambda *a: subprocess.run(["git", "-c", "user.name=n", "-c", "user.email=a@b", *a], cwd=root,  # noqa: E731
                                    check=True, capture_output=True).stdout.decode().strip()
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "i")
    tree = GitTree(root / ".git", git("rev-parse", "HEAD"))
    with pytest.raises(SourceArgumentError):
        tree.is_file(".github/instructions/a.instructions.md")
    run = _cli("repo", "scan", f"{root}@HEAD")
    assert "Traceback" not in run.stderr + run.stdout, run.stderr
    assert run.returncode in (0, 2)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
def test_a_fifo_is_not_opened_or_called_a_link(tmp_path):
    """#1272: a FIFO is refused as not a regular file, by every reader, without waiting for a writer."""
    os.mkfifo(tmp_path / "AGENTS.md")
    tree = WorkTree(tmp_path)
    for read in (tree.read_text, tree.read_bytes, tree.resolve):
        with pytest.raises(SourceArgumentError, match="not a regular file"):
            read("AGENTS.md")
    skipped: dict[str, str] = {}
    assert tree.read_many(["AGENTS.md"], skipped=skipped) == {}
    assert "not a regular file" in skipped["AGENTS.md"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
@pytest.mark.parametrize("command", ["scan", "budget"])
@pytest.mark.parametrize("name", ["AGENTS.md", "CLAUDE.md"])
def test_repo_commands_return_on_a_fifo_guidance_file(tmp_path, command, name):
    """#1272: ``repo scan`` and ``repo budget`` on a plain directory whose guidance file is a FIFO do not block."""
    os.mkfifo(tmp_path / name)
    run = _cli("repo", command, str(tmp_path))  # blocked on the FIFO, it fails at the test's timeout
    assert "Traceback" not in run.stderr + run.stdout, run.stderr
    assert run.returncode in (0, 1, 2)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
def test_scan_calls_a_fifo_instructions_file_not_regular_rather_than_a_link(tmp_path):
    """#1272: the message for a FIFO ``a.instructions.md`` names a non-regular file, not a link."""
    folder = tmp_path / ".github" / "instructions"
    folder.mkdir(parents=True)
    os.mkfifo(folder / "a.instructions.md")
    out = _cli("repo", "scan", str(tmp_path))
    text = out.stdout + out.stderr
    assert "links to nothing" not in text, text
    assert "not a regular file" in text, text


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
def test_budget_names_a_fifo_guidance_file_as_not_regular(tmp_path):
    """#1272: ``repo budget`` says a FIFO ``AGENTS.md`` is not a regular file, not that it is missing or a broken link."""
    os.mkfifo(tmp_path / "AGENTS.md")
    run = _cli("repo", "budget", str(tmp_path))
    text = run.stdout + run.stderr
    assert "not a regular file" in text, text
    assert "broken link" not in text, text


def test_a_slash_link_followed_through_an_outside_link_still_names_no_file(tmp_path):
    """#1272: ``AGENTS.md -> bad -> <root>/real.md/`` is ENOTDIR, though ``bad`` lies outside the root."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "real.md").write_text("x\n", encoding="utf-8")
    try:
        os.symlink(f"{root}/real.md/", tmp_path / "bad")
        os.symlink(str(tmp_path / "bad"), root / "AGENTS.md")
        os.symlink(f"{root}/real.md/", root / "direct.md")
    except OSError:
        pytest.skip("this file system cannot hold a symlink")
    tree = WorkTree(root)
    for name in ("AGENTS.md", "direct.md"):
        with pytest.raises(SourceError):
            tree.resolve(name)
    skipped: dict[str, str] = {}
    assert tree.read_many(["AGENTS.md", "direct.md"], skipped=skipped) == {}
    assert set(skipped) == {"AGENTS.md", "direct.md"}


@pytest.mark.skipif(os.name == "nt", reason="needs absolute symlinks")
def test_a_trailing_slash_survives_a_link_that_leaves_the_tree_and_returns(tmp_path):
    """#1272: ``AGENTS.md -> <out>/bad/`` and ``<out>/bad -> <root>/real.yaml`` is ENOTDIR, so it names no file."""
    root = _repo(tmp_path, {})
    out = tmp_path / "out"
    out.mkdir()
    os.symlink(root / "real.yaml", out / "bad")
    os.symlink(str(out / "bad") + "/", root / "AGENTS.md")
    with pytest.raises(SourceError):
        WorkTree(root).resolve("AGENTS.md")


@pytest.mark.skipif(os.name == "nt", reason="needs absolute symlinks")
@pytest.mark.parametrize("text", ["<root>/real.yaml/.", "<out>/plain/.", "<out>/back"])
def test_an_absolute_or_returning_slash_dot_link_to_a_file_names_no_file(tmp_path, text):
    """#1272: ``/.`` after a file is ENOTDIR whether the text names the root (``<root>/real.yaml/.``) or comes
    back from outside it (``<out>/back -> <root>/real.yaml/.``), so the file is neither resolved nor read."""
    out = tmp_path / "out"
    out.mkdir()
    root = _repo(tmp_path, {})
    os.symlink(root / "real.yaml", out / "plain")
    os.symlink(f"{root}/real.yaml/.", out / "back")
    os.symlink(text.replace("<root>", str(root)).replace("<out>", str(out)), root / "AGENTS.md")
    tree = WorkTree(root)
    with pytest.raises(SourceError):
        tree.resolve("AGENTS.md")
    skipped: dict[str, str] = {}
    assert tree.read_many(["AGENTS.md"], skipped=skipped) == {} and set(skipped) == {"AGENTS.md"}


@pytest.mark.skipif(os.sep == "\\", reason="simulates Windows on POSIX; a name cannot end in a backslash on Windows")
@pytest.mark.parametrize("text", ["real.yaml\\", "real.yaml\\.", "sub\\..\\real.yaml\\"])
def test_a_windows_link_ending_in_a_backslash_names_no_file_in_a_working_tree(tmp_path, monkeypatch, text):
    """#1327: where ``\\`` separates (Windows), ``nul.md -> real.yaml\\`` is ENOTDIR as ``real.yaml/`` is, so the
    working tree neither resolves nor reads the file; ``dirlink -> sub\\`` still names the directory."""
    root = _repo(tmp_path, {"nul.md": text, "dirlink": "sub\\"})
    tree = WorkTree(root)
    with monkeypatch.context() as m:
        m.setattr(os, "sep", "\\")  # the switch links._parts reads
        with pytest.raises(SourceError):
            tree.resolve("nul.md")
        skipped: dict[str, str] = {}
        assert tree.read_many(["nul.md"], skipped=skipped) == {} and set(skipped) == {"nul.md"}
        assert tree.resolve("dirlink", dirs=True) == "sub"


@pytest.mark.parametrize("text", ["C:\\repo\\real.md\\", "C:\\repo\\real.md\\.", "D:\\out\\back"])
def test_an_absolute_windows_link_ending_in_a_backslash_keeps_naming_a_directory(monkeypatch, text):
    """#1327: Windows ``Path`` drops a trailing ``\\`` or ``\\.``, so :func:`links._inside` hands the walk a ``/``
    for it, also when an outside link (``D:\\out\\back -> C:\\repo\\real.md\\.``) comes back into the root."""
    from pathlib import PureWindowsPath
    with monkeypatch.context() as m:
        m.setattr(os, "sep", "\\")
        m.setattr(links, "Path", PureWindowsPath)
        m.setattr(links, "_start", lambda t, here: (PureWindowsPath(t).parents[-1], list(PureWindowsPath(t).parts[1:])))  # no realpath: no drive here
        m.setattr(links, "_is_link", lambda p: p == PureWindowsPath("D:/out/back"))
        m.setattr(links, "link_text", lambda p: "C:\\repo\\real.md\\.")
        assert links._inside(PureWindowsPath("C:/repo"), text).endswith("real.md/")


@pytest.mark.skipif(os.sep == "\\", reason="a backslash separates components on Windows")
def test_a_git_tree_link_ending_in_a_backslash_names_the_file_so_named(tmp_path, monkeypatch):
    """#1327: in a revision a backslash is a name character on every platform, so ``l -> x\\`` reads the file ``x\\``."""
    root = _repo(tmp_path, {})
    (root / "x\\").write_text("named\n", encoding="utf-8")
    os.symlink("x\\", root / "l")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qm", "x"], cwd=root, check=True)
    tree = _trees(root)[1]
    with monkeypatch.context() as m:
        m.setattr(os, "sep", "\\")
        assert tree.resolve("l") == "x\\"


def test_unreadable_reason_goes_by_the_error_type_not_its_words():
    """#1272: a non-regular file is named by its exception type, whatever the message says."""
    from dokimi.repos.budget import _unreadable_reason
    assert _unreadable_reason(source.NotRegularFileError("x")) == "not a regular file"
    assert _unreadable_reason(SourceArgumentError("is not a regular file")) != "not a regular file"


def _patch_repo(tmp_path: Path, entries: dict[str, str], gitlinks: tuple[str, ...] = ()) -> Path:
    root = tmp_path / "repo"
    (root / "patchdir").mkdir(parents=True)
    (root / "patchdir" / "inner.patch").write_text("x\n", encoding="utf-8")
    (root / "real.patch").write_text("--- a\n+++ b\n", encoding="utf-8")
    for name, text in entries.items():
        try:
            os.symlink(text, root / name)
        except OSError:
            pytest.skip("this file system cannot hold a symlink")
    git = lambda *a: subprocess.run(["git", "-c", "user.name=n", "-c", "user.email=a@b", *a], cwd=root,  # noqa: E731
                                    check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", "-A")
    for path in gitlinks:
        git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},{path}")
    git("commit", "-qm", "c")
    return root


@pytest.mark.parametrize("name, text, gitlinks, expected", [
    ("to_dir", "patchdir", (), False),
    ("to_gitlink", "sub", ("sub",), False),
    ("dangling", "nowhere", (), False),
    ("to_file", "real.patch", (), True),
    ("chain", "to_file", (), True),
    ("to_dir_chain", "to_dir", (), False),
])
def test_is_file_follows_the_last_link_in_both_trees(tmp_path, name, text, gitlinks, expected):
    """#1300: a committed link is a file only where it ends, so ``GitTree`` and ``WorkTree`` agree on a patch path."""
    entries = {"to_dir": "patchdir", "to_file": "real.patch", name: text}
    root = _patch_repo(tmp_path, entries, gitlinks)
    for gitlink in gitlinks:  # a checkout holds a submodule as an empty directory
        (root / gitlink).mkdir(exist_ok=True)
    for tree in _trees(root):
        assert tree.is_file(name) is expected, type(tree).__name__


def test_a_link_loop_is_not_swallowed_by_is_file_at_a_revision(tmp_path):
    """#910: a link loop at a revision keeps raising, as it did before the last link was followed."""
    root = _patch_repo(tmp_path, {"a": "b", "b": "a"})
    with pytest.raises(SourceArgumentError, match="too many levels"):
        _trees(root)[1].is_file("a")


def _task_repo(tmp_path: Path, entries: dict[str, str]) -> Path:
    """A repo with ``shared.patch`` at the root and ``t/`` as a task directory holding the links in ``entries``."""
    root = tmp_path / "repo"
    (root / "t" / "hidden").mkdir(parents=True)
    (root / "shared.patch").write_text("--- a\n+++ b\n", encoding="utf-8")
    (root / "t" / "own.patch").write_text("--- a\n+++ b\n", encoding="utf-8")
    for name, text in entries.items():
        try:
            os.symlink(text, root / "t" / name)
        except OSError:
            pytest.skip("this file system cannot hold a symlink")
    git = lambda *a: subprocess.run(["git", "-c", "user.name=n", "-c", "user.email=a@b", *a], cwd=root,  # noqa: E731
                                    check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "c")
    return root


@pytest.mark.parametrize("name, needle, refused", [
    ("own.patch", None, False),
    ("outside.patch", "is not a file in the task directory", True),
    ("a.patch", "a.patch", False),  # a loop: reported, not raised (a work tree before Python 3.13 raised RuntimeError)
    ("dir.patch", "patch file does not exist: dir.patch", False),
    ("missing.patch", "patch file does not exist: missing.patch", False),
])
def test_a_patch_link_is_judged_alike_in_both_trees(tmp_path, name, needle, refused):
    """#1300, #1275: a patch that is a link loop, ends at no file, or leaves the task directory is reported, not raised."""
    from dokimi.repos.manifest import _patch_file_problem
    root = _task_repo(tmp_path, {"outside.patch": "../shared.patch", "a.patch": "b.patch", "b.patch": "a.patch",
                                 "dir.patch": "hidden"})
    for tree in _trees(root):
        found = _patch_file_problem(tree, "t", name)
        if needle is None:
            assert found is None, type(tree).__name__
        else:
            assert found is not None and needle in found[0] and found[1] is refused, (type(tree).__name__, found)


@pytest.mark.parametrize("name, expected", [
    ("ok.py", None),
    ("missing.py", "hidden file does not exist: hidden/missing.py"),
    ("dangling.py", "hidden file is a symbolic link: hidden/dangling.py"),
    ("loop.py", "hidden file is a symbolic link: hidden/loop.py"),
    ("real.py", "hidden file is a symbolic link: hidden/real.py"),
])
def test_a_hidden_file_problem_names_a_link_only_for_a_link_in_both_trees(tmp_path, name, expected):
    """#1300: an ordinary missing hidden file is "does not exist" in a working tree as at a revision; a link is a link."""
    from dokimi.repos.manifest import _hidden_file_problem
    root = _task_repo(tmp_path, {})
    (root / "t/hidden/ok.py").write_text("x\n", encoding="utf-8")
    try:
        os.symlink("nowhere", root / "t/hidden/dangling.py")
        os.symlink("loop.py", root / "t/hidden/loop.py")
        os.symlink("ok.py", root / "t/hidden/real.py")
    except OSError:
        pytest.skip("this file system cannot hold a symlink")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=n", "-c", "user.email=a@b", "commit", "-qm", "d"], cwd=root, check=True)
    for tree in _trees(root):
        assert _hidden_file_problem(tree, "t", name) == expected, type(tree).__name__
