# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for scripts/fix_notice.py (#1707): scratch repositories with fixed commit dates, no network."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "fix_notice", Path(__file__).resolve().parents[1] / "scripts" / "fix_notice.py")
assert _spec and _spec.loader
fn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fn)

PATH = "dokimi/dokimi/mod.py"
HEAD_DAY = date(2026, 12, 10)
EARLIER_FIX = "fix(repo): widen the check (#1234)"
PR_FIX = "fix(repo): take another input (#2000)"


class Scratch:
    def __init__(self, path: Path) -> None:
        self.path = path
        for cmd in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"],
                    ["config", "commit.gpgsign", "false"]):
            self.git(*cmd)

    def git(self, *args: str, env: dict[str, str] | None = None) -> None:
        subprocess.run(["git", *args], cwd=self.path, check=True, env={**os.environ, **(env or {})})

    def commit(self, subject: str, day: date, files: dict[str, str]) -> None:
        for name, text in files.items():
            target = self.path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        stamp = f"{day.isoformat()}T12:00:00+00:00"
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})

    def to_pr_branch(self) -> None:
        self.git("branch", "-M", "main")
        self.git("checkout", "-q", "-b", "pr")


def text(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def base_lines() -> list[str]:
    return [f"v{i} = {i}" for i in range(12)]


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("PR_TITLE", "GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scratch:
    monkeypatch.setattr(fn, "REPO", tmp_path)
    return Scratch(tmp_path)


def history(s: Scratch, *, earlier: str = EARLIER_FIX, earlier_day: date = HEAD_DAY - timedelta(days=3),
            rewrite: int = 3, pr: str = PR_FIX, head_day: date = HEAD_DAY, path: str = PATH) -> None:
    """main: init, then ``earlier`` writes lines 3-7; pr: one commit that rewrites the first ``rewrite`` of them."""
    old = base_lines()
    s.commit("chore: init", date(2026, 10, 1), {path: text(old)})
    fixed = old[:]
    fixed[2:7] = [f"w{i} = {i}" for i in range(5)]
    s.commit(earlier, earlier_day, {path: text(fixed)})
    s.to_pr_branch()
    new = fixed[:]
    new[2:2 + rewrite] = [f"z{i} = {i}" for i in range(rewrite)]
    s.commit(pr, head_day, {path: text(new)})


def run(capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, list[str]]:
    code = fn.main(["--base", "main", "--head", "pr", *extra])
    return code, capsys.readouterr().out.splitlines()


def test_a_fix_that_rewrites_lines_of_a_recent_fix_gets_the_notice(scratch: Scratch, capsys) -> None:
    """#1707: the first line is the metric, the sentence names the earlier PR, the lines and the days."""
    history(scratch)
    code, out = run(capsys)
    assert code == 0
    assert out[0] == "fix notice: 1"
    assert out[1] == (f"This PR rewrites 3 lines that #1234 wrote 3 days ago ({EARLIER_FIX}). "
                      "If it handles another input of the same code, list the input shapes of the class and test them.")


def test_an_earlier_fix_without_a_pr_number_is_named_by_its_short_hash(scratch: Scratch, capsys) -> None:
    history(scratch, earlier="fix: widen the check")
    sha = fn._git("rev-parse", "--short=7", "main").strip()
    _, out = run(capsys)
    assert out[1].startswith(f"This PR rewrites 3 lines that {sha} wrote 3 days ago")


@pytest.mark.parametrize(("rewrite", "first"), [(2, "fix notice: none"), (3, "fix notice: 1")])
def test_three_rewritten_lines_are_the_limit(scratch: Scratch, capsys, rewrite: int, first: str) -> None:
    history(scratch, rewrite=rewrite)
    code, out = run(capsys)
    assert (code, out[0]) == (0, first)


@pytest.mark.parametrize(("days", "first"), [(14, "fix notice: 1"), (15, "fix notice: none")])
def test_fourteen_days_are_the_limit(scratch: Scratch, capsys, days: int, first: str) -> None:
    history(scratch, earlier_day=HEAD_DAY - timedelta(days=days))
    code, out = run(capsys)
    assert (code, out[0]) == (0, first)


def test_an_earlier_commit_dated_after_head_gives_no_notice(scratch: Scratch, capsys) -> None:
    history(scratch, earlier_day=HEAD_DAY + timedelta(days=2))
    code, out = run(capsys)
    assert (code, out) == (0, ["fix notice: none"])


def test_an_earlier_commit_that_is_not_a_fix_gives_no_notice(scratch: Scratch, capsys) -> None:
    history(scratch, earlier="feat(repo): widen the check (#1234)")
    code, out = run(capsys)
    assert (code, out) == (0, ["fix notice: none"])


def _two_writers(s: Scratch) -> list[str]:
    """main: a fix wrote lines 3-5 and a later feature wrote lines 6-9, both within the 14 days."""
    old = base_lines()
    s.commit("chore: init", date(2026, 10, 1), {PATH: text(old)})
    first = old[:]
    first[2:5] = [f"f{i} = {i}" for i in range(3)]
    s.commit(EARLIER_FIX, HEAD_DAY - timedelta(days=5), {PATH: text(first)})
    second = first[:]
    second[5:9] = [f"g{i} = {i}" for i in range(4)]
    s.commit("feat(repo): add a mode (#1300)", HEAD_DAY - timedelta(days=4), {PATH: text(second)})
    s.to_pr_branch()
    return second


def test_a_fix_that_wrote_fewer_of_the_lines_than_another_commit_gives_no_notice(scratch: Scratch, capsys) -> None:
    """The measured rule: the commit that wrote most of the rewritten lines must be the recent fix, not just one that wrote 3."""
    new = _two_writers(scratch)
    new[2:9] = [f"z{i} = {i}" for i in range(7)]
    scratch.commit(PR_FIX, HEAD_DAY, {PATH: text(new)})
    code, out = run(capsys)
    assert (code, out) == (0, ["fix notice: none"])


def test_the_same_fix_speaks_when_the_pr_rewrites_mostly_its_lines(scratch: Scratch, capsys) -> None:
    new = _two_writers(scratch)
    new[2:6] = [f"z{i} = {i}" for i in range(4)]
    scratch.commit(PR_FIX, HEAD_DAY, {PATH: text(new)})
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")
    assert "rewrites 3 lines that #1234" in out[1]


@pytest.mark.parametrize(("args", "env", "subject", "first"), [
    (["--title", "feat: x"], None, PR_FIX, "fix notice: not a fix PR"),
    ([], "feat: y", PR_FIX, "fix notice: not a fix PR"),
    ([], None, "feat(repo): z (#2000)", "fix notice: not a fix PR"),
    (["--title", "FIX(Scope): x"], None, "feat: z", "fix notice: 1"),
    (["--title", "fix: x"], "feat: y", "feat: z", "fix notice: 1"),
    ([], "", PR_FIX, "fix notice: 1"),
    ([], "", "feat: z", "fix notice: not a fix PR"),
])
def test_the_title_decides_whether_the_pr_is_a_fix(scratch: Scratch, capsys, monkeypatch, args, env, subject, first) -> None:
    """--title wins over PR_TITLE, which wins over the first commit's subject; an empty PR_TITLE is no title."""
    if env is not None:
        monkeypatch.setenv("PR_TITLE", env)
    history(scratch, pr=subject)
    code, out = run(capsys, *args)
    assert (code, out[0]) == (0, first)


@pytest.mark.parametrize(("title", "expected"), [
    ("fix: x", True), ("fix(scope): x", True), ("fix!: x", True), ("FIX(Scope): x", True),
    ("Fix/repo run task symlink escape", True), ("fix the reader", True),
    ("fixes: x", False), ("fixture: x", False), ("feat: fix x", False), ("", False),
])
def test_a_title_that_starts_with_the_word_fix_is_a_fix(title: str, expected: bool) -> None:
    """#1707: the measurement counted any title starting with the word fix, in any case."""
    assert fn.is_fix(title) is expected


def test_the_earlier_commit_subject_is_read_as_a_fix_title_is(scratch: Scratch, capsys) -> None:
    history(scratch, earlier="Fix/widen the check (#1234)")
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")


def _tied_writers(s: Scratch, older: str, newer: str) -> None:
    """main: ``older`` wrote lines 3-5 and ``newer`` lines 6-8, both within 14 days; the PR rewrites all six."""
    old = base_lines()
    s.commit("chore: init", date(2026, 10, 1), {PATH: text(old)})
    first = old[:]
    first[2:5] = [f"f{i} = {i}" for i in range(3)]
    s.commit(older, HEAD_DAY - timedelta(days=6), {PATH: text(first)})
    second = first[:]
    second[5:8] = [f"g{i} = {i}" for i in range(3)]
    s.commit(newer, HEAD_DAY - timedelta(days=2), {PATH: text(second)})
    s.to_pr_branch()
    new = second[:]
    new[2:8] = [f"z{i} = {i}" for i in range(6)]
    s.commit(PR_FIX, HEAD_DAY, {PATH: text(new)})


def test_a_tie_between_two_commits_goes_to_the_newer_one_when_it_is_the_fix(scratch: Scratch, capsys) -> None:
    _tied_writers(scratch, "feat(repo): add a mode (#1300)", "fix(repo): later fix (#1400)")
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")
    assert "rewrites 3 lines that #1400 wrote 2 days ago" in out[1]


def test_a_tie_between_two_commits_gives_no_notice_when_the_newer_one_is_not_a_fix(scratch: Scratch, capsys) -> None:
    _tied_writers(scratch, "fix(repo): earlier fix (#1400)", "feat(repo): add a mode (#1300)")
    code, out = run(capsys)
    assert (code, out) == (0, ["fix notice: none"])


def test_a_rewrite_of_only_blank_and_comment_lines_falls_back_to_the_added_hunks(scratch: Scratch, capsys) -> None:
    """The fix wrote lines 5-8; the PR rewrites a comment-only line 11 and adds after old lines 4 and 6: 1 + 2 lines."""
    old = base_lines()
    old[10] = "# a note"
    scratch.commit("chore: init", date(2026, 10, 1), {PATH: text(old)})
    fixed = old[:]
    fixed[4:8] = [f"w{i} = {i}" for i in range(4)]
    scratch.commit(EARLIER_FIX, HEAD_DAY - timedelta(days=2), {PATH: text(fixed)})
    scratch.to_pr_branch()
    new = fixed[:]
    new[10] = "# another note"
    new.insert(6, "added_6 = 6")
    new.insert(4, "added_4 = 4")
    scratch.commit(PR_FIX, HEAD_DAY, {PATH: text(new)})
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")
    assert "rewrites 3 lines" in out[1]


def _added_lines(s: Scratch, after: list[int]) -> None:
    """main: a fix wrote lines 5-8; pr only adds a line after each old line in ``after``."""
    old = base_lines()
    s.commit("chore: init", date(2026, 10, 1), {PATH: text(old)})
    fixed = old[:]
    fixed[4:8] = [f"w{i} = {i}" for i in range(4)]
    s.commit(EARLIER_FIX, HEAD_DAY - timedelta(days=2), {PATH: text(fixed)})
    s.to_pr_branch()
    new = fixed[:]
    for n in sorted(after, reverse=True):
        new.insert(n, f"added_{n} = {n}")
    s.commit(PR_FIX, HEAD_DAY, {PATH: text(new)})


@pytest.mark.parametrize(("after", "first"), [([4, 6], "fix notice: 1"), ([4, 8], "fix notice: none")])
def test_a_diff_that_only_adds_blames_the_two_lines_at_each_hunk(scratch: Scratch, capsys, after, first) -> None:
    """Adds after old lines 4 and 6 blame lines 4-5 and 6-7: 1 + 2 lines of the fix; after 4 and 8, 1 + 1."""
    _added_lines(scratch, after)
    code, out = run(capsys)
    assert (code, out[0]) == (0, first)
    if first == "fix notice: 1":
        assert "rewrites 3 lines" in out[1]


def _fix_owns_and_pr_adds(s: Scratch, owned: list[int], after: list[int]) -> None:
    """main: a fix wrote the 1-based ``owned`` lines of a 12-line file; pr adds a line after each old line in ``after``."""
    old = base_lines()
    s.commit("chore: init", date(2026, 10, 1), {PATH: text(old)})
    fixed = old[:]
    for n in owned:
        fixed[n - 1] = f"w{n} = {n}"
    s.commit(EARLIER_FIX, HEAD_DAY - timedelta(days=2), {PATH: text(fixed)})
    s.to_pr_branch()
    new = fixed[:]
    for n in sorted(after, reverse=True):
        new.insert(n, f"added_{n} = {n}")
    s.commit(PR_FIX, HEAD_DAY, {PATH: text(new)})


def test_two_insertions_one_line_apart_count_the_line_between_them_once(scratch: Scratch, capsys) -> None:
    """The fix wrote old lines 5 and 6; adds after 5 and after 6 blame 5-6 and 6-7: two lines of the fix, not three."""
    _fix_owns_and_pr_adds(scratch, [5, 6], [5, 6])
    code, out = run(capsys)
    assert (code, out) == (0, ["fix notice: none"])


def test_an_insertion_after_the_last_line_still_counts_that_line(scratch: Scratch, capsys) -> None:
    """The fix wrote old lines 5, 6 and 12 of 12; adds after 5 and 12 blame 5-6 and 12-13, which git cuts at line 12."""
    _fix_owns_and_pr_adds(scratch, [5, 6, 12], [5, 12])
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")
    assert "rewrites 3 lines" in out[1]


@pytest.mark.parametrize(("code_lines", "first"), [(2, "fix notice: none"), (3, "fix notice: 1")])
def test_blank_and_comment_only_lines_are_not_counted(scratch: Scratch, capsys, code_lines: int, first: str) -> None:
    """The fix wrote a block of 3 or 2 code lines, a blank line and a comment; the PR rewrites the whole block."""
    old = base_lines()
    scratch.commit("chore: init", date(2026, 10, 1), {PATH: text(old)})
    block = ["", "# a note"] + [f"c{i} = {i}" for i in range(code_lines)]
    fixed = old[:2] + block + old[2:]
    scratch.commit(EARLIER_FIX, HEAD_DAY - timedelta(days=1), {PATH: text(fixed)})
    scratch.to_pr_branch()
    scratch.commit(PR_FIX, HEAD_DAY, {PATH: text(old[:2] + ["z = 0"] + old[2:])})
    code, out = run(capsys)
    assert (code, out[0]) == (0, first)
    if first == "fix notice: 1":
        assert "rewrites 3 lines" in out[1]


def test_a_whitespace_only_earlier_change_does_not_take_the_blame(scratch: Scratch, capsys) -> None:
    old = base_lines()
    scratch.commit("feat: init (#1)", date(2026, 10, 1), {PATH: text(old)})
    spaced = old[:]
    spaced[2:7] = [line.replace(" = ", "  =  ") for line in old[2:7]]
    scratch.commit(EARLIER_FIX, HEAD_DAY - timedelta(days=1), {PATH: text(spaced)})
    scratch.to_pr_branch()
    new = spaced[:]
    new[2:7] = [f"z{i} = {i}" for i in range(5)]
    scratch.commit(PR_FIX, HEAD_DAY, {PATH: text(new)})
    code, out = run(capsys)
    assert (code, out) == (0, ["fix notice: none"])


@pytest.mark.parametrize("name", ["dokimi/scripts/mod.py", "dokimi/dokimi/data.txt", "dokimi/tests/test_mod.py"])
def test_only_python_files_of_the_package_are_read(scratch: Scratch, capsys, name: str) -> None:
    history(scratch, path=name)
    code, out = run(capsys)
    assert (code, out) == (0, ["fix notice: none"])


@pytest.mark.parametrize("config", [
    ("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("color.ui", "always"), ("color.diff", "always"),
    ("diff.renames", "false"), ("diff.relative", "true"), ("diff.algorithm", "patience"),
    ("diff.interHunkContext", "5"), ("diff.external", "true"), ("log.showSignature", "true"),
    ("diff.x.textconv", "tail -n +2"), ("blame.ignoreRevsFile", "ignore-revs"),
], ids=lambda c: c[0])
def test_the_users_git_configuration_does_not_change_the_notice(scratch: Scratch, capsys, config: tuple[str, str]) -> None:
    """The script parses git's output: a setting that changes the diff, blame or log format must not hide the notice."""
    history(scratch)
    (scratch.path / ".gitattributes").write_text("*.py diff=x\n", encoding="utf-8")
    (scratch.path / "ignore-revs").write_text(fn._git("rev-parse", "main").strip() + "\n", encoding="utf-8")
    scratch.git("config", *config)
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")


def _rev(s: Scratch, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=s.path, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _same_tree_other_subject(s: Scratch, rev: str, subject: str) -> str:
    parents = _rev(s, "rev-list", "--parents", "-n1", rev).split()[1:]
    cmd = ["commit-tree", _rev(s, "rev-parse", f"{rev}^{{tree}}"), "-m", subject]
    for parent in parents:
        cmd += ["-p", parent]
    return _rev(s, *cmd)


@pytest.mark.parametrize(("earlier", "replacement", "first"), [
    (EARLIER_FIX, "chore: not a fix (#1)", "fix notice: 1"),
    ("chore: tidy (#1234)", "fix(x): a fix (#9)", "fix notice: none"),
], ids=["a-fix-replaced-by-a-non-fix", "a-non-fix-replaced-by-a-fix"])
def test_a_replace_ref_does_not_change_the_notice(scratch: Scratch, capsys, earlier, replacement, first) -> None:
    """A contributor's local replace ref must not make the local run disagree with CI, which has none."""
    history(scratch, earlier=earlier)
    sha = _rev(scratch, "rev-parse", "main")
    scratch.git("replace", sha, _same_tree_other_subject(scratch, sha, replacement))
    code, out = run(capsys)
    assert (code, out[0]) == (0, first)


def test_a_graft_does_not_change_the_notice(scratch: Scratch, capsys) -> None:
    history(scratch)
    scratch.git("replace", "--graft", _rev(scratch, "rev-parse", "pr"), _rev(scratch, "rev-list", "--max-parents=0", "main"))
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")


def test_a_package_path_with_a_non_ascii_character_is_read(scratch: Scratch, capsys) -> None:
    history(scratch, path="dokimi/dokimi/größe.py")
    scratch.git("config", "core.quotePath", "true")
    code, out = run(capsys)
    assert (code, out[0]) == (0, "fix notice: 1")


def test_an_unknown_base_exits_2_with_one_line(scratch: Scratch, capsys) -> None:
    history(scratch)
    assert fn.main(["--base", "nowhere", "--head", "pr"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.strip().splitlines()) == 1


def test_under_github_actions_the_notice_is_an_annotation_and_a_step_summary(scratch: Scratch, capsys, monkeypatch, tmp_path) -> None:
    history(scratch)
    summary = tmp_path.parent / f"{tmp_path.name}-summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    code, out = run(capsys)
    assert code == 0
    assert out[2] == f"::notice title=Fix notice::{out[1]}"
    assert out[1] in summary.read_text(encoding="utf-8")


def test_outside_github_actions_there_is_no_annotation(scratch: Scratch, capsys) -> None:
    history(scratch)
    _, out = run(capsys)
    assert len(out) == 2
