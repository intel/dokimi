# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1884, #1914: a claim records the file it resolved to (``match``); with ``--baseline`` one whose match left the tree is a new failure.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the ``match`` sentences) and the bare-name rule of section 8.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0.config import apply_baseline

MANIFEST = "schema: repo_manifest.v1\nid: match-repro\nsource: {url: https://github.com/example/match-repro}\nguidance:\n  instructions: all\n  also_scan: [bench/README.md]\n"
TWO_NAMES = {
    ".github/dokimi/repo.yaml": MANIFEST,
    ".github/ISSUE_TEMPLATE/config.yml": "blank_issues_enabled: false\n",
    ".github/ISSUE_TEMPLATE/bug.yml": "name: Bug\n",
    "ci/config.yml": 'python: ["3.13"]\n',
    "bench/suite/__init__.py": "",
    "bench/suite/bench_a.py": "",
    "_vendored/__init__.py": "",
    ".github/AGENTS.md": "# AGENTS.md - .github/\n\n- `ISSUE_TEMPLATE/` - issue forms; `config.yml` turns off blank issues\n",
    "bench/README.md": "# Benchmarks\n\nThe suite lives in `suite/`; `__init__.py` sets the thread count.\n",
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _by_claim(data: dict) -> dict[str, dict]:
    return {c["claim"]: c for c in data["claims"] if c["kind"] == "path"}


def _first(capsys, root: Path, out: Path) -> dict:
    return _scan(capsys, root, "--out", str(out))[1]


def test_a_bare_name_names_the_match_nearest_its_line(tmp_path, capsys):
    claims = _by_claim(_first(capsys, _write(tmp_path / "r", TWO_NAMES), tmp_path / "before.json"))
    config, init = claims["config.yml"], claims["__init__.py"]
    assert (config["status"], config["match"]) == ("ok_basename", ".github/ISSUE_TEMPLATE/config.yml")
    assert config["why"] == "bare name; 2 match(es), e.g. .github/ISSUE_TEMPLATE/config.yml"
    assert (init["status"], init["match"]) == ("ok_basename", "bench/suite/__init__.py")
    assert init["why"] == "bare name; 2 match(es), e.g. bench/suite/__init__.py"


def test_a_directory_the_list_item_names_comes_before_the_guidance_files_own_directory(tmp_path, capsys):
    files = {**TWO_NAMES, ".github/AAA/config.yml": "own: 1\n"}
    claims = _by_claim(_first(capsys, _write(tmp_path / "r", files), tmp_path / "before.json"))
    assert claims["config.yml"]["match"] == ".github/ISSUE_TEMPLATE/config.yml"
    assert claims["config.yml"]["why"] == "bare name; 3 match(es), e.g. .github/ISSUE_TEMPLATE/config.yml"


def test_a_paragraph_is_no_list_item_so_its_other_spans_name_no_directory_for_a_name(tmp_path, capsys):
    text = "The `dirx/` folder holds `util.py`.\n\n- The `dirx/` folder holds `tool.py`.\n"
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": text, "aaa/util.py": "", "dirx/util.py": "", "aaa/tool.py": "", "dirx/tool.py": ""}
    claims = _by_claim(_first(capsys, _write(tmp_path / "r", files), tmp_path / "before.json"))
    assert (claims["util.py"]["match"], claims["tool.py"]["match"]) == ("aaa/util.py", "dirx/tool.py")


def test_a_match_under_the_guidance_files_directory_comes_before_one_outside_it(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": MANIFEST, "pkg/AGENTS.md": "Run `util.py`.\n", "aa/util.py": "", "pkg/sub/util.py": ""}
    claims = _by_claim(_first(capsys, _write(tmp_path / "r", files), tmp_path / "before.json"))
    assert claims["util.py"]["match"] == "pkg/sub/util.py"


def test_the_longest_shared_prefix_orders_matches_outside_the_guidance_files_directory(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": MANIFEST, "a/b/d/AGENTS.md": "Run `util.py`.\n", "a/aa/util.py": "", "a/b/x/util.py": "", "c/util.py": ""}
    claims = _by_claim(_first(capsys, _write(tmp_path / "r", files), tmp_path / "before.json"))
    assert claims["util.py"]["match"] == "a/b/x/util.py"


def test_deleting_the_file_the_guidance_means_is_a_new_failure_though_another_file_has_the_name(tmp_path, capsys):
    root, base = _write(tmp_path / "r", TWO_NAMES), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / ".github/ISSUE_TEMPLATE/config.yml").unlink()
    (root / "bench/suite/__init__.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    claims = _by_claim(data)
    assert code == 1 and data["baseline"]["new"] == 2
    assert [claims[n]["status"] for n in ("config.yml", "__init__.py")] == ["fail_regressed"] * 2
    assert [claims[n]["baselined"] for n in ("config.yml", "__init__.py")] == [False, False]
    assert claims["config.yml"]["why"].startswith(
        "resolved at the baseline to .github/ISSUE_TEMPLATE/config.yml, which the tree no longer holds; resolves now to ci/config.yml; ")
    assert claims["__init__.py"]["why"].startswith(
        "resolved at the baseline to bench/suite/__init__.py, which the tree no longer holds; resolves now to _vendored/__init__.py; ")
    assert (data["counts"]["ok"], data["counts"]["fail"], "basename" in data["counts"]) == (2, 2, False)
    assert data["by_file"][".github/AGENTS.md"]["fail"] == 1 and "basename" not in data["by_file"][".github/AGENTS.md"]
    assert data["by_kind"]["path"]["fail"] == 2 and data["by_source"]["framework"]["fail"] == 2


def test_a_farther_match_that_was_deleted_leaves_the_claim_ok_basename(tmp_path, capsys):
    root, base = _write(tmp_path / "r", TWO_NAMES), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "ci/config.yml").unlink()
    (root / "_vendored/__init__.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    claims = _by_claim(data)
    assert code == 0 and data["baseline"]["new"] == 0
    assert (claims["config.yml"]["status"], claims["__init__.py"]["status"]) == ("ok_basename", "ok_basename")
    assert claims["config.yml"]["why"] == "bare name; 1 match(es), e.g. .github/ISSUE_TEMPLATE/config.yml"


def test_a_bare_name_with_one_match_that_moved_is_no_failure(tmp_path, capsys):
    root, base = _write(tmp_path / "r", {**TWO_NAMES, "ci/config.yml": "", "pkg/only_one.py": ""}), tmp_path / "before.json"
    (root / ".github/AGENTS.md").write_text("- Uses `only_one.py`.\n", encoding="utf-8")
    assert _by_claim(_first(capsys, root, base))["only_one.py"]["match"] == "pkg/only_one.py"
    (root / "pkg/only_one.py").rename(root / "only_one.py")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and _by_claim(data)["only_one.py"]["status"] == "ok"


def test_a_fail_regressed_claim_keeps_the_file_meant_and_is_known_in_the_next_baseline(tmp_path, capsys):
    root, first, second = _write(tmp_path / "r", TWO_NAMES), tmp_path / "first.json", tmp_path / "second.json"
    _first(capsys, root, first)
    (root / ".github/ISSUE_TEMPLATE/config.yml").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(first), "--out", str(second))
    assert code == 1 and _by_claim(data)["config.yml"]["match"] == ".github/ISSUE_TEMPLATE/config.yml"
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(second))
    claim = _by_claim(data)["config.yml"]
    assert code == 0 and (claim["status"], claim["baselined"]) == ("fail_regressed", True)
    assert {"source": str(second), "known": 1, "new": 0, "fixed": 0}.items() <= data["baseline"].items()
    assert "resolves now to ci/config.yml" in claim["why"]
    (root / ".github/ISSUE_TEMPLATE/config.yml").write_text("back: 1\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(second))
    assert code == 0 and _by_claim(data)["config.yml"]["status"] == "ok_basename" and data["baseline"]["fixed"] == 1


def test_a_baseline_without_match_turns_no_claim(tmp_path, capsys):
    root, base = _write(tmp_path / "r", TWO_NAMES), tmp_path / "before.json"
    _first(capsys, root, base)
    report = json.loads(base.read_text(encoding="utf-8"))
    for claim in report["claims"]:
        claim.pop("match", None)
    base.write_text(json.dumps(report), encoding="utf-8")
    (root / ".github/ISSUE_TEMPLATE/config.yml").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and data["baseline"]["new"] == 0 and _by_claim(data)["config.yml"]["status"] == "ok_basename"


def _claim(status: str, why: str, **extra) -> dict:
    return {"file": "AGENTS.md", "line": 1, "kind": "path", "claim": "a.py", "status": status, "why": why, "source": "framework", **extra}


def _payload(*claims: dict) -> dict:
    counts = {"ok": len(claims), "unresolved": 0, "fail": 0, "total": len(claims), "basename": 1, "suffix": 1}
    return {"claims": list(claims), "counts": dict(counts), "by_source": {"framework": dict(counts), "repository": None},
            "by_kind": {"path": dict(counts)}, "by_file": {"AGENTS.md": dict(counts)}}


@pytest.mark.parametrize(("status", "sub"), [("ok_basename", "basename"), ("ok_suffix", "suffix")])
def test_the_counts_move_a_guess_out_of_its_sub_count_and_drop_a_sub_count_at_zero(status, sub):
    why = "bare name; 2 match(es), e.g. x/a.py"
    payload = _payload(_claim(status, why, match="z/a.py"))
    block = apply_baseline(payload, {"claims": [_claim(status, why, match="y/a.py")]}, "base.json", files=["z/a.py"])
    assert block["new"] == 1
    for table in (payload["counts"], payload["by_source"]["framework"], payload["by_kind"]["path"], payload["by_file"]["AGENTS.md"]):
        assert (table["ok"], table["fail"], table[{"basename": "suffix", "suffix": "basename"}[sub]]) == (0, 1, 1)
        assert sub not in table


def test_an_occurrence_the_baseline_holds_once_turns_one_of_two_claims():
    why = "bare name; 2 match(es), e.g. x/a.py"
    now = {"match": "z/a.py"}
    payload = _payload(_claim("ok_basename", why, **now), _claim("ok_basename", why, **now))
    block = apply_baseline(payload, {"claims": [_claim("ok_basename", why, match="y/a.py")]}, "base.json", files=["z/a.py"])
    assert [c["status"] for c in payload["claims"]] == ["fail_regressed", "ok_basename"] and block["new"] == 1


@pytest.mark.parametrize(("old", "held"), [("d", True), ("d/", True), ("link/x.py", True), ("plain/x.py", False), ("link/in/x.py", True)])
def test_a_match_that_is_a_directory_or_below_a_tracked_symlink_is_held(old, held):
    why = "w"
    payload = _payload(_claim("ok", why, match="z/a.py"))
    apply_baseline(payload, {"claims": [_claim("ok", why, match=old)]}, "base.json", files=["d/inner.py", "link", "plain", "z/a.py"],
                   is_link=lambda path: path == "link")
    assert payload["claims"][0]["status"] == ("ok" if held else "fail_regressed")


def test_a_claim_the_baseline_resolved_that_is_unresolved_now_keeps_the_file_it_meant_and_is_turned_once():
    payload = {"claims": [_claim("unresolved", "no such file")], "counts": {"ok": 0, "unresolved": 1, "fail": 0, "total": 1}}
    block = apply_baseline(payload, {"claims": [_claim("ok", "gone/a.py", match="gone/a.py")]}, "base.json", files=["z/a.py"])
    claim = payload["claims"][0]
    assert (claim["status"], claim["match"], claim["baselined"], block["new"]) == ("fail_regressed", "gone/a.py", False, 1)
    assert claim["why"] == "resolved at the baseline (gone/a.py), resolves nowhere now; no such file"
    assert payload["counts"] == {"ok": 0, "unresolved": 0, "fail": 1, "total": 1}


def test_only_a_failure_the_baseline_held_for_the_same_claim_makes_a_moved_claim_known():
    why = "w"
    payload = _payload(_claim("ok", why, match="z/a.py"), _claim("ok", why, match="z/a.py"))
    base = {"claims": [_claim("fail", "gone"), _claim("ok", why, match="gone/a.py")]}
    block = apply_baseline(payload, base, "base.json", files=["z/a.py"])
    assert [c["status"] for c in payload["claims"]] == ["ok", "fail_regressed"]
    assert (payload["claims"][1]["baselined"], block["known"], block["new"], block["fixed"]) == (False, 0, 1, 1)


SUB = {
    ".github/dokimi/repo.yaml": MANIFEST.replace("  also_scan: [bench/README.md]\n", ""),
    "README.md": "# Root\n",
    "sub/README.md": "# Sub\n",
    "sub/x.py": "x = 1\n",
    "sub/AGENTS.md": "# Sub\n\n- See `README.md` for the sub package.\n",
}


def test_a_path_claim_records_the_file_it_resolved_to(tmp_path, capsys):
    files = {**SUB, "tools/run.py": "", "AGENTS.md": "- Run `python tools/run.py`.\n- Data in `sub/`.\n- See `sub/*.py` and `src/a.{h,cpp}`.\n"}
    claims = {c["claim"]: c for c in _first(capsys, _write(tmp_path / "r", files), tmp_path / "before.json")["claims"]}
    assert claims["README.md"]["match"] == "sub/README.md" and claims["README.md"]["why"] == "sub/README.md"
    assert claims["tools/run.py"]["match"] == "tools/run.py" and claims["tools/run.py"]["kind"] == "script_path"
    assert claims["sub/"]["match"] == "sub"
    assert "match" not in claims["sub/*.py"] and claims["sub/*.py"]["status"] == "ok"


@pytest.mark.parametrize(("guidance", "files", "claim", "status", "match"), [
    ("AGENTS.md", {"x/pkg/mod.py": ""}, "pkg/mod.py", "ok_suffix", "x/pkg/mod.py"),
    ("AGENTS.md", {"pkg/mod.py": ""}, "mod.py", "ok", "pkg/mod.py"),
    (".github/AGENTS.md", {".github/workflows/ci.yml": "on: push\n"}, "ci.yml", "ok", ".github/workflows/ci.yml"),
])
def test_a_resolved_claim_records_the_file_whatever_the_rule_that_found_it(tmp_path, capsys, guidance, files, claim, status, match):
    text = "- `pkg/` modules\n  - `mod.py` the module\n" if claim == "mod.py" else f"- Uses `{claim}`.\n"
    found = _by_claim(_first(capsys, _write(tmp_path / "r", {".github/dokimi/repo.yaml": MANIFEST, guidance: text, **files}), tmp_path / "b.json"))[claim]
    assert (found["status"], found["match"]) == (status, match)


def test_a_path_claim_whose_file_was_deleted_and_now_resolves_to_another_is_a_new_failure(tmp_path, capsys):
    root, base = _write(tmp_path / "r", SUB), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "sub/README.md").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    claim = _by_claim(data)["README.md"]
    assert code == 1 and data["baseline"]["new"] == 1 and (claim["status"], claim["baselined"]) == ("fail_regressed", False)
    assert claim["why"] == "resolved at the baseline to sub/README.md, which the tree no longer holds; resolves now to README.md; README.md"
    assert claim["match"] == "sub/README.md" and (data["counts"]["ok"], data["counts"]["fail"]) == (0, 1)


def test_a_path_claim_whose_file_is_still_there_is_no_failure_with_a_baseline(tmp_path, capsys):
    root, base = _write(tmp_path / "r", SUB), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "README.md").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and data["baseline"]["new"] == 0 and _by_claim(data)["README.md"]["status"] == "ok"


