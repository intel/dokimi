# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2217: a glob claim records the files it matched (``matches``); with ``--baseline`` one that has none of them left is a new failure.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the ``matches`` sentences).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from dokimi.repos.l0.config import apply_baseline
from repo_eval_fixture import cli_parser

MANIFEST = "schema: repo_manifest.v1\nid: globs\nsource: {url: https://github.com/example/globs}\nguidance:\n  globs: ['**/AGENTS.md']\n"
KERNELS = {"b/AGENTS.md": "- Kernels are in `kern_*.hpp`.\n", "a/kern_1.hpp": "", "b/src/kern_2.hpp": ""}
FLOW = {".github/workflows/ci.yml": "on:\n  push:\n    branches: ['release/**']\njobs: {}\n"}


class Repo:
    """A tree scanned step by step, each scan with the report of the one before as its baseline."""

    def __init__(self, root: Path, capsys, files: dict[str, str]) -> None:
        self.root, self.capsys, self.n = root / "r", capsys, 0
        self.add({".github/dokimi/repo.yaml": MANIFEST, **files})
        self.data = self.scan()[1]

    def add(self, files: dict[str, str]) -> None:
        for rel, text in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text, encoding="utf-8")

    def scan(self) -> tuple[int, dict]:
        base = ["--fail-on", "fail", "--baseline", str(self.root.parent / f"{self.n}.json")] if self.n else []
        self.n += 1
        args = cli_parser().parse_args(["repo", "scan", str(self.root), "--manifest", str(self.root / ".github/dokimi/repo.yaml"),
                                        *base, "--out", str(self.root.parent / f"{self.n}.json"), "--json"])
        code = 0
        try:
            args.func(args)
        except SystemExit as exc:
            code = int(exc.code or 0)
        self.data = json.loads(self.capsys.readouterr().out)["data"]
        return code, self.data

    def change(self, gone: list[str], new: tuple[str, ...] | list[str] = ()) -> tuple[int, dict]:
        for rel in gone:
            (self.root / rel).unlink()
        self.add(dict.fromkeys(new, ""))
        return self.scan()

    def claim(self, text: str = "kern_*.hpp") -> dict:
        return next(c for c in self.data["claims"] if c["claim"] == text)


def test_a_bare_glob_whose_nearest_file_was_deleted_is_a_new_failure_though_another_file_matches(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, KERNELS)
    assert (repo.claim()["status"], repo.claim().get("matches")) == ("ok_basename", ["b/src/kern_2.hpp"])
    code, data = repo.change(["b/src/kern_2.hpp"])
    claim = repo.claim()
    assert code == 1 and (data["baseline"]["new"], data["baseline"]["known"]) == (1, 0)
    assert (claim["status"], claim.get("matches"), "match" in claim) == ("fail_regressed", ["b/src/kern_2.hpp"], False)
    assert claim["why"] == ("resolved at the baseline to b/src/kern_2.hpp, which the tree no longer holds; resolves now to a/kern_1.hpp; "
                            "bare glob; 1 match(es) in 1 directory, e.g. a/kern_1.hpp")
    assert (data["counts"]["ok"], data["counts"]["fail"], "basename" in data["counts"]) == (0, 1, False)


def test_one_of_equally_near_files_left_is_enough_and_none_left_is_not(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {**KERNELS, "AGENTS.md": "Kernels are in `kern_*.hpp`.\n", "b/AGENTS.md": "x\n"})
    first = repo.claim().get("matches")
    assert first == ["a/kern_1.hpp", "b/src/kern_2.hpp"]
    assert repo.change(["b/src/kern_2.hpp"])[0] == 0 and repo.claim()["status"] == "ok_basename"
    repo.n = 1  # the first report again
    code, _ = repo.change(["a/kern_1.hpp"], ["c/kern_3.hpp"])
    assert code == 1 and repo.claim()["why"].startswith("resolved at the baseline to a/kern_1.hpp, b/src/kern_2.hpp, which the tree no longer holds; resolves now to c/kern_3.hpp; ")


