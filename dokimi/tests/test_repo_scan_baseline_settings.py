# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2108: with ``--baseline``, a baseline failure held by weaker settings is ``demoted``, not ``fixed``, and the report says what changed.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report" (the ``demoted`` and ``settings_changed`` sentences).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.commands._shared import _baseline_lines
from dokimi.files import InputError
from dokimi.repos.l0.config import apply_baseline
from dokimi.report.summary import render, summarize

SETTINGS = ".github/dokimi/scan.toml"
AGENTS = "# AGENTS.md\n\n- Call `gone_helper` before a release.\n"
WEAKER = "scan settings weaker than at the baseline: "
GONE_PATH = {"AGENTS.md": "Sources are in `src/gone.py`.\n", "src/a.py": "x = 1\n"}  # src/ exists: the path fails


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
    return code, json.loads(capsys.readouterr().out)


def _baseline(tmp_path: Path, capsys, files: dict[str, str]) -> tuple[Path, Path]:
    root = _write(tmp_path / "r", files)
    base = tmp_path / "base.json"
    _scan(capsys, str(root), "--out", str(base))
    return root, base


def _head(capsys, root: Path, base: Path) -> tuple[int, dict]:
    code, doc = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(base))
    return code, doc["data"]


def _weaker(data: dict) -> list[str]:
    return [w for w in data["warnings"] if w.startswith(WEAKER)]


def test_a_head_that_deletes_scan_toml_demotes_the_known_failure_and_warns(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, {SETTINGS: 'identifiers = "fail"\n', "AGENTS.md": AGENTS})
    (root / SETTINGS).unlink()
    _write(root, {"AGENTS.md": AGENTS + "- Run `frobnicate_widget_table` after it.\n"})
    code, data = _head(capsys, root, base)
    block = data["baseline"]
    assert code == 0 and (block["new"], block["known"], block["fixed"], block.get("demoted")) == (0, 0, 0, 1)
    assert block.get("settings_changed") == [f"{SETTINGS} removed", "identifiers fail -> unresolved"]
    assert _weaker(data) == [f"{WEAKER}{SETTINGS} removed; identifiers fail -> unresolved; a claim they demote or settle "
                             "does not fail, and a baseline failure they hold counts as demoted, not fixed"]
    assert data["incomplete"] is False


def test_the_demoted_count_and_the_warning_reach_the_job_summary(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, {SETTINGS: 'identifiers = "fail"\n', "AGENTS.md": AGENTS})
    (root / SETTINGS).unlink()
    doc = _scan(capsys, str(root), "--fail-on", "fail", "--baseline", str(base))[1]
    out = tmp_path / "repo-scan.json"
    out.write_text(json.dumps(doc), encoding="utf-8")
    lines = render(summarize([str(out)]), "annotations").splitlines()
    assert lines[0].endswith("; baseline: 0 new fail, 0 known, 0 fixed, 1 demoted")
    assert any(line.startswith("::warning") and WEAKER in line for line in lines)


def test_an_ignore_entry_added_for_a_known_failure_demotes_it_and_the_warning_names_the_entry(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, {SETTINGS: 'identifiers = "fail"\n', "AGENTS.md": AGENTS})
    _write(root, {SETTINGS: 'identifiers = "fail"\n[[ignore]]\npattern = "gone_*"\nreason = "external"\n'})
    code, data = _head(capsys, root, base)
    block = data["baseline"]
    assert code == 0 and (block["fixed"], block.get("demoted")) == (0, 1)
    assert block.get("settings_changed") == ["[[ignore]] added: `gone_*`"]
    assert _weaker(data) and "[[ignore]] added: `gone_*`;" in _weaker(data)[0]


def test_identifiers_turned_off_in_the_file_demotes_the_failure(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, {SETTINGS: 'identifiers = "fail"\n', "AGENTS.md": AGENTS})
    _write(root, {SETTINGS: 'identifiers = "unresolved"\n'})
    code, data = _head(capsys, root, base)
    block = data["baseline"]
    assert code == 0 and (block["fixed"], block.get("demoted")) == (0, 1)
    assert block.get("settings_changed") == ["identifiers fail -> unresolved"]
    assert _weaker(data) and _weaker(data)[0].startswith(f"{WEAKER}identifiers fail -> unresolved; a claim")


def test_a_gitignored_setting_turned_on_demotes_a_path_failure_a_new_rule_lists(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, GONE_PATH)
    _write(root, {".gitignore": "src/gone.py\n", SETTINGS: 'gitignored = "ignore"\n'})
    code, data = _head(capsys, root, base)
    block = data["baseline"]
    assert code == 0 and (block["fixed"], block.get("demoted")) == (0, 1)
    assert block.get("settings_changed") == [f"{SETTINGS} added", "gitignored unresolved -> ignore"]
    assert _weaker(data) and _weaker(data)[0].startswith(f"{WEAKER}gitignored unresolved -> ignore; a claim")


def test_a_gitignore_rule_alone_leaves_the_failure_fixed(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, GONE_PATH)
    _write(root, {".gitignore": "src/gone.py\n"})
    code, data = _head(capsys, root, base)
    assert (data["baseline"]["fixed"], data["baseline"].get("demoted"), data["baseline"].get("settings_changed")) == (1, 0, [])
    assert not _weaker(data)