def _without_match(base: Path, **why: str) -> None:
    report = json.loads(base.read_text(encoding="utf-8"))
    for claim in report["claims"]:
        claim.pop("match", None)
        claim["why"] = why.get(claim["claim"], claim["why"])
    base.write_text(json.dumps(report), encoding="utf-8")


def test_a_baseline_without_match_reads_the_path_its_ok_claim_gave_as_the_reason(tmp_path, capsys):
    root, base = _write(tmp_path / "r", SUB), tmp_path / "before.json"
    _first(capsys, root, base)
    _without_match(base)
    (root / "sub/README.md").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 1 and _by_claim(data)["README.md"]["status"] == "fail_regressed" and data["baseline"]["new"] == 1


def test_a_baseline_without_match_whose_reason_is_prose_turns_no_claim(tmp_path, capsys):
    root, base = _write(tmp_path / "r", SUB), tmp_path / "before.json"
    _first(capsys, root, base)
    _without_match(base, **{"README.md": "used by actions/checkout"})
    (root / "sub/README.md").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and _by_claim(data)["README.md"]["status"] == "ok" and data["baseline"]["new"] == 0


@pytest.mark.parametrize("claim", [{"status": "ok_suffix"}, {"kind": "link"}, {"source": "repository"}])
def test_a_baseline_without_match_reads_only_an_ok_path_claim_of_the_scan_itself(claim):
    kind = {"kind": claim["kind"]} if "kind" in claim else {}
    payload = _payload(_claim("ok", "w", match="z/a.py", **kind))
    old = {**_claim("ok", "gone/a.py"), **claim}
    assert apply_baseline(payload, {"claims": [old]}, "base.json", files=["z/a.py"])["new"] == 0
    assert payload["claims"][0]["status"] == "ok"
    control = _payload(_claim("ok", "w", match="z/a.py"))
    assert apply_baseline(control, {"claims": [_claim("ok", "gone/a.py")]}, "base.json", files=["z/a.py"])["new"] == 1