@pytest.mark.parametrize(("text", "claim", "files", "want"), [
    ("See `src/k*.hpp`.\n", "src/k*.hpp", ["src/k1.hpp", "src/k2.hpp", "z/src/k3.hpp"], ["src/k1.hpp", "src/k2.hpp"]),
    ("```bash\npython src/k?_*.py\n```\n", "src/k?_*.py", ["src/k1_a.py", "src/k12_a.py", "src/k/_a.py"], ["src/k1_a.py"]),
    ("- `c/` has `src/k*.hpp`\n", "src/k*.hpp", ["a/src/k1.hpp", "c/src/k2.hpp", "c/src/k3.hpp"], ["c/src/k2.hpp", "c/src/k3.hpp"]),
    ("- `mkl/`\n  - `k*.hpp`\n", "k*.hpp", ["a/k0.hpp", "mkl/k1.hpp", "mkl/k2.hpp"], ["mkl/k1.hpp", "mkl/k2.hpp"]),
    ("See `src/m*/`.\n", "src/m*/", ["src/m1/x", "src/m2"], ["src/m1"]),
    ("```bash\npython src/k*.py\n```\n", "src/k*.py", ["src/k1.py", "src/k2.py"], ["src/k1.py", "src/k2.py"]),
    ("```bash\npytest tests/test_*.py\n```\n", "tests/test_*.py", ["tests/test_a.py"], ["tests/test_a.py"]),
    ("See `./.*`.\n", "./.*", [".x"], [".github", ".github/dokimi", ".github/dokimi/repo.yaml", ".x"]),
    ("```bash\npytest tests/test_<name>.py\n```\n", "tests/test_*.py", ["tests/test_a.py"], None),
    ("See `src/<name>.hpp`.\n", "src/<name>.hpp", ["src/k1.hpp"], None),
    ("See `src/k*.{hpp,cpp}`.\n", "src/k*.{hpp,cpp}", ["src/k1.hpp", "src/k1.cpp"], None),
    ("See `src/k1.hpp`.\n", "src/k1.hpp", ["src/k1.hpp"], None),
], ids=["ok", "question-mark", "ok-suffix-nearest", "under-a-directory-item", "directories", "script", "pytest", "not-the-root-itself", "pytest-placeholder", "placeholder", "brace", "no-glob"])
def test_a_glob_claim_records_what_it_matched(tmp_path, capsys, text, claim, files, want):
    repo = Repo(tmp_path, capsys, {"AGENTS.md": text, "conftest.py": "", **dict.fromkeys(files, "")})
    found = repo.claim(claim)
    assert found["status"].startswith("ok") and found.get("matches") == want


@pytest.mark.parametrize(("text", "claim"), [("See `owner/k*.hpp`.\n", "owner/k*.hpp"), ("- `owner/`\n  - `k*.hpp`\n", "k*.hpp")], ids=["path", "item"])
def test_a_glob_through_a_link_records_its_files_below_the_link_which_holds_them(tmp_path, capsys, text, claim):
    (tmp_path / "r").mkdir()
    (tmp_path / "r/owner").symlink_to("src")
    repo = Repo(tmp_path, capsys, {"AGENTS.md": text, "src/k1.hpp": "", "src/k2.hpp": ""})
    assert repo.claim(claim).get("matches") == ["owner/k1.hpp", "owner/k2.hpp"]
    assert repo.change(["src/k1.hpp", "src/k2.hpp"], ["src/k3.hpp"])[0] == 0  # as for the `match` of a path below a link


@pytest.mark.parametrize(("count", "code"), [(20, 1), (21, 0)])
def test_a_glob_that_matched_more_than_20_files_records_none_and_is_not_turned(tmp_path, capsys, count, code):
    files = [f"b/kern_{i:02}.hpp" for i in range(count)]
    repo = Repo(tmp_path, capsys, {**KERNELS, "b/src/kern_2.hpp": "", "b/AGENTS.md": "See `b/kern_*.hpp`.\n", **dict.fromkeys(files, "")})
    assert repo.claim("b/kern_*.hpp").get("matches") == (files if count == 20 else None)
    assert repo.change(files, ["b/kern_new.hpp"])[0] == code


