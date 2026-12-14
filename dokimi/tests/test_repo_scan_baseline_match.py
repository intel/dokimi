# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1884, #1914: a claim records the file it resolved to (``match``); with ``--baseline`` one whose match left the tree is a new failure.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the ``match`` sentences) and the bare-name rule of section 8.
"""

from __future__ import annotations

import json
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


def test_a_match_that_is_a_directory_or_below_a_tracked_link_is_held():
    why = "w"
    for old in ("d", "d/", "link/x.py"):
        payload = _payload(_claim("ok", why, match="z/a.py"))
        apply_baseline(payload, {"claims": [_claim("ok", why, match=old)]}, "base.json", files=["d/inner.py", "link", "z/a.py"])
        assert payload["claims"][0]["status"] == "ok"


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
