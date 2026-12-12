# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""dokimi.digest.tree_digest: the one tree hash the build context and the other digests share."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from dokimi.digest import tree_digest

symlinks = pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs privileges on Windows")


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")  # LF on every OS
    return root


def _track_executable(root: Path, rel: str) -> None:
    """Record ``rel`` as 100755 in the index whatever the disk says (chmod sets no exec bit on Windows)."""
    _index_mode(root, rel, "+x")


def _index_mode(root: Path, rel: str, change: str) -> None:
    """Set the index's executable bit for ``rel`` (``+x`` or ``-x``) and leave the disk alone."""
    subprocess.run(["git", "-C", str(root), "update-index", f"--chmod={change}", "--", rel], check=True)


def test_the_same_content_at_another_path_digests_the_same(tmp_path):
    a = _write(tmp_path / "a", {"SKILL.md": "x\n", "scripts/run.py": "print(1)\n"})
    b = _write(tmp_path / "b", {"SKILL.md": "x\n", "scripts/run.py": "print(1)\n"})
    assert tree_digest(a) == tree_digest(b)


def test_a_byte_a_new_file_or_a_rename_each_moves_the_digest(tmp_path):
    root = _write(tmp_path / "t", {"SKILL.md": "x\n", "a.txt": "1\n"})
    base = tree_digest(root)
    (root / "a.txt").write_text("2\n", encoding="utf-8")
    edited = tree_digest(root)
    assert edited != base
    (root / "b.txt").write_text("new\n", encoding="utf-8")
    assert tree_digest(root) not in (base, edited)
    before_rename = tree_digest(root)
    (root / "a.txt").rename(root / "a2.txt")  # same sort position, so only the name can move the digest
    assert tree_digest(root) != before_rename


@pytest.mark.skipif(os.name == "nt", reason="chmod does not change the executable bit on Windows")
def test_the_executable_bit_is_part_of_the_digest(tmp_path):
    root = _write(tmp_path / "t", {"run.sh": "echo\n"})
    (root / "run.sh").chmod(0o644)
    before = tree_digest(root)
    (root / "run.sh").chmod(0o755)
    assert tree_digest(root) != before


@symlinks
def test_a_directory_symlink_root_digests_its_target_not_the_tree_under_it(tmp_path):
    one = _write(tmp_path / "one", {"SKILL.md": "x\n"})
    two = _write(tmp_path / "two", {"SKILL.md": "x\n"})
    link = tmp_path / "link"
    os.symlink(one, link, target_is_directory=True)
    before = tree_digest(link)
    link.unlink()
    os.symlink(two, link, target_is_directory=True)
    assert tree_digest(link) != before


@symlinks
def test_a_dangling_root_symlink_digests_its_target_text(tmp_path):
    link = tmp_path / "link"
    os.symlink("missing-a", link)
    before = tree_digest(link)
    link.unlink()
    os.symlink("missing-b", link)
    assert tree_digest(link) != before


def test_exclude_leaves_out_a_subtree_and_nothing_else(tmp_path):
    full = _write(tmp_path / "full", {"SKILL.md": "x\n", "evals/q.json": "[]\n", "evalsx/keep.txt": "k\n"})
    bare = _write(tmp_path / "bare", {"SKILL.md": "x\n", "evalsx/keep.txt": "k\n"})
    assert tree_digest(full, exclude=["evals"]) == tree_digest(bare)
    assert tree_digest(full) != tree_digest(bare)


def test_exclude_takes_a_file_path_too(tmp_path):
    full = _write(tmp_path / "full", {"a.txt": "a\n", "b/notes.md": "n\n"})
    bare = _write(tmp_path / "bare", {"a.txt": "a\n"})
    (bare / "b").mkdir()  # the directory entry stays; only the excluded file goes
    assert tree_digest(full, exclude=["b/notes.md"]) == tree_digest(bare)