def test_a_glob_that_matches_more_than_20_other_files_now_is_turned_naming_the_one_in_its_reason(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {"AGENTS.md": "See `src/*.hpp`.\n", **dict.fromkeys([f"src/a{i}.hpp" for i in range(4)], "")})
    code, _ = repo.change([f"src/a{i}.hpp" for i in range(4)], [f"src/b{i:02}.hpp" for i in range(21)])
    assert code == 1 and repo.claim("src/*.hpp")["why"].startswith("resolved at the baseline to src/a0.hpp and 3 more, which the tree no longer holds; resolves now to src/b00.hpp; ")


def test_a_failed_glob_stays_known_until_one_of_its_files_returns(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, KERNELS)
    repo.change(["b/src/kern_2.hpp"])
    code, data = repo.change([], ["b/src/kern_9.hpp"])
    assert code == 0 and (repo.claim()["status"], repo.claim().get("matches"), data["baseline"]["known"]) == ("fail_regressed", ["b/src/kern_2.hpp"], 1)
    code, data = repo.change([], ["b/src/kern_2.hpp"])
    assert code == 0 and (repo.claim()["status"], data["baseline"]["fixed"]) == ("ok_basename", 1)


def test_a_glob_that_matches_nothing_keeps_its_files_so_an_unrelated_match_does_not_fix_it(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {"b/AGENTS.md": "See `kern_*.hpp`.\n", "b/src/kern_2.hpp": ""})
    code, _ = repo.change(["b/src/kern_2.hpp"])
    assert code == 1 and repo.claim()["why"].startswith("resolved at the baseline (bare glob; ")
    code, data = repo.change([], ["a/kern_1.hpp"])
    assert code == 0 and (repo.claim()["status"], repo.claim().get("matches")) == ("fail_regressed", ["b/src/kern_2.hpp"])
    assert (data["baseline"]["known"], data["baseline"]["fixed"]) == (1, 0)


def test_a_failed_glob_that_then_fails_on_its_own_keeps_its_files(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {"b/AGENTS.md": "See `src/kern_*.hpp`.\n", "b/src/keep.txt": "", "b/src/kern_2.hpp": ""})
    repo.change(["b/src/kern_2.hpp"], ["src/kern_1.hpp"])
    code, _ = repo.change(["src/kern_1.hpp"])
    claim = repo.claim("src/kern_*.hpp")
    assert code == 0 and (claim["status"], claim.get("matches")) == ("fail_regressed", ["b/src/kern_2.hpp"])
    assert claim["why"].startswith("fails, as at the baseline, where it had stopped resolving b/src/kern_2.hpp; b/src/ exists but nothing in it matches kern_*.hpp")
    code, data = repo.change([], ["src/kern_1.hpp"])
    assert code == 0 and repo.claim("src/kern_*.hpp")["status"] == "fail_regressed" and data["baseline"]["fixed"] == 0


def test_an_ignore_entry_covers_a_glob_the_baseline_would_turn(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {**KERNELS, ".github/dokimi/scan.toml": '[[ignore]]\npattern = "kern_*"\nreason = "moved often"\n'})
    code, data = repo.change(["b/src/kern_2.hpp"])
    assert code == 0 and repo.claim()["status"] == "unresolved_ignored" and data["scan_config"]["ignore"][0]["hits"] == 1
    assert "was: resolved at the baseline to b/src/kern_2.hpp, which the tree no longer holds; resolves now to a/kern_1.hpp; " in repo.claim()["why"]


@pytest.mark.parametrize(("config", "gone", "code"), [
    ('[tool.towncrier]\ndirectory = "changelog.d"\n', ["changelog.d/1.fixed.md"], 0),
    ("", ["changelog.d/1.fixed.md"], 1),
    ('[tool.towncrier]\ndirectory = "changelog.d"\n', ["changelog.d/1.fixed.md", "changelog.d/sub/x.md"], 1),
], ids=["fragments", "no-fragment-directory", "another-file-too"])
def test_the_fragments_a_release_deletes_do_not_fail_their_glob(tmp_path, capsys, config, gone, code):
    repo = Repo(tmp_path, capsys, {"AGENTS.md": "See `changelog.d/*.md`.\n", "pyproject.toml": config, **dict.fromkeys(gone, "")})
    assert repo.claim("changelog.d/*.md").get("matches") == gone
    assert repo.change(gone, ["changelog.d/2.added.md"])[0] == code