PLAIN = MANIFEST.replace("  also_scan: [bench/README.md]\n", "")
UTIL = {".github/dokimi/repo.yaml": PLAIN, "AGENTS.md": "- Run `util.py`.\n", "a/util.py": "", "b/util.py": ""}


def test_the_file_meant_stays_gone_when_the_fallback_is_deleted_and_then_restored_alone(tmp_path, capsys):
    root, first, second, third = _write(tmp_path / "r", UTIL), tmp_path / "1.json", tmp_path / "2.json", tmp_path / "3.json"
    assert _by_claim(_first(capsys, root, first))["util.py"]["match"] == "a/util.py"
    (root / "a/util.py").unlink()
    _scan(capsys, root, "--baseline", str(first), "--out", str(second))
    (root / "b/util.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(second), "--out", str(third))
    claim = _by_claim(data)["util.py"]
    assert code == 0 and (claim["status"], claim["baselined"], claim["match"]) == ("fail_regressed", True, "a/util.py")
    (root / "b/util.py").write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(third))
    claim = _by_claim(data)["util.py"]
    assert code == 0 and (claim["status"], claim["baselined"], claim["match"]) == ("fail_regressed", True, "a/util.py")
    assert (data["baseline"]["known"], data["baseline"]["new"], data["baseline"]["fixed"]) == (1, 0, 0)