def test_a_file_root_digests_as_itself(tmp_path):
    one = _write(tmp_path / "one", {"q.json": "[1]\n"})
    two = _write(tmp_path / "two", {"elsewhere.json": "[1]\n"})
    assert tree_digest(one / "q.json") == tree_digest(two / "elsewhere.json")
    assert tree_digest(one / "q.json") != tree_digest(_write(tmp_path / "three", {"q.json": "[2]\n"}) / "q.json")


def test_the_digest_is_bare_hex(tmp_path):
    digest = tree_digest(_write(tmp_path / "t", {"a": "a\n"}))
    assert len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file names and link targets are bytes")
def test_an_undecodable_name_and_link_target_digest_without_error(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    fd = os.open(os.fsencode(root) + b"/bad-\xff", os.O_CREAT | os.O_WRONLY, 0o644)
    os.close(fd)
    os.symlink(b"target-\xff", os.fsencode(root / "link"))
    first = tree_digest(root)
    other = tmp_path / "other"
    other.mkdir()
    fd = os.open(os.fsencode(other) + b"/bad-\xfe", os.O_CREAT | os.O_WRONLY, 0o644)
    os.close(fd)
    os.symlink(b"target-\xff", os.fsencode(other / "link"))
    assert first != tree_digest(other)


@pytest.mark.skipif(shutil.which("git") is None, reason="the mode bit comes from git's index; needs git")
def test_the_executable_bit_is_the_one_git_records_not_the_disk_one(tmp_path):
    root = _write(tmp_path / "t", {"run.sh": "echo\n"})
    (root / "run.sh").chmod(0o644)  # the disk bit stays put: a change to the index alone must move the digest
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "run.sh"], check=True)
    _track_executable(root, "run.sh")  # chmod does not set the bit on Windows: the index must say 100755 on every OS
    before = tree_digest(root, exclude=[".git"])  # .git holds the index itself, which changes with it
    (root / "run.sh").chmod(0o755)  # a Windows checkout has no exec bit on disk; git still records 100755
    assert tree_digest(root, exclude=[".git"]) == before
    _index_mode(root, "run.sh", "-x")
    assert tree_digest(root, exclude=[".git"]) != before


@symlinks
def test_an_absolute_link_inside_the_tree_digests_the_same_at_another_path(tmp_path):
    a = _write(tmp_path / "a", {"q.json": "[]\n", "other.json": "[1]\n"})
    b = _write(tmp_path / "b", {"q.json": "[]\n", "other.json": "[1]\n"})
    os.symlink(a / "q.json", a / "current")  # an absolute target: the checkout path must not reach the digest
    os.symlink(b / "q.json", b / "current")
    assert tree_digest(a) == tree_digest(b)
    before = tree_digest(a)
    (a / "current").unlink()
    os.symlink(a / "other.json", a / "current")
    assert tree_digest(a) != before


@symlinks
def test_a_dotdot_after_a_link_is_kept_so_retargeting_through_it_moves_the_digest(tmp_path):
    # root/hop/../x reaches /outside/x when hop is a link; collapsing the ".." would make it root/x
    root = _write(tmp_path / "repo", {"x": "x\n"})
    outside = tmp_path / "outside" / "sub"
    outside.mkdir(parents=True)
    os.symlink(outside, root / "hop")
    os.symlink(root / "hop" / ".." / "x", root / "current")
    before = tree_digest(root)
    (root / "current").unlink()
    os.symlink(root / "x", root / "current")
    assert tree_digest(root) != before


@symlinks
def test_an_absolute_link_ending_in_a_slash_digests_differently_from_one_without(tmp_path):
    # root/q.json/ and root/q.json/. do not resolve for a regular file; they must not digest as root/q.json
    plain, slash, dot = (_write(tmp_path / n, {"q.json": "[]\n"}) for n in ("plain", "slash", "dot"))
    os.symlink(f"{plain}/q.json", plain / "current")
    os.symlink(f"{slash}/q.json/", slash / "current")
    os.symlink(f"{dot}/q.json/.", dot / "current")
    assert tree_digest(slash) != tree_digest(plain)
    assert tree_digest(dot) != tree_digest(plain)