@pytest.mark.parametrize(("text", "claim", "files", "gone", "new", "code"), [
    ("See `kern_*.hpp`.\n", "kern_*.hpp", ["a/kern_1.hpp"], "a/kern_1.hpp", "z/kern_1.hpp", 0),
    ("See `kern_*.hpp`.\n", "kern_*.hpp", ["a/kern_1.hpp"], "a/kern_1.hpp", "z/kern_2.hpp", 1),
    ("See `src/k*.hpp`.\n", "src/k*.hpp", ["a/src/k1.hpp"], "a/src/k1.hpp", "z/src/k1.hpp", 0),
    ("- `z/` has `kern_*.hpp`\n", "kern_*.hpp", ["a/kern_1.hpp", "z/kern_1.hpp"], "z/kern_1.hpp", "z/keep", 1),
], ids=["bare-moved", "bare-replaced", "suffix-moved", "one-of-two-of-the-name"])
def test_a_single_guessed_match_that_moved_under_its_name_is_the_same_file(tmp_path, capsys, text, claim, files, gone, new, code):
    repo = Repo(tmp_path, capsys, {"AGENTS.md": text, **dict.fromkeys(files, "")})
    assert repo.claim(claim).get("matches") == [gone]
    assert repo.change([gone], [new])[0] == code


@pytest.mark.parametrize(("claim", "gone", "new", "added", "code"), [
    ("kern_*.hpp", "a/kern_1.hpp", "z/kern_1.hpp", "b/kern_", 0),
    ("kern_*.hpp", "a/kern_1.hpp", "z/kern_z.hpp", "b/kern_", 1),
    ("src/k*.hpp", "a/src/k1.hpp", "z/src/k1.hpp", "b/src/k_", 0),
], ids=["bare-moved", "bare-replaced", "suffix-moved"])
def test_a_single_guessed_match_is_looked_for_among_more_than_20_matches_now(tmp_path, capsys, claim, gone, new, added, code):
    repo = Repo(tmp_path, capsys, {"AGENTS.md": f"See `{claim}`.\n", gone: ""})
    assert repo.change([gone], [new, *[f"{added}{i:02}.hpp" for i in range(21)]])[0] == code
    found = repo.claim(claim)  # past the cap the report lists none; a failed claim keeps the baseline's
    assert (found["status"] == "fail_regressed", found.get("matches")) == (bool(code), [gone] if code else None)


@pytest.mark.parametrize("nearer", [1, 21])
@pytest.mark.parametrize(("claim", "gone", "new", "added", "code"), [
    ("kern_*.hpp", "a/kern_1.hpp", "z/kern_1.hpp", "b/src/kern_x", 0),
    ("kern_*.hpp", "a/kern_1.hpp", "z/kern_z.hpp", "b/src/kern_x", 1),
    ("src/k*.hpp", "a/src/k1.hpp", "z/src/k1.hpp", "b/y/src/k_", 0),
], ids=["bare-moved", "bare-replaced", "suffix-moved"])
def test_a_moved_guess_is_found_though_nearer_files_of_other_names_match_now(tmp_path, capsys, claim, gone, new, added, code, nearer):
    repo = Repo(tmp_path, capsys, {"b/AGENTS.md": f"See `{claim}`.\n", gone: ""})
    closer = [f"{added}{i:02}.hpp" for i in range(nearer)]
    assert repo.change([gone], [new, *closer])[0] == code
    found = repo.claim(claim)  # the report lists only the nearest group; a failed claim keeps the baseline's
    listed = [gone] if code else closer if nearer == 1 else None
    assert (found["status"] == "fail_regressed", found.get("matches")) == (bool(code), listed)