def test_a_directory_replaced_by_a_regular_file_holds_nothing_below_it(tmp_path, capsys):
    root, base = _write(tmp_path / "r", UTIL), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "a/util.py").unlink()
    (root / "a").rmdir()
    (root / "a").write_text("now a file\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 1 and _by_claim(data)["util.py"]["status"] == "fail_regressed" and data["baseline"]["new"] == 1


def test_a_directory_replaced_by_a_symlink_to_another_still_holds_what_is_below_it(tmp_path, capsys):
    root, base = _write(tmp_path / "r", UTIL), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "a/util.py").unlink()
    (root / "a").rmdir()
    (root / "a").symlink_to("b")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and _by_claim(data)["util.py"]["status"] == "ok_basename" and data["baseline"]["new"] == 0


def test_a_directory_replaced_by_a_dangling_symlink_still_holds_what_is_below_it(tmp_path, capsys):
    root, base = _write(tmp_path / "r", UTIL), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "a/util.py").unlink()
    (root / "a").rmdir()
    (root / "a").symlink_to("nowhere")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and _by_claim(data)["util.py"]["status"] == "ok_basename" and data["baseline"]["new"] == 0


def test_without_link_information_a_path_below_a_tracked_file_is_not_held():
    payload = _payload(_claim("ok", "w", match="z/a.py"))
    apply_baseline(payload, {"claims": [_claim("ok", "w", match="link/x.py")]}, "base.json", files=["link", "z/a.py"])
    assert payload["claims"][0]["status"] == "fail_regressed"