@symlinks
def test_a_root_link_to_itself_digests_differently_from_a_link_to_dot(tmp_path):
    loop, dot = tmp_path / "loop", tmp_path / "dot"
    os.symlink(loop, loop)
    os.symlink(".", dot)
    assert tree_digest(loop) != tree_digest(dot)


@symlinks
def test_a_root_link_to_a_descendant_of_itself_digests_differently_from_a_relative_one(tmp_path):
    # root -> root/child loops through the root; root -> child is the sibling directory. Both would read "child"
    root = tmp_path / "link"
    os.symlink(root / "child", root)
    looping = tree_digest(root)
    root.unlink()
    os.symlink("child", root)
    assert tree_digest(root) != looping


@symlinks
@pytest.mark.parametrize("suffix", ["/", "/."])
def test_a_root_link_through_a_subdirectory_to_the_root_digests_differently_from_the_filesystem_root(tmp_path, suffix):
    # current sits directly under the root and targets <root>/sub/.. (a real sub): settled, it is the root itself, not
    # "/" -- a retarget between the two must move the digest
    inside = _write(tmp_path / "a", {"q.json": "[]\n", "sub/keep": "x\n"})
    os.symlink(f"{inside}/sub/..{suffix}", inside / "current")
    outside = _write(tmp_path / "b", {"q.json": "[]\n", "sub/keep": "x\n"})
    os.symlink("/", outside / "current")
    assert tree_digest(inside) != tree_digest(outside)


def test_a_windows_extended_path_prefix_is_read_as_the_plain_path():
    # os.readlink on Windows returns the \\?\ form of an absolute link target; the containment check needs the plain one
    from dokimi.digest import strip_extended_prefix

    assert strip_extended_prefix("\\\\?\\C:\\checkout\\tree\\q.json") == "C:\\checkout\\tree\\q.json"
    assert strip_extended_prefix("\\\\?\\UNC\\srv\\share\\q.json") == "\\\\srv\\share\\q.json"
    assert strip_extended_prefix("C:\\checkout\\tree\\q.json") == "C:\\checkout\\tree\\q.json"
    assert strip_extended_prefix("q.json") == "q.json"


@pytest.mark.skipif(os.name != "nt", reason="the extended-path prefix is what Windows reads an absolute link back as")
def test_an_absolute_link_inside_the_tree_digests_the_same_at_another_path_on_windows(tmp_path):
    a = _write(tmp_path / "a", {"q.json": "[]\n"})
    b = _write(tmp_path / "b", {"q.json": "[]\n"})
    try:
        os.symlink(a / "q.json", a / "current")
        os.symlink(b / "q.json", b / "current")
    except OSError:
        pytest.skip("creating symlinks needs privileges on Windows")
    assert tree_digest(a) == tree_digest(b)


@pytest.mark.skipif(shutil.which("git") is None, reason="the mode bit comes from git's index; needs git")
def test_a_tracked_file_whose_name_has_brackets_takes_its_mode_from_the_index(tmp_path):
    # ls-files reads the name as a glob unless it is literal: [1] would match nothing and the disk bit would count
    root = _write(tmp_path / "t", {"question[1].json": "[]\n"})
    (root / "question[1].json").chmod(0o644)  # the disk bit stays put, so only the index can tell the modes apart
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "question[1].json"], check=True)
    _track_executable(root, "question[1].json")
    before = tree_digest(root / "question[1].json")  # a file root: git is asked for its name as the pathspec
    (root / "question[1].json").chmod(0o755)
    assert tree_digest(root / "question[1].json") == before
    _index_mode(root, "question[1].json", "-x")
    assert tree_digest(root / "question[1].json") != before


@pytest.mark.skipif(shutil.which("git") is None, reason="the mode bit comes from git's index; needs git")
def test_a_tracked_mode_past_the_capture_limit_still_comes_from_the_index(tmp_path):
    # git's listing of a large tree passes 1 MiB; the middle of it was replaced by a marker, so entries there
    # fell back to the disk bit
    names = [f"f{i:05d}-" + "x" * 200 for i in range(7000)]
    root = _write(tmp_path / "t", {name: "a\n" for name in names})
    target = names[3500]
    (root / target).chmod(0o644)  # the disk bit stays put: the index alone decides the digest
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    _track_executable(root, target)
    before = tree_digest(root, exclude=[".git"])
    (root / target).chmod(0o755)
    assert tree_digest(root, exclude=[".git"]) == before
    _index_mode(root, target, "-x")
    assert tree_digest(root, exclude=[".git"]) != before