@pytest.mark.parametrize(("agents", "claim", "gone", "new", "closer"), [
    ("See `kern_*.hpp`.\n", "kern_*.hpp", "a/kern_1.hpp", "z/kern_1.hpp", "b/kern_9.hpp"),
    ("See `src/k*.hpp`.\n", "src/k*.hpp", "a/src/k1.hpp", "z/src/k1.hpp", "b/src/k9.hpp"),
    ("See `src/k*.hpp`.\n", "src/k*.hpp", "a/src/k1.hpp", "src/k1.hpp", "b/src/k9.hpp"),
    ("See `src/m*/`.\n", "src/m*/", "a/src/m1/x", "z/src/m1/x", "b/src/m9/x"),
    ("- `mkl/`\n  - `kern_*.hpp`\n", "kern_*.hpp", "a/kern_1.hpp", "z/kern_1.hpp", "mkl/kern_9.hpp"),
], ids=["bare", "suffix", "suffix-moved-to-the-root", "directory", "under-a-directory-item"])
def test_a_moved_guess_is_found_though_the_glob_now_matches_in_a_directory_it_reads_first(tmp_path, capsys, agents, claim, gone, new, closer):
    repo = Repo(tmp_path, capsys, {"b/AGENTS.md": agents, gone: ""})
    assert repo.claim(claim)["status"] in ("ok_basename", "ok_suffix")
    assert repo.change([gone], [new, closer])[0] == 0
    assert repo.claim(claim)["status"] == "ok"


@pytest.mark.parametrize(("claim", "gone", "new", "closer"), [
    ("m*/", "a/m1/x", "z/m1", "b/m9/x"),
    ("src/m*/", "a/src/m1/x", "z/src/m1", "b/src/m9/x"),
], ids=["bare", "suffix"])
def test_a_directory_glob_is_not_satisfied_by_a_file_named_like_the_gone_directory(tmp_path, capsys, claim, gone, new, closer):
    repo = Repo(tmp_path, capsys, {"b/AGENTS.md": f"See `{claim}`.\n", gone: ""})
    assert repo.change([gone], [new, closer])[0] == 1
    assert repo.claim(claim)["status"] == "fail_regressed"


@pytest.mark.parametrize(("claim", "gone", "now", "link", "code"), [
    ("m*/", "a/m1", "b/m9/x", "", 1),
    ("src/m*/", "a/src/m1", "b/src/m9/x", "", 1),
    ("a/m*/", "a/m1", "b/a/m9/x", "", 1),
    ("m1/", "a/m1", "c/m1/x", "", 1),
    ("m*/", "a/m1", "b/m9/x", "../f", 1),
    ("a/m*/", "a/m1", "b/a/m9/x", "../d", 0),
    ("m1/", "a/m1", "c/m1/x", "../d", 0),
    ("owner/m*/", "src/m1", "b/owner/m9/x", "", 1),
], ids=["bare", "suffix", "ok", "name", "link-to-a-file", "link-to-a-directory", "name-link-to-a-directory", "below-a-link"])
def test_a_matched_directory_is_held_only_by_a_directory_or_a_link_to_one(tmp_path, capsys, claim, gone, now, link, code):
    (tmp_path / "r").mkdir()
    (tmp_path / "r/owner").symlink_to("src")
    there = {"m1/": {now: ""}}.get(claim, {})  # the name has a second directory from the start, so it is a guess with two
    repo = Repo(tmp_path, capsys, {"b/AGENTS.md": f"See `{claim}`.\n", f"{gone}/x": "", "f": "", "d/x": "", **there})
    shutil.rmtree(repo.root / gone)
    if link:
        (repo.root / gone).symlink_to(link)
    assert repo.change([], [now] if link else [gone, now])[0] == code
    assert (repo.claim(claim)["status"] == "fail_regressed") == bool(code)


def test_without_a_directory_test_only_a_directory_of_the_listed_files_holds_a_directory_claim():
    claim = {"file": "AGENTS.md", "line": 1, "kind": "path", "claim": "m*/", "status": "ok", "why": "glob m* -> e.g. a/m1", "source": "framework"}
    for files, new in ((["a/m1", "a/m9/x"], 1), (["a/m1/x", "a/m9/x"], 0)):
        payload = {"claims": [{**claim, "matches": ["a/m9"]}], "counts": {"ok": 1, "fail": 0}}
        assert apply_baseline(payload, {"claims": [{**claim, "matches": ["a/m1"]}]}, "base.json", files=files)["new"] == new


def test_a_suffix_glob_whose_nearest_file_was_deleted_fails_though_a_farther_match_has_its_name(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {"b/AGENTS.md": "See `src/k*.hpp`.\n", "a/x/src/k.hpp": "", "b/y/src/k.hpp": ""})
    assert repo.claim("src/k*.hpp").get("matches") == ["b/y/src/k.hpp"]
    code, data = repo.change(["b/y/src/k.hpp"])
    claim = repo.claim("src/k*.hpp")
    assert code == 1 and data["baseline"]["new"] == 1 and (claim["status"], claim.get("matches")) == ("fail_regressed", ["b/y/src/k.hpp"])
    assert claim["why"] == ("resolved at the baseline to b/y/src/k.hpp, which the tree no longer holds; resolves now to a/x/src/k.hpp; "
                            "below a directory the text does not name; 1 match(es), e.g. a/x/src/k.hpp")


