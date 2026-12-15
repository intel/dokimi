# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1886: with ``--baseline``, the ``baseline`` block and the text line count the claims added, gone and changed.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the ``baseline`` block sentences).
"""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.cli import build_parser
from dokimi.commands._shared import _baseline_lines
from dokimi.commands.repo_scan import _changed_findings
from dokimi.repos.l0.config import claim_drift

MANIFEST = "schema: repo_manifest.v1\nid: baseline-repro\nsource: {url: https://github.com/example/baseline-repro}\nguidance:\n  instructions: all\n"
BASE = {
    ".github/dokimi/repo.yaml": MANIFEST,
    ".github/dokimi/scan.toml": 'gitignored = "ignore"\n',
    ".gitignore": ".asv/\n",
    "ci/build.py": 'print("build")\n',
    "ci/test.py": 'print("test")\n',
    "AGENTS.md": "# Notes\n\n- Build with `ci/build.py`.\n- Results under `.asv/` are local artifacts.\n",
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _run(capsys, root: Path, *argv: str, json_out: bool = True) -> tuple[int, str]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, *(["--json"] if json_out else [])])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, capsys.readouterr().out


def _head(tmp_path: Path, capsys, change, *argv: str) -> tuple[int, dict, str]:
    root, base = _write(tmp_path / "r", BASE), tmp_path / "base.json"
    _run(capsys, root, "--out", str(base))
    change(root)
    code, out = _run(capsys, root, "--fail-on", "fail", "--baseline", str(base), *argv)
    return code, json.loads(out)["data"], out


def _reopen_and_add(root: Path) -> None:
    _write(root, {".github/dokimi/scan.toml": "", "CLAUDE.md": "# Notes\n\n- Test with `ci/test.py`, build with `ci/build.py`.\n"})


def test_the_block_names_the_claims_added_gone_and_changed(tmp_path, capsys):
    code, data, _ = _head(tmp_path, capsys, _reopen_and_add)
    block = data["baseline"]
    assert code == 0 and (block["known"], block["new"], block["fixed"]) == (0, 0, 0)
    assert (block["n_added"], block["n_gone"], block["n_changed"]) == (2, 0, 1) and block["changed_by"] == {"unresolved_ignored -> unresolved": 1}
    assert [(c["file"], c["line"], c["kind"], c["claim"], c["status"]) for c in block["added"]] == [
        ("CLAUDE.md", 3, "path", "ci/test.py", "ok"), ("CLAUDE.md", 3, "path", "ci/build.py", "ok")]
    assert block["changed"] == [{"file": "AGENTS.md", "line": 4, "kind": "path", "claim": ".asv/", "old": "unresolved_ignored", "new": "unresolved"}]
    assert block["gone"] == []


def test_the_text_line_gives_the_counts_and_one_line_per_changed_claim(tmp_path, capsys):
    root, base = _write(tmp_path / "r", BASE), tmp_path / "base.json"
    _run(capsys, root, "--out", str(base), json_out=False)
    _reopen_and_add(root)
    code, out = _run(capsys, root, "--fail-on", "fail", "--baseline", str(base), json_out=False)
    lines = out.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith("  baseline "))
    assert lines[i] == f"  baseline {base}: 0 new fail, 0 known, 0 fixed; 2 added, 0 gone, 1 changed (unresolved_ignored -> unresolved: 1)"
    assert lines[i + 1] == "    AGENTS.md:4 path .asv/ unresolved_ignored -> unresolved" and code == 0
    assert not [line for line in lines[i + 2:] if line.startswith("    ")]
    assert not any("CLAUDE.md" in line for line in lines)


def test_an_edit_above_a_claim_moves_it_without_making_it_gone_and_added(tmp_path, capsys):
    def edit(root: Path) -> None:
        _write(root, {"AGENTS.md": "# Notes\n\nOne more line.\n\nAnd another.\n\n- Build with `ci/build.py`.\n- Results under `.asv/` are local artifacts.\n"})

    code, data, _ = _head(tmp_path, capsys, edit)
    block = data["baseline"]
    assert code == 0 and (block["n_added"], block["n_gone"], block["n_changed"]) == (0, 0, 0)
    assert block["added"] == block["gone"] == block["changed"] == [] and block["changed_by"] == {}


def test_a_claim_dropped_from_the_guidance_is_gone(tmp_path, capsys):
    def drop(root: Path) -> None:
        _write(root, {"AGENTS.md": "# Notes\n\n- Build with `ci/build.py`.\n"})

    block = _head(tmp_path, capsys, drop)[1]["baseline"]
    assert (block["n_added"], block["n_gone"], block["n_changed"]) == (0, 1, 0)
    assert block["gone"] == [{"file": "AGENTS.md", "line": 4, "kind": "path", "claim": ".asv/", "status": "unresolved_ignored"}]


def _claim(line: int, claim: str = "a.py", status: str = "ok", file: str = "AGENTS.md") -> dict:
    return {"file": file, "line": line, "kind": "path", "claim": claim, "status": status}


def test_the_second_occurrence_of_a_key_is_added_once_and_the_third_is_not_matched_to_the_first():
    drift = claim_drift([_claim(1), _claim(5), _claim(9)], [_claim(3)])
    assert [c["line"] for c in drift["added"]] == [5, 9] and drift["n_added"] == 2 and drift["changed"] == []
    drift = claim_drift([_claim(1, status="ok"), _claim(5, status="fail")], [_claim(3, status="ok"), _claim(7, status="ok")])
    assert drift["changed"] == [{"file": "AGENTS.md", "line": 5, "kind": "path", "claim": "a.py", "old": "ok", "new": "fail"}]
    assert drift["n_added"] == 0 and drift["n_gone"] == 0 and drift["changed_by"] == {"ok -> fail": 1}
    assert claim_drift([_claim(1)], [_claim(1), _claim(2), _claim(3)])["n_gone"] == 2
    same = claim_drift([_claim(1, status="fail"), _claim(5, status="ok")], [_claim(2, status="fail"), _claim(9, status="ok")])
    assert same["changed"] == [] and (same["n_added"], same["n_gone"]) == (0, 0)


def test_changed_by_counts_each_pair():
    drift = claim_drift([_claim(1, "a"), _claim(2, "b"), _claim(3, "c")],
                        [_claim(1, "a", "ok_basename"), _claim(2, "b", "ok_basename"), _claim(3, "c", "unresolved")])
    assert drift["changed_by"] == {"ok_basename -> ok": 2, "unresolved -> ok": 1} and drift["n_changed"] == 3


def test_a_claim_the_baseline_rules_turned_fail_regressed_is_changed_from_its_status_at_the_baseline(tmp_path, capsys):
    root, base = _write(tmp_path / "r", {**BASE, "AGENTS.md": "- Uses `config.yml` and `ci/build.py`.\n", "ci/config.yml": "", "docs/config.yml": ""}), tmp_path / "base.json"
    _run(capsys, root, "--out", str(base))
    (root / "ci/config.yml").unlink()
    code, out = _run(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    block = json.loads(out)["data"]["baseline"]
    assert code == 1 and block["new"] == 1 and block["changed_by"] == {"ok_basename -> fail_regressed": 1}
    assert [c["claim"] for c in block["changed"]] == ["config.yml"]


def test_report_summary_findings_name_a_changed_claim_that_has_none_of_its_own_at_its_line(tmp_path, capsys):
    root, base = _write(tmp_path / "r", {**BASE, "AGENTS.md": "# Notes\n\n- Build with `ci/build.py`, `ci/test.py`.\n"}), tmp_path / "base.json"
    (root / "ci/test.py").unlink()
    _run(capsys, root, "--out", str(base))
    (root / "ci/test.py").write_text("", encoding="utf-8")
    _, out = _run(capsys, root, "--baseline", str(base))
    subjects = {s["subject"]: s["findings"] for s in json.loads(out)["subjects"]}
    changed = [f for f in subjects["AGENTS.md"] if f["code"] == "baseline-changed"]
    assert len(changed) == 1 and changed[0]["level"] == "info" and changed[0]["line"] == 3
    assert changed[0]["message"] == "path: `ci/test.py`: fail -> ok since the baseline"
    assert not any(f["code"] == "baseline-changed" for f in subjects.get("CLAUDE.md", []))


def test_a_changed_claim_with_a_finding_of_its_own_gets_no_second_one(tmp_path, capsys):
    _, _, out = _head(tmp_path, capsys, _reopen_and_add)
    subjects = {s["subject"]: s["findings"] for s in json.loads(out)["subjects"]}
    assert [f["code"] for f in subjects["AGENTS.md"]] == ["unresolved"]


def _changed(n: int) -> list[dict]:
    return [{"file": "AGENTS.md", "line": i + 1, "kind": "path", "claim": f"f{i}", "old": "unresolved", "new": "ok"} for i in range(n)]


def test_the_findings_of_changed_claims_are_the_first_twenty():
    by_file: dict[str, list[dict]] = {}
    _changed_findings({"changed": _changed(25)}, by_file)
    assert [f["line"] for f in by_file["AGENTS.md"]] == list(range(1, 21))


def test_the_text_lines_of_changed_claims_are_the_first_twenty_and_a_count_of_the_rest():
    base = {"source": "b.json", "known": 0, "new": 0, "fixed": 0, "n_added": 0, "n_gone": 0, "n_changed": 25, "changed": _changed(25)}
    lines = _baseline_lines(base)
    assert len(lines) == 1 + 20 + 1 and lines[1].startswith("    AGENTS.md:1 ") and lines[20].startswith("    AGENTS.md:20 ")
    assert lines[-1] == "    ... and 5 more (the report has them all)"
    assert len(_baseline_lines({**base, "changed": _changed(20)})) == 1 + 20


def test_a_block_written_before_the_lists_prints_the_fail_counts_only():
    old = {"source": "b.json", "known": 1, "new": 2, "fixed": 3}
    assert _baseline_lines(old) == ["  baseline b.json: 2 new fail, 1 known, 3 fixed"]
    assert _baseline_lines(None) == []