def test_mixed_case_names_are_ordered_by_code_point_on_every_os(tmp_path):
    # Path sorting folds case on Windows, so "a.txt" sorted before "B.txt" there and after it on POSIX
    root = _write(tmp_path / "t", {"B.txt": "2\n", "a.txt": "1\n", "a/nested.txt": "3\n"})
    expected = hashlib.sha256()
    for rel in sorted(["B.txt", "a.txt", "a", "a/nested.txt"], key=lambda r: tuple(r.split("/"))):
        if (root / rel).is_dir():
            expected.update(b"D " + rel.encode() + b"\0")
            continue
        expected.update(b"F " + rel.encode() + b"\0" + b"0\0")
        expected.update(hashlib.sha256((root / rel).read_bytes()).digest())
    assert tree_digest(root) == expected.hexdigest()


@symlinks
def test_an_absolute_link_whose_dotdot_leaves_the_tree_is_hashed_as_written(tmp_path):
    # /one/tree/../external names /one/external; written relative, the link would read the same in a copy at /two
    # and hide that its target lies elsewhere
    roots = {}
    for name in ("one", "two"):
        root = _write(tmp_path / name / "tree", {"SKILL.md": "x\n"})
        _write(tmp_path / name / "external", {"q.json": "[]\n"})
        os.symlink(f"{root}/../external/q.json", root / "link.json")
        roots[name] = root
    assert tree_digest(roots["one"]) != tree_digest(roots["two"])


@pytest.mark.skipif(os.name != "nt", reason="drive letters and directory names fold case on Windows only")
def test_an_absolute_link_inside_the_tree_matches_whatever_the_case_of_its_target(tmp_path):
    a = _write(tmp_path / "a", {"q.json": "[]\n"})
    b = _write(tmp_path / "b", {"q.json": "[]\n"})
    try:
        os.symlink(str(a / "q.json").lower(), a / "current")  # the same file, spelled in another case
        os.symlink(b / "q.json", b / "current")
    except OSError:
        pytest.skip("creating symlinks needs privileges on Windows")
    assert tree_digest(a) == tree_digest(b)


@pytest.mark.skipif(os.name == "nt", reason="a directory's mode bits do not stop reads on Windows")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads any directory: the test cannot fail there")
def test_a_readable_link_to_an_unreadable_target_digests_by_its_text(tmp_path):
    # the link is readable, but its target's directory has no search permission: the link is hashed by its text, not read
    private = tmp_path / "private"
    private.mkdir()
    (private / "q.json").write_text("[]\n", encoding="utf-8")
    root = _write(tmp_path / "t", {"x.json": "[]\n"})
    os.symlink(private / "q.json", root / "link.json")
    os.chmod(private, 0)
    try:
        assert tree_digest(root / "link.json")
        assert tree_digest(root)
    finally:
        os.chmod(private, 0o700)  # owner access back so tmp_path can be removed


@pytest.mark.skipif(os.name == "nt", reason="a directory's mode bits do not stop listing on Windows")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root lists any directory: the test cannot fail there")
def test_a_directory_that_can_be_entered_but_not_listed_raises_and_is_never_left_out(tmp_path):
    root = _write(tmp_path / "t", {"a.md": "a\n", "refs/b.md": "v1\n"})
    (root / "refs").chmod(0o311)  # enterable, not listable
    try:
        with pytest.raises(PermissionError):
            tree_digest(root, tracked={})
    finally:
        (root / "refs").chmod(0o700)  # so tmp_path can be removed



