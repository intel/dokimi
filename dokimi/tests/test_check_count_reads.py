# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""scripts/check_count_reads.py: an ``int(x)`` of a value that may come from a parsed result fails past its baseline (#2006)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_count_reads as ccr  # noqa: E402 - the script is imported by path


def _tree(tmp_path: Path, rel: str, src: str) -> Path:
    path = tmp_path / "dokimi" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(src, encoding="utf-8")
    return path


@pytest.mark.parametrize("src, expected", [
    ("n = int(agent.get('n_tokens'))\n", [1]),
    ("n = int(value)\n", [1]),
    ("n = int(a['x']) + int(b['y'])\n", [1, 1]),
    ("n = int(a['x'])\nm = int(b['y'])\n", [1, 2]),
    ("n = int(len(x))\nm = int(0)\nk = int(m.group(1))\n", []),
    ("n = int(value, 16)\n", []),
    ("n = int(value)  # count-ok: a port the proxy parsed\n", []),
    ("n = int(value)  # count-ok:\n", [1]),
    ("n = int(value)\ntext = '# count-ok: not a comment'\n", [1]),
    ("n = float(value)\nm = x.int(value)\n", []),
])
def test_int_of_a_value_that_may_be_parsed_is_flagged(tmp_path, src, expected):
    assert ccr.sites(_tree(tmp_path, "harnesses/m.py", src)) == expected


def test_scan_reads_the_harnesses_and_llm_cli_only(tmp_path):
    src = "n = int(value)\n"
    _tree(tmp_path, "harnesses/a.py", src)
    _tree(tmp_path, "harnesses/sub/b.py", src)
    _tree(tmp_path, "llm_cli.py", src)
    _tree(tmp_path, "metrics/c.py", src)
    _tree(tmp_path, "llm_cli_extra.py", src)
    assert ccr.scan(tmp_path) == {"dokimi/harnesses/a.py": [1], "dokimi/harnesses/sub/b.py": [1], "dokimi/llm_cli.py": [1]}


def test_the_remedy_names_the_reader_that_exists():
    from dokimi.harnesses import claude_json

    _, _, fix = ccr.describe("dokimi/harnesses/m.py", 1)
    assert "harnesses/claude_json._count" in fix
    assert callable(claude_json._count)


def test_a_new_site_reaches_the_gardening_report(tmp_path, monkeypatch):
    """The step writes its result under the name the report and the PR comment know it by."""
    import json

    import ratchet_report

    _tree(tmp_path, "harnesses/m.py", "n = int(value)\nm = int(other)\n")
    baseline = tmp_path / "b.json"
    baseline.write_text(json.dumps({"dokimi/harnesses/m.py": 1}), encoding="utf-8")
    monkeypatch.setenv("RATCHET_RESULTS", str(tmp_path / "results"))
    assert ccr.main(["--root", str(tmp_path), "--baseline", str(baseline)]) == 1
    saved = json.loads((tmp_path / "results" / "count_reads.json").read_text(encoding="utf-8"))
    assert "count_reads" in ratchet_report.CHECKS and saved["check"] == "count_reads"
    assert [(n["path"].endswith("dokimi/harnesses/m.py"), n["line"]) for n in saved["new"]] == [(True, 2)]


def test_the_ci_step_records_its_result_before_the_report_reads_it():
    """The step has ``RATCHET_RESULTS`` and runs before ``Gardening checks report``, which reads that directory."""
    text = (SCRIPTS.parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = text.index("- name: Count reads")
    report = text.index("- name: Gardening checks report")
    assert step < report
    assert "RATCHET_RESULTS" in text[step:text.index("run:", step)]


@pytest.mark.timeout(120)
def test_the_repository_baseline_passes_on_this_tree():
    done = subprocess.run([sys.executable, str(SCRIPTS / "check_count_reads.py")], cwd=SCRIPTS.parent,
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
