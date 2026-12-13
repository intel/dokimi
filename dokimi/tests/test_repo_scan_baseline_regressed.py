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
    assert block == {"source": "base.json", "known": 0, "new": 1, "fixed": 0} and new_failures(payload) == 1
    for table in (payload["counts"], payload["by_source"]["framework"], payload["by_kind"]["path"], payload["by_file"]["AGENTS.md"]):
        assert (table["unresolved"], table["fail"]) == (0, 1)


def test_only_a_plain_unresolved_claim_the_baseline_resolved_turns():
    kept = [_claim("unresolved_identifier", "ToyWidget"), _claim("unresolved_ignored", "b.py"),
            _claim("unresolved", "c.py", generated="meson.build:3 (`custom_target` `gen`)"),
            _claim("unresolved", "d.py", dependency={"name": "numpy"}), _claim("unresolved", "e.py"),
            _claim("unresolved", "f.py"), _claim("fail", "g.py")]
    baseline = {"claims": [_claim("ok", "ToyWidget"), _claim("ok", "b.py"), _claim("ok", "c.py"), _claim("ok", "d.py"),
                           _claim("unresolved", "e.py"), _claim("fail", "g.py")]}
    payload = _payload(*kept)
    block = apply_baseline(payload, baseline, "base.json")
    assert [c["status"] for c in payload["claims"]] == [c["status"] for c in kept]
    assert block["new"] == 0 and block["known"] == 1 and payload["counts"]["fail"] == 0


def test_a_key_the_baseline_resolved_once_turns_one_of_two_claims():
    payload = _payload(_claim("unresolved"), _claim("unresolved"))
    block = apply_baseline(payload, {"claims": [_claim("ok")]}, "base.json")
    assert sorted(c["status"] for c in payload["claims"]) == ["fail_regressed", "unresolved"]
    assert block["new"] == 1 and (payload["counts"]["unresolved"], payload["counts"]["fail"]) == (1, 1)


def test_a_fail_regressed_claim_is_known_when_its_report_is_the_next_baseline(tmp_path, capsys):
    root = _write(tmp_path / "r", PUBLISH)
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    _base(capsys, root, first)
    (root / "scripts").rename(root / "tools")
    (root / ".github" / "scripts").rename(root / ".github" / "tools")
    assert _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(first), "--out", str(second))[0] == 1
    code, data = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(second))
    assert code == 0 and data["baseline"] == {"source": str(second), "known": 2, "new": 0, "fixed": 0}
    assert set(_statuses(data).values()) == {"fail_regressed"} and data["counts"]["fail"] == 2