@symlinks
def test_an_absolute_link_that_leaves_the_tree_and_comes_back_digests_the_same_at_another_path(tmp_path):
    # /tmp/a/../a/q.json re-enters the tree at its own q.json: the checkout's name must not reach the digest
    roots = {name: _write(tmp_path / name, {"q.json": "[]\n"}) for name in ("a", "b")}
    for name, root in roots.items():
        os.symlink(f"{root}/../{name}/q.json", root / "current")
    assert tree_digest(roots["a"]) == tree_digest(roots["b"])


def test_an_absolute_link_in_a_subdirectory_that_leaves_the_tree_and_comes_back_is_read_from_its_directory(tmp_path):
    # sub/l -> <root>/../t/x folds to the root's x, so the text climbs out of sub first: ../x, not x
    from dokimi.digest import link_text

    root = _write(tmp_path / "t", {"x": "x\n", "sub/x": "inner\n"})
    try:
        (root / "sub" / "l").symlink_to(os.path.join(root, "..", "t", "x"))
    except OSError:
        pytest.skip("symlinks unavailable")
    assert link_text(root / "sub" / "l", root) == "../x"


def test_an_absolute_link_into_a_sibling_whose_name_starts_with_the_roots_is_outside_the_tree(tmp_path):
    # <tmp>/t2/q.json shares the prefix <tmp>/t but not the directory: it is external, not the relative 2/q.json
    from dokimi.digest import link_text

    root = _write(tmp_path / "t", {"2/q.json": "[]\n"})
    sibling = _write(tmp_path / "t2", {"q.json": "[]\n"})
    try:
        (root / "l").symlink_to(sibling / "q.json")
    except OSError:
        pytest.skip("symlinks unavailable")
    assert link_text(root / "l", root) == os.fspath(sibling / "q.json")


@pytest.mark.skipif(os.name == "nt", reason="':' is not allowed in a Windows file name")
@pytest.mark.skipif(shutil.which("git") is None, reason="the mode bit comes from git's index; needs git")
def test_a_tracked_file_whose_name_starts_with_a_colon_takes_its_mode_from_the_index(tmp_path):
    # without --literal-pathspecs git reads ':x.sh' as pathspec magic naming x.sh, and the disk bit would count
    root = _write(tmp_path / "t", {":x.sh": "echo\n"})
    (root / ":x.sh").chmod(0o644)  # the disk bit stays put, so only the index can tell the modes apart
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "--", ":(literal):x.sh"], check=True)
    _track_executable(root, ":x.sh")
    before = tree_digest(root / ":x.sh")  # a file root: git is asked for its name as the pathspec
    (root / ":x.sh").chmod(0o755)
    assert tree_digest(root / ":x.sh") == before
    _index_mode(root, ":x.sh", "-x")
    assert tree_digest(root / ":x.sh") != before


@symlinks
def test_a_dotdot_after_a_missing_directory_is_kept_so_the_link_does_not_digest_as_its_folded_target(tmp_path):
    # root/gone/../x is ENOENT while gone is absent (a dangling link), not root/x: the two must not digest alike
    dangling = _write(tmp_path / "a", {"x": "x\n"})
    os.symlink(f"{dangling}/gone/../x", dangling / "current")
    direct = _write(tmp_path / "b", {"x": "x\n"})
    os.symlink(f"{direct}/x", direct / "current")
    assert tree_digest(dangling) != tree_digest(direct)


def test_crlf_text_digests_as_its_bytes_outside_git(tmp_path):
    lf = _write(tmp_path / "lf", {"SKILL.md": "a\nb\n"})
    crlf = _write(tmp_path / "crlf", {"SKILL.md": "a\r\nb\r\n"})
    assert tree_digest(lf) != tree_digest(crlf)  # the build context hashes bytes as they are
    assert tree_digest(lf, git=True) != tree_digest(crlf, git=True)  # no work tree: git-mode falls back to the bytes


def test_a_relative_link_target_is_hashed_with_forward_slashes_on_any_os():
    from dokimi.digest import _posix_separators

    assert _posix_separators("..\\vendor\\a", "\\") == "../vendor/a"  # Windows: os.readlink gives the native separator
    assert _posix_separators("../vendor/a", "/") == "../vendor/a"
    assert _posix_separators("a\\b", "/") == "a\\b"  # POSIX: a backslash is part of the name