def test_deleting_one_of_two_claims_of_a_name_is_one_new_failure_not_two(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": PLAIN, "AGENTS.md": "- `left/`\n  - `README.md`\n- `right/`\n  - `README.md`\n",
             "left/README.md": "", "right/README.md": "", "left/other.txt": ""}
    root, base = _write(tmp_path / "r", files), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "left/README.md").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    statuses = [c["status"] for c in data["claims"] if c["claim"] == "README.md"]
    assert code == 1 and data["baseline"]["new"] == 1 and statuses.count("ok") == 1 and len(statuses) == 2


def test_a_brace_in_a_script_claim_records_no_single_match(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": PLAIN, "AGENTS.md": "```bash\npython {a,b}.py\n```\n", "a.py": "", "b.py": ""}
    root, base = _write(tmp_path / "r", files), tmp_path / "before.json"
    claim = next(c for c in _first(capsys, root, base)["claims"] if c["kind"] == "script_path")
    assert claim["claim"] == "{a,b}.py" and claim["status"] == "ok" and "match" not in claim
    (root / "pkg").mkdir()
    (root / "b.py").rename(root / "pkg/b.py")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and data["baseline"]["new"] == 0


def test_an_unresolved_duplicate_keeps_the_file_its_own_occurrence_meant():
    payload = _payload(_claim("unresolved", "no such file"), _claim("ok", "w", match="right/run.py"))
    base = {"claims": [_claim("ok", "w", match="left/run.py"), _claim("ok", "w", match="right/run.py")]}
    block = apply_baseline(payload, base, "base.json", files=["right/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]] == [("fail_regressed", "left/run.py"), ("ok", "right/run.py")]
    assert block["new"] == 1


def test_an_unresolved_duplicate_the_baseline_held_keeps_the_file_its_own_occurrence_meant():
    payload = _payload(_claim("ok", "w", match="left/run.py"), _claim("unresolved", "no such file"))
    base = {"claims": [_claim("fail_regressed", "w", match="left/run.py"), _claim("fail_regressed", "w", match="right/run.py")]}
    apply_baseline(payload, base, "base.json", files=["left/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]] == [("ok", "left/run.py"), ("fail_regressed", "right/run.py")]


def test_a_held_failure_of_a_resolving_occurrence_is_not_spent_on_an_unresolved_one():
    base = {"claims": [_claim("fail_regressed", "w", match="a/run.py"), _claim("unresolved", "no such file")]}
    payload = _payload(_claim("ok", "w", match="z/run.py"), _claim("unresolved", "no such file"))
    block = apply_baseline(payload, base, "base.json", files=["z/run.py"])
    assert [(c["status"], c.get("baselined")) for c in payload["claims"]] == [("fail_regressed", True), ("unresolved", None)]
    assert (block["known"], block["new"]) == (1, 0)


def test_an_unresolved_claim_with_no_baseline_claim_of_its_reading_at_its_place_takes_the_first_one_the_baseline_has():
    base = {"claims": [_claim("ok", "w", match="a/run.py"), _claim("fail_regressed", "w", match="b/run.py")]}
    held = _payload(_claim("unresolved", "no such file"))
    apply_baseline(held, base, "base.json", files=["z/run.py"])
    assert (held["claims"][0]["status"], held["claims"][0]["match"]) == ("fail_regressed", "b/run.py")
    resolved = _payload(_claim("unresolved", "no such file"))
    base = {"claims": [_claim("fail", "w"), _claim("ok", "w", match="c/run.py"), _claim("ok", "w", match="d/run.py")]}
    apply_baseline(resolved, base, "base.json", files=["z/run.py"])
    assert (resolved["claims"][0]["status"], resolved["claims"][0]["match"]) == ("fail_regressed", "c/run.py")


def test_a_fallback_does_not_take_the_baseline_target_a_later_unresolved_occurrence_reserves():
    base = {"claims": [_claim("fail", "w"), _claim("ok", "w", match="c/run.py"), _claim("ok", "w", match="d/run.py")]}
    payload = _payload(_claim("unresolved", "no such file"), _claim("unresolved", "no such file"), _claim("unresolved", "no such file"))
    apply_baseline(payload, base, "base.json", files=["z/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]] == [("fail_regressed", "c/run.py"), ("fail_regressed", "d/run.py"), ("unresolved", None)]


def test_a_fallback_leaves_the_target_of_the_place_of_a_later_unresolved_claim_to_it():
    base = {"claims": [_claim("fail", "w"), _claim("ok", "w", match="c/run.py"), _claim("ok", "w", match="d/run.py")]}
    payload = _payload(_claim("unresolved", "no such file"), _claim("unresolved", "no such file"), _claim("fail", "gone"))
    apply_baseline(payload, base, "base.json", files=["z/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]][:2] == [("fail_regressed", "d/run.py"), ("fail_regressed", "c/run.py")]


def test_a_fallback_does_not_take_the_baseline_target_a_resolving_occurrence_covers():
    base = {"claims": [_claim("ok", "w", match="a/run.py"), _claim("fail", "w"), _claim("ok", "w", match="b/run.py")]}
    payload = _payload(_claim("ok", "w", match="a/run.py"), _claim("unresolved", "no such file"))
    block = apply_baseline(payload, base, "base.json", files=["a/run.py", "z/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]] == [("ok", "a/run.py"), ("fail_regressed", "b/run.py")]
    assert block["new"] == 1


def test_a_held_failure_resolving_again_does_not_cover_the_resolved_claim_of_another_occurrence_that_stopped():
    base = {"claims": [_claim("fail_regressed", "w", match="left/run.py"), _claim("ok", "w", match="right/run.py")]}
    payload = _payload(_claim("ok", "w", match="left/run.py"), _claim("unresolved", "no such file"))
    block = apply_baseline(payload, base, "base.json", files=["left/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]] == [("ok", "left/run.py"), ("fail_regressed", "right/run.py")]
    assert (block["known"], block["new"], block["fixed"]) == (0, 1, 1)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_directory_holding_only_a_submodule_is_held_at_the_head_as_in_its_own_report(tmp_path, capsys):
    root = tmp_path / "r"
    _write(root, {".github/dokimi/repo.yaml": PLAIN, "AGENTS.md": "See `third_party/`.\n", ".gitmodules": '[submodule "m"]\n\tpath = third_party/mod\n\turl = https://example.invalid/m.git\n'})
    git = ["git", "-C", str(root)]
    for args in (["init", "-q"], ["add", "-A"], ["update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},third_party/mod"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "g"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    base = tmp_path / "before.json"
    assert _by_claim(_scan(capsys, Path(f"{root}@HEAD"), "--out", str(base))[1])["third_party/"]["match"] == "third_party"
    code, data = _scan(capsys, Path(f"{root}@HEAD"), "--fail-on", "fail", "--baseline", str(base))
    assert code == 0 and _by_claim(data)["third_party/"]["status"] == "ok" and data["baseline"]["new"] == 0


def test_a_submodule_directory_listed_as_held_is_not_a_missing_match():
    payload = _payload(_claim("ok", "w", match="z/a.py"))
    base = {"claims": [_claim("ok", "w", match="third_party")]}
    apply_baseline(payload, base, "base.json", files=["z/a.py"], held_dirs={"third_party"})
    assert payload["claims"][0]["status"] == "ok"


def test_a_restored_script_is_matched_to_the_occurrence_that_resolved_at_the_baseline_not_to_the_later_unresolved_one():
    base = {"claims": [_claim("ok", "w", match="a/run.py"), _claim("unresolved", "no such file")]}
    payload = _payload(_claim("unresolved", "no such file"), _claim("unresolved", "no such file"))
    block = apply_baseline(payload, base, "base.json", files=["z/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]] == [("fail_regressed", "a/run.py"), ("unresolved", None)]
    assert block["new"] == 1
    again = _payload(_claim("ok", "w", match="a/run.py"), _claim("unresolved", "no such file"))
    block = apply_baseline(again, {"claims": payload["claims"]}, "base.json", files=["a/run.py"])
    assert [c["status"] for c in again["claims"]] == ["ok", "unresolved"]
    assert (block["known"], block["new"], block["fixed"]) == (0, 0, 1)


def test_a_plain_fail_takes_the_target_of_the_regression_in_its_own_place_only():
    base = {"claims": [_claim("fail", "gone"), _claim("fail_regressed", "w", match="b/run.py")]}
    payload = _payload(_claim("fail", "gone"), _claim("fail", "gone"))
    block = apply_baseline(payload, base, "base.json", files=["z/run.py"])
    assert [(c["status"], c.get("match")) for c in payload["claims"]] == [("fail", None), ("fail_regressed", "b/run.py")]
    assert (block["known"], block["new"], block["fixed"]) == (2, 0, 0)


SUB_RUN = {".github/dokimi/repo.yaml": PLAIN, "sub/AGENTS.md": "- See `x/run.py`.\n", "sub/x/run.py": "", "x/run.py": "", "x/keep.py": ""}


def test_a_regression_that_turns_a_plain_fail_keeps_the_file_it_meant_until_that_file_is_back(tmp_path, capsys):
    root = _write(tmp_path / "r", SUB_RUN)
    reports = [tmp_path / f"{n}.json" for n in "123"]
    assert _by_claim(_first(capsys, root, reports[0]))["x/run.py"]["match"] == "sub/x/run.py"
    (root / "sub/x/run.py").unlink()
    _scan(capsys, root, "--baseline", str(reports[0]), "--out", str(reports[1]))
    (root / "x/run.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(reports[1]), "--out", str(reports[2]))
    claim = _by_claim(data)["x/run.py"]
    assert code == 0 and (claim["status"], claim["baselined"], claim["match"]) == ("fail_regressed", True, "sub/x/run.py")
    assert claim["why"].startswith("fails, as at the baseline, where it had stopped resolving sub/x/run.py; ")
    (root / "x/run.py").write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(reports[2]))
    claim = _by_claim(data)["x/run.py"]
    assert code == 0 and (claim["status"], claim["baselined"], claim["match"]) == ("fail_regressed", True, "sub/x/run.py")
    assert (data["baseline"]["known"], data["baseline"]["new"], data["baseline"]["fixed"]) == (1, 0, 0)


def test_an_ignore_of_the_scan_settings_covers_a_claim_the_baseline_turns_into_a_regression(tmp_path, capsys):
    toml = ('[[ignore]]\npattern = "mkl_*"\nreason = "sibling packages"\n\n'
            '[[ignore]]\npattern = "README.md"\nkind = "path"\nreason = "the root readme is not the sub one"\n')
    root, base = _write(tmp_path / "r", {**SUB, ".dokimi/scan.toml": toml}), tmp_path / "before.json"
    _first(capsys, root, base)
    (root / "sub/README.md").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    claim = _by_claim(data)["README.md"]
    assert code == 0 and claim["status"] == "unresolved_ignored" and claim["match"] == "README.md"
    assert claim["why"].startswith("ignored by .dokimi/scan.toml (`README.md`: the root readme is not the sub one); was: resolved at the baseline to sub/README.md")
    other, entry = data["scan_config"]["ignore"]
    assert (other["hits"], entry["hits"], entry["redundant"]) == (0, 1, False)
    assert (data["counts"]["ok"], data["counts"]["unresolved"], data["counts"]["fail"], data["counts"]["ignored"]) == (0, 1, 0, 1)
    assert data["by_file"]["sub/AGENTS.md"]["ignored"] == 1
    assert (data["baseline"]["new"], data["baseline"]["known"], data["baseline"]["fixed"]) == (0, 0, 0)
