# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1857, #1729: with ``--baseline``, a claim that resolved at the baseline and is ``unresolved`` now is a new failure.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the ``fail_regressed`` sentence).
"""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.cli import build_parser
from dokimi.repos.l0.config import apply_baseline, new_failures

PUBLISH = {
    "scripts/build_locally.py": "x = 1\n",
    ".github/scripts/publish.sh": "echo hi\n",
    "AGENTS.md": "- Build with `python scripts/build_locally.py`.\n- Publishing goes through `.github/scripts/publish.sh`.\n",
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _statuses(data: dict) -> dict[str, str]:
    return {c["claim"]: c["status"] for c in data["claims"]}


def _base(capsys, root: Path, out: Path, *extra: str) -> dict:
    return _scan(capsys, str(root), "--out", str(out), *extra)[1]


def test_a_path_under_a_renamed_directory_is_a_new_failure_with_a_baseline(tmp_path, capsys):
    root = _write(tmp_path / "r", PUBLISH)
    base = tmp_path / "base.json"
    assert set(_statuses(_base(capsys, root, base)).values()) == {"ok"}
    (root / "scripts").rename(root / "tools")
    (root / ".github" / "scripts").rename(root / ".github" / "tools")
    code, data = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(base))
    assert code == 1
    assert _statuses(data) == {"scripts/build_locally.py": "fail_regressed", ".github/scripts/publish.sh": "fail_regressed"}
    assert data["baseline"]["new"] == 2 and data["baseline"]["known"] == 0
    assert data["counts"]["fail"] == 2 and data["counts"]["unresolved"] == 0
    assert sum(k["fail"] for k in data["by_kind"].values()) == 2 and data["by_file"]["AGENTS.md"]["fail"] == 2
    assert data["by_source"]["framework"]["fail"] == 2
    assert all(c["baselined"] is False and "resolved at the baseline" in c["why"] for c in data["claims"])


def test_without_a_baseline_the_same_rename_stays_unresolved_and_exits_0(tmp_path, capsys):
    root = _write(tmp_path / "r", PUBLISH)
    (root / "scripts").rename(root / "tools")
    (root / ".github" / "scripts").rename(root / ".github" / "tools")
    code, data = _scan(capsys, str(root), "--fail-on", "fail")
    assert code == 0 and set(_statuses(data).values()) == {"unresolved"} and data["counts"]["fail"] == 0


def test_a_claim_unresolved_at_both_scans_is_no_failure(tmp_path, capsys):
    root = _write(tmp_path / "r", {"AGENTS.md": "Output goes to `out/report.txt`.\n", "a.py": "x = 1\n"})
    base = tmp_path / "base.json"
    assert _statuses(_base(capsys, root, base)) == {"out/report.txt": "unresolved"}
    code, data = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and _statuses(data) == {"out/report.txt": "unresolved"} and data["baseline"]["new"] == 0


def test_a_gitignored_claim_settled_by_the_repository_keeps_its_status(tmp_path, capsys):
    files = {"AGENTS.md": "Output goes to `data/x.txt`.\n", "data/x.txt": "1\n", ".dokimi/scan.toml": 'gitignored = "ignore"\n'}
    root = _write(tmp_path / "r", files)
    base = tmp_path / "base.json"
    assert _statuses(_base(capsys, root, base)) == {"data/x.txt": "ok"}
    (root / "data" / "x.txt").unlink()
    _write(root, {".gitignore": "data/\n"})
    code, data = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(base))
    assert _statuses(data) == {"data/x.txt": "unresolved_ignored"} and code == 0 and data["baseline"]["new"] == 0


def test_a_deleted_file_a_gitignore_rule_now_lists_stays_unresolved_with_a_baseline(tmp_path, capsys):
    root = _write(tmp_path / "r", {"AGENTS.md": "Output goes to `data/x.txt`.\n", "data/x.txt": "1\n"})
    base = tmp_path / "base.json"
    assert _statuses(_base(capsys, root, base)) == {"data/x.txt": "ok"}
    (root / "data" / "x.txt").unlink()
    _write(root, {".gitignore": "data/\n"})
    code, data = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(base))
    assert _statuses(data) == {"data/x.txt": "unresolved"} and code == 0 and data["baseline"]["new"] == 0
    assert data["claims"][0]["gitignore"]


def _claim(status: str, claim: str = "a/b.py", why: str = "w", **extra) -> dict:
    return {"file": "AGENTS.md", "line": 1, "kind": "path", "claim": claim, "status": status, "why": why,
            "source": "framework", **extra}


def _payload(*claims: dict) -> dict:
    zero = {"ok": 0, "unresolved": 0, "fail": 0}
    counts = {**zero, "unresolved": len(claims), "total": len(claims)}
    return {"claims": list(claims), "counts": dict(counts), "by_source": {"framework": dict(counts), "repository": None},
            "by_kind": {"path": dict(counts)}, "by_file": {"AGENTS.md": dict(counts)}}


def test_the_why_names_the_baseline_reason_and_the_counts_follow_the_claims():
    payload = _payload(_claim("unresolved", why="tried a/b.py"))
    block = apply_baseline(payload, {"claims": [_claim("ok_suffix", why="found as x/a/b.py")]}, "base.json")
    claim = payload["claims"][0]
    assert claim["status"] == "fail_regressed" and claim["baselined"] is False
    assert claim["why"] == "resolved at the baseline (found as x/a/b.py), resolves nowhere now; tried a/b.py"
    assert {"source": "base.json", "known": 0, "new": 1, "fixed": 0}.items() <= block.items() and new_failures(payload) == 1
    for table in (payload["counts"], payload["by_source"]["framework"], payload["by_kind"]["path"], payload["by_file"]["AGENTS.md"]):
        assert (table["unresolved"], table["fail"]) == (0, 1)


def test_a_claim_with_no_kind_or_a_list_kind_moves_in_the_group_the_report_filed_it_under():
    for kind, group in ((None, "unknown"), (["path"], "['path']")):
        gone, had = _claim("unresolved"), _claim("ok")
        gone["kind"] = had["kind"] = kind
        payload = _payload(gone)
        payload["by_kind"] = {group: {"ok": 0, "unresolved": 1, "fail": 0}}
        apply_baseline(payload, {"claims": [had]}, "base.json")
        assert payload["by_kind"][group] == {"ok": 0, "unresolved": 0, "fail": 1}


def test_identical_reports_with_one_resolved_and_one_unresolved_duplicate_fail_nothing():
    claims = [_claim("ok"), _claim("unresolved")]
    payload = _payload(*[dict(c) for c in claims])
    block = apply_baseline(payload, {"claims": [dict(c) for c in claims]}, "base.json")
    assert [c["status"] for c in payload["claims"]] == ["ok", "unresolved"]
    assert {"source": "base.json", "known": 0, "new": 0, "fixed": 0}.items() <= block.items() and new_failures(payload) == 0


def test_a_duplicate_that_resolved_at_the_baseline_and_is_unresolved_now_beside_one_that_still_resolves_is_not_new():
    payload = _payload(_claim("ok"), _claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("ok")]}, "base.json")
    assert [c["status"] for c in payload["claims"]] == ["ok", "unresolved"] and block["new"] == 0


def test_an_occurrence_unresolved_at_the_baseline_is_matched_before_one_the_baseline_resolved_turns():
    payload = _payload(_claim("unresolved"), _claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("unresolved"), _claim("ok")]}, "base.json")
    assert [c["status"] for c in payload["claims"]] == ["unresolved", "fail_regressed"] and block["new"] == 1


def test_two_occurrences_unresolved_at_the_baseline_cover_two_head_claims_and_the_third_turns():
    payload = _payload(_claim("unresolved"), _claim("unresolved"), _claim("unresolved"))
    old = {"claims": [_claim("unresolved"), _claim("unresolved"), _claim("ok")]}
    block = apply_baseline(payload, old, "base.json")
    assert [c["status"] for c in payload["claims"]] == ["unresolved", "unresolved", "fail_regressed"] and block["new"] == 1


def test_only_a_plain_unresolved_claim_the_baseline_resolved_turns():
    kept = [_claim("unresolved_identifier", "ToyWidget"), _claim("unresolved_ignored", "b.py"),
            _claim("unresolved", "c.py", generated="meson.build:3 (`custom_target` `gen`)"),
            _claim("unresolved", "d.py", dependency={"name": "numpy"}), _claim("unresolved", "e.py"),
            _claim("unresolved", "f.py"), _claim("fail", "g.py"),
            _claim("unresolved", "h.py", gitignore="/h.py (.gitignore:1)")]
    baseline = {"claims": [_claim("ok", "ToyWidget"), _claim("ok", "b.py"), _claim("ok", "c.py"), _claim("ok", "d.py"),
                           _claim("unresolved", "e.py"), _claim("fail", "g.py"), _claim("ok", "h.py")]}
    payload = _payload(*kept)
    block = apply_baseline(payload, baseline, "base.json")
    assert [c["status"] for c in payload["claims"]] == [c["status"] for c in kept]
    assert block["new"] == 0 and block["known"] == 1 and payload["counts"]["fail"] == 0


def test_a_key_the_baseline_resolved_once_turns_one_of_two_claims():
    payload = _payload(_claim("unresolved"), _claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("ok")]}, "base.json")
    assert sorted(c["status"] for c in payload["claims"]) == ["fail_regressed", "unresolved"]
    assert block["new"] == 1 and (payload["counts"]["unresolved"], payload["counts"]["fail"]) == (1, 1)


def test_a_key_the_baseline_resolved_twice_turns_two_of_three_claims():
    payload = {"claims": [_claim("unresolved"), _claim("unresolved"), _claim("unresolved")]}
    block = apply_baseline(payload, {"claims": [_claim("ok"), _claim("ok_basename")]}, "base.json")
    assert sorted(c["status"] for c in payload["claims"]) == ["fail_regressed", "fail_regressed", "unresolved"]
    assert block["new"] == 2 and "counts" not in payload


def test_a_key_the_baseline_holds_as_fail_regressed_once_keeps_one_of_two_claims_known():
    payload = _payload(_claim("unresolved", why="tried a/b.py"), _claim("unresolved", why="tried a/b.py"))
    block = apply_baseline(payload, {"claims": [_claim("fail_regressed")]},"base.json")
    known = [c for c in payload["claims"] if c["status"] == "fail_regressed"]
    assert len(known) == 1 and known[0]["baselined"] is True
    assert known[0]["why"] == "resolves nowhere, as at the baseline, where it had stopped resolving; tried a/b.py"
    assert {"source": "base.json", "known": 1, "new": 0, "fixed": 0}.items() <= block.items() and new_failures(payload) == 0
    assert (payload["counts"]["unresolved"], payload["counts"]["fail"]) == (1, 1)


def test_a_key_the_baseline_holds_as_fail_regressed_twice_keeps_both_claims_known():
    payload = _payload(_claim("unresolved"), _claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("fail_regressed"), _claim("fail_regressed")]}, "base.json")
    assert [(c["status"], c["baselined"]) for c in payload["claims"]] == [("fail_regressed", True)] * 2
    assert {"source": "base.json", "known": 2, "new": 0, "fixed": 0}.items() <= block.items() and new_failures(payload) == 0


def test_one_baseline_failure_covers_one_head_claim_and_fixed_is_never_negative():
    payload = _payload(_claim("fail"), _claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("fail_regressed")]}, "base.json")
    assert [(c["status"], c["baselined"]) for c in payload["claims"][:1]] == [("fail", True)]
    assert payload["claims"][1]["status"] == "unresolved"
    assert {"source": "base.json", "known": 1, "new": 0, "fixed": 0}.items() <= block.items()


def test_a_key_the_baseline_holds_once_as_fail_regressed_and_once_as_fail_keeps_one_of_two_claims_known():
    payload = _payload(_claim("unresolved"), _claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("fail_regressed"), _claim("fail")]}, "base.json")
    assert sorted(c["status"] for c in payload["claims"]) == ["fail_regressed", "unresolved"]
    assert {"source": "base.json", "known": 1, "new": 0, "fixed": 1}.items() <= block.items()


def test_a_claim_unresolved_now_that_the_baseline_failed_plainly_stays_unresolved_and_the_failure_is_fixed():
    payload = _payload(_claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("fail")]}, "base.json")
    assert payload["claims"][0]["status"] == "unresolved"
    assert {"source": "base.json", "known": 0, "new": 0, "fixed": 1}.items() <= block.items()


def test_a_python_fence_checked_at_the_baseline_and_not_type_checked_now_is_no_failure():
    fence = {"kind": "python_fence", "claim": "x: int = 1"}
    payload = _payload(_claim("unresolved", why="unknown: no repository environment (--python-env), not type-checked", **fence))
    block = apply_baseline(payload, {"claims": [_claim("ok", why="mypy: no error", **fence)]}, "base.json")
    assert payload["claims"][0]["status"] == "unresolved" and block["new"] == 0 and new_failures(payload) == 0


def test_an_unchanged_exempt_duplicate_does_not_hide_a_sibling_that_stopped_resolving():
    for exempt in (_claim("unresolved_ignored"), _claim("unresolved", gitignore="/a/b.py (.gitignore:1)")):
        payload = _payload(_claim("unresolved"), dict(exempt))
        block = apply_baseline(payload, {"claims": [_claim("ok"), dict(exempt)]}, "base.json")
        assert [c["status"] for c in payload["claims"]] == ["fail_regressed", exempt["status"]] and block["new"] == 1


def test_a_baseline_with_no_claims_list_turns_nothing():
    payload = {"claims": [_claim("unresolved")]}
    block = apply_baseline(payload, {"claims": None}, "base.json")
    assert payload["claims"][0]["status"] == "unresolved" and block["new"] == 0


def test_a_fail_regressed_claim_is_known_when_its_report_is_the_next_baseline(tmp_path, capsys):
    root = _write(tmp_path / "r", PUBLISH)
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    _base(capsys, root, first)
    (root / "scripts").rename(root / "tools")
    (root / ".github" / "scripts").rename(root / ".github" / "tools")
    assert _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(first), "--out", str(second))[0] == 1
    code, data = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(second))
    assert code == 0 and {"source": str(second), "known": 2, "new": 0, "fixed": 0}.items() <= data["baseline"].items()
    assert set(_statuses(data).values()) == {"fail_regressed"} and data["counts"]["fail"] == 2


BARE = {
    "AGENTS.md": "- CI runs `ci.yml`.\n- The helper lives in `module_x.py`.\n",
    "conda-recipe/AGENTS.md": "- Built by `ci.yml`.\n",
    ".github/workflows/ci.yml": "on: push\n",
    "pkg/module_x.py": "x = 1\n",
}


def _bare_after(tmp_path, capsys, change) -> tuple[int, dict]:
    root = _write(tmp_path / "r", BARE)
    base = tmp_path / "base.json"
    assert set(_statuses(_base(capsys, root, base)).values()) == {"ok_basename"}
    change(root)
    return _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(base))


def _rename(root: Path) -> None:
    (root / ".github" / "workflows" / "ci.yml").rename(root / ".github" / "workflows" / "build.yml")
    (root / "pkg" / "module_x.py").rename(root / "pkg" / "module_y.py")


def _delete(root: Path) -> None:
    (root / ".github" / "workflows" / "ci.yml").unlink()
    (root / "pkg" / "module_x.py").unlink()


def test_a_bare_name_whose_file_was_renamed_is_a_new_failure_with_a_baseline(tmp_path, capsys):
    code, data = _bare_after(tmp_path, capsys, _rename)
    assert code == 1 and set(_statuses(data).values()) == {"fail_regressed"}
    assert data["baseline"]["new"] == 3 and data["counts"]["fail"] == 3 and data["counts"]["unresolved"] == 0
    assert all("resolved at the baseline (bare name; 1 match(es)" in c["why"] for c in data["claims"])


def test_a_bare_name_whose_file_was_deleted_is_a_new_failure_with_a_baseline(tmp_path, capsys):
    code, data = _bare_after(tmp_path, capsys, _delete)
    assert code == 1 and set(_statuses(data).values()) == {"fail_regressed"} and data["baseline"]["new"] == 3


def test_a_bare_name_that_still_resolves_after_a_move_is_no_failure(tmp_path, capsys):
    def move(root: Path) -> None:
        (root / "lib").mkdir()
        (root / "pkg" / "module_x.py").rename(root / "lib" / "module_x.py")
        (root / ".github" / "workflows" / "ci.yml").rename(root / "lib" / "ci.yml")

    code, data = _bare_after(tmp_path, capsys, move)
    assert code == 0 and set(_statuses(data).values()) == {"ok_basename"} and data["baseline"]["new"] == 0