def test_a_stricter_change_is_listed_and_gives_no_warning(tmp_path, capsys):
    old = '[[ignore]]\npattern = "gone_*"\nkind = "identifier"\nreason = "external"\n'
    root, base = _baseline(tmp_path, capsys, {SETTINGS: old, "AGENTS.md": AGENTS})
    _write(root, {SETTINGS: 'identifiers = "fail"\n'})
    code, data = _head(capsys, root, base)
    block = data["baseline"]
    assert block.get("settings_changed") == ["identifiers unresolved -> fail", "[[ignore]] removed: `gone_*` (kind identifier)"]
    assert not _weaker(data) and block.get("demoted") == 0


def test_a_real_fix_stays_fixed_with_no_warning(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, {SETTINGS: 'identifiers = "fail"\n', "AGENTS.md": AGENTS})
    _write(root, {"helpers.py": "def gone_helper():\n    pass\n"})
    code, data = _head(capsys, root, base)
    block = data["baseline"]
    assert code == 0 and (block["fixed"], block.get("demoted"), block.get("settings_changed")) == (1, 0, [])
    assert not _weaker(data)


def test_a_baseline_with_no_scan_config_compares_nothing(tmp_path, capsys):
    root, base = _baseline(tmp_path, capsys, {SETTINGS: 'identifiers = "fail"\n', "AGENTS.md": AGENTS})
    report = json.loads(base.read_text(encoding="utf-8"))
    del report["scan_config"]
    base.write_text(json.dumps(report), encoding="utf-8")
    (root / SETTINGS).unlink()
    code, data = _head(capsys, root, base)
    block = data["baseline"]
    assert code == 0 and (block["known"], block["new"], block["fixed"]) == (0, 0, 1)
    assert "demoted" not in block and "settings_changed" not in block and not _weaker(data)


def _config(**over) -> dict:
    return {"source": SETTINGS, "identifiers": "unresolved", "gitignored": "unresolved", "generated": "unresolved",
            "dependencies": "unresolved", "ignore": [], **over}


def _claim(status: str, **extra) -> dict:
    return {"file": "AGENTS.md", "line": 1, "kind": "path", "claim": "gen/x.h", "status": status, "why": "w",
            "source": "framework", **extra}


def test_a_claim_settled_by_a_setting_the_baseline_had_on_too_stays_fixed():
    held = _claim("unresolved_ignored", gitignore="gen/ (.gitignore:1)", generated="meson.build:3 (`custom_target` `x`)")
    config = _config(generated="ignore")
    payload = {"claims": [held], "scan_config": config}
    block = apply_baseline(payload, {"claims": [_claim("fail")], "scan_config": dict(config)}, "base.json")
    assert (block["fixed"], block.get("demoted"), block.get("settings_changed")) == (1, 0, [])


def test_the_first_ignore_entry_that_matches_decides_whether_the_baseline_had_it():
    held = _claim("unresolved_ignored")
    old = _config(ignore=[{"pattern": "gen/*", "kind": None}])
    new = _config(ignore=[{"pattern": "other/*", "kind": None}, {"pattern": "gen/*", "kind": None}])
    block = apply_baseline({"claims": [held], "scan_config": new}, {"claims": [_claim("fail")], "scan_config": old}, "base.json")
    assert (block["fixed"], block.get("demoted")) == (1, 0)


def test_a_repaired_occurrence_stays_fixed_when_another_one_the_baseline_resolved_is_ignored_now():
    ignored = _claim("unresolved_ignored", line=2)
    new = _config(ignore=[{"pattern": "gen/*", "kind": None}])
    payload = {"claims": [_claim("ok"), ignored], "scan_config": new}
    baseline = {"claims": [_claim("fail"), _claim("ok", line=2)], "scan_config": _config()}
    block = apply_baseline(payload, baseline, "base.json")
    assert (block["fixed"], block.get("demoted")) == (1, 0)


@pytest.mark.parametrize("config", [{"ignore": 1}, {"ignore": ["x"]}, {"ignore": [{"pattern": "a", "kind": []}]}],
                         ids=["not-a-list", "entry-not-an-object", "kind-not-a-string"])
def test_a_baseline_whose_ignore_metadata_has_the_wrong_shape_is_an_input_error(tmp_path, capsys, config):
    root = _write(tmp_path / "r", {"AGENTS.md": AGENTS})
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"claims": [], "scan_config": config}), encoding="utf-8")
    args = build_parser().parse_args(["repo", "scan", str(root), "--baseline", str(base), "--json"])
    with pytest.raises(InputError, match="scan_config.ignore must be a list of objects"):
        args.func(args)


def test_the_console_line_adds_demoted_only_above_zero():
    block = {"source": "b.json", "known": 0, "new": 0, "fixed": 2}
    assert _baseline_lines({**block, "demoted": 1}) == ["  baseline b.json: 0 new fail, 0 known, 2 fixed, 1 demoted"]
    assert _baseline_lines({**block, "demoted": 0}) == ["  baseline b.json: 0 new fail, 0 known, 2 fixed"]