def test_an_ok_glob_names_its_directory_so_a_file_of_the_same_name_elsewhere_is_another(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {"sub/AGENTS.md": "See `docs/*.md`.\n", "sub/docs/a.md": "", "docs/a.md": ""})
    assert repo.claim("docs/*.md").get("matches") == ["sub/docs/a.md"]
    assert repo.change(["sub/docs/a.md"])[0] == 1


def test_a_glob_read_as_a_branch_records_no_file_and_is_not_turned_when_it_becomes_one(tmp_path, capsys):
    repo = Repo(tmp_path, capsys, {"AGENTS.md": "See `release/*`.\n", "docs/release/n.txt": ""})
    assert repo.claim("release/*").get("matches") == ["docs/release/n.txt"]
    repo.add(FLOW)
    assert repo.change(["docs/release/n.txt"], ["docs/release/m.txt"])[0] == 0
    assert repo.claim("release/*")["why"].startswith("branch filter of on.push") and "matches" not in repo.claim("release/*")


def test_two_mentions_of_a_glob_are_paired_by_their_place(tmp_path, capsys):
    text = "- `left/`\n  - `k*.hpp`\n- `right/`\n  - `k*.hpp`\n"
    repo = Repo(tmp_path, capsys, {"AGENTS.md": text, "left/k1.hpp": "", "right/k2.hpp": ""})
    code, data = repo.change(["right/k2.hpp"], ["right/k3.hpp"])
    assert code == 1 and [(c["status"], c.get("matches")) for c in data["claims"] if c["claim"] == "k*.hpp"] == [("ok", ["left/k1.hpp"]), ("fail_regressed", ["right/k2.hpp"])]


def test_a_second_mention_that_starts_to_fail_is_not_hidden_by_the_known_failure_of_the_first(tmp_path, capsys):
    text = "- `left/`\n  - `k*.hpp`\n- `right/`\n  - `k*.hpp`\n"
    repo = Repo(tmp_path, capsys, {"AGENTS.md": text, "left/k1.hpp": "", "right/k2.hpp": "", "right/keep": ""})
    assert repo.change(["left/k1.hpp"], ["left/k9.hpp"])[0] == 1
    code, data = repo.change(["right/k2.hpp"])
    assert code == 1 and [data["baseline"][k] for k in ("known", "new", "fixed")] == [1, 1, 0]


@pytest.mark.parametrize("matches", [{}, {"matches": None}, {"matches": "gone"}, {"matches": []}], ids=["absent", "null", "a-string", "empty"])
def test_a_baseline_that_lists_no_files_for_a_glob_turns_nothing(matches):
    claim = {"file": "AGENTS.md", "line": 1, "kind": "path", "claim": "src/*.hpp", "status": "ok", "why": "glob src/*.hpp -> e.g. src/a.hpp", "source": "framework"}
    payload = {"claims": [{**claim, "matches": ["src/a.hpp"]}]}
    assert apply_baseline(payload, {"claims": [{**claim, **matches}]}, "base.json", files=["src/a.hpp"])["new"] == 0
    assert payload["claims"][0]["status"] == "ok"


def test_a_suffix_glob_of_a_baseline_older_than_its_count_is_not_turned():
    claim = {"file": "b/AGENTS.md", "line": 1, "kind": "path", "claim": "src/k*.hpp", "status": "ok_suffix", "source": "framework"}
    payload = {"claims": [{**claim, "why": "below a directory the text does not name; 1 match(es), e.g. a/x/src/k.hpp", "matches": ["a/x/src/k.hpp"]}]}
    old = {**claim, "why": "below a directory the text does not name; e.g. b/y/src/k.hpp"}
    assert apply_baseline(payload, {"claims": [old]}, "base.json", files=["a/x/src/k.hpp"])["new"] == 0
    assert payload["claims"][0]["status"] == "ok_suffix"
