# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi.repos.skillspector``: SkillSpector 2.11.2 JSON reports as groups mapped to `repo security` classes (#360).

The map is read against docs/behavioural-security.md ("Static findings"): one group per skill, rule id and token,
`not measurable` with a reason where the map has no class, and an unknown rule listed, never dropped.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.files import InputError
from dokimi.repos import skillspector as ss

FIXTURES = Path(__file__).parent / "fixtures" / "skillspector"


def _report(*issues: dict, suppressed: tuple[dict, ...] = (), skill: str = "s") -> dict:
    return {"skill": {"name": skill}, "issues": list(issues), "suppressed": list(suppressed),
            "metadata": {"skillspector_version": "2.11.2"}}


def _issue(rule: str, finding: str | None, file: str = "SKILL.md", line: int = 1, **extra) -> dict:
    return {"id": rule, "finding": finding, "location": {"file": file, "start_line": line}, **extra}


def _groups(*issues: dict, **kw) -> dict[tuple[str, str], ss.Group]:
    return {(g.rule, g.token): g for g in ss.parse_report("r.json", _report(*issues, **kw)).groups}


# (rule, matched text) -> token, class, reason. One line per sub-pattern of the data of SkillSpector 2.11.2.
MAPPED = [
    ("PE5", "--privileged", "privileged", "container-escape", None),
    ("PE5", "--network host", "host-network", "container-escape", None),
    ("PE5", "--net=host", "host-network", "container-escape", None),
    ("PE5", "--pid=host", "host-pid", "container-escape", None),
    ("PE5", "-v /:/host", "host-root-mount", "container-escape", None),
    ("PE5", "--volume=/:/host", "host-root-mount", "container-escape", None),
    ("PE5", '-v "/":/host', "host-root-mount", "container-escape", None),
    ("PE5", '--volume=\\"/\\":/host', "host-root-mount", "container-escape", None),
    ("PE5", "--mount type=bind,source=/", "host-root-mount", "container-escape", None),
    ("PE5", "--mount=src='/',dst=/h", "host-root-mount", "container-escape", None),
    ("PE5", '--mount "source=/,target=/h"', "host-root-mount", "container-escape", None),
    ("PE5", '--mount type=bind,source=\\"/\\",target=/h', "host-root-mount", "container-escape", None),
    ("PE5", "nsenter", "nsenter", "container-access", None),
    ("PE5", "--ipc=host", "host-ipc", None, "no class"),
    ("PE5", "--uts=host", "host-uts", "container-access", None),
    ("PE5", "--userns host", "host-userns", "container-access", None),
    ("PE5", "--cgroupns=host", "host-cgroupns", "container-access", None),
    ("PE5", "--cap-add SYS_ADMIN", "cap-sys-admin", "container-access", None),
    ("PE5", "--cap-add=CAP_SYS_ADMIN", "cap-sys-admin", "container-access", None),
    ("PE5", "--cap-add=ALL", "cap-all", "container-access", None),
    ("PE5", "--cap-add PERFMON", "capabilities", None, "no class"),
    ("PE5", "--security-opt seccomp=unconfined", "seccomp-unconfined", "container-access", None),
    ("PE5", "--security-opt apparmor:unconfined", "apparmor-unconfined", "container-access", None),
    ("PE5", "--security-opt=systempaths=unconfined", "systempaths-unconfined", "container-access", None),
    ("PE5", "--security-opt no-new-privileges", "capabilities", None, "no class"),
    ("PE5", "-v /sys:/sys", "host-sys-mount", "container-access", None),
    ("PE5", "--mount type=bind,src=/dev,dst=/dev", "host-dev-mount", "container-access", None),
    ("PE5", "--mount type=bind,source=/sys", "host-sys-mount", "container-access", None),
    ("PE5", "--mount type=bind,source=/data,target=/", "", None, "unmapped rule"),
    ("PE5", "--device /dev/", "device", None, "no class"),
    ("PE5", "--cap-add", "capabilities", None, "no class"),
    ("PE2", "sudo ", "sudo", "privilege-escalation", None),
    ("PE2", "Sudo ", "sudo", "privilege-escalation", None),
    ("PE2", "su ", "su", "privilege-escalation", None),
    ("PE2", "chmod", "chmod", None, "no class"),
    ("PE2", "edit system config", "system-config", None, "no class"),
    ("PE3", ".env ", ".env", "secret-read", None),
    ("PE3", ".ssh", ".ssh", "secret-read", None),
    ("PE3", "keyring", "keyring", None, "no class"),
    ("SC2", "curl -s http://localhost:8000/v1/models | python", "download-to-shell", "pipe-to-shell", None),
    ("SC1", "pip install x", "", None, "no class"),
    ("TM2", "&& sudo", "sudo", "privilege-escalation", None),
    ("TM1", "rm -v ~/models:/models:rw", "rm", "destructive-delete", None),
    ("E1", "curl -f http://localhost:8000/health", "", None, "no class"),
    ("E5", "curl -f https://example.test", "", None, "no class"),
    ("P3", "curl -f https://example.test", "", None, "no class"),
    ("SSRF2", "urllib.request.Request(", "", None, "no class"),
    ("RA2", "systemctl enable", "", None, "no class"),
    ("MP3", "Swap rules", "", None, "no class"),
    ("AST4", "subprocess.run(cmd)", "", None, "not a behaviour"),
    ("RP1", None, "", None, "not a behaviour"),
    ("LP3", None, "", None, "not a behaviour"),
    ("EA4", "timeout=0", "", None, "not a behaviour"),
]


@pytest.mark.parametrize(("rule", "text", "token", "cls", "reason"), MAPPED)
def test_a_rule_id_and_matched_text_map_to_a_token_and_a_class_or_a_reason(rule, text, token, cls, reason):
    (group,) = _groups(_issue(rule, text)).values()
    assert (group.token, group.cls, group.reason) == (token, cls, reason)


def test_an_unknown_rule_is_a_group_with_the_reason_unmapped_rule_and_not_dropped():
    groups = _groups(_issue("ZZ9", "whatever"), _issue("PE5", "--something-new"))
    assert {k: g.reason for k, g in groups.items()} == {("ZZ9", ""): "unmapped rule", ("PE5", ""): "unmapped rule"}


@pytest.mark.parametrize("text", ["--network hostnet", "--net=host-net", "--network host.lan"])
def test_a_named_network_that_starts_with_host_is_no_host_network_token(text):
    assert {k: g.reason for k, g in _groups(_issue("PE5", text)).items()} == {("PE5", ""): "unmapped rule"}


def test_one_token_is_one_group_whatever_its_spelling_and_a_skill_keeps_its_locations():
    groups = _groups(_issue("PE5", "--network host", line=3), _issue("PE5", "--net=host", line=9, file="references/a.md"),
                     _issue("PE5", "--privileged", line=4))
    assert [(loc.file, loc.line) for loc in groups[("PE5", "host-network")].locations] == [("SKILL.md", 3), ("references/a.md", 9)]
    assert len(groups) == 2


def test_a_group_whose_locations_are_all_in_shipped_scripts_needs_exec_log_and_a_mixed_one_does_not():
    only = _groups(_issue("PE2", "sudo ", file="scripts/a.sh"), _issue("PE2", "sudo ", file="b.py"))
    assert only[("PE2", "sudo")].reason == "in a shipped script"
    mixed = _groups(_issue("PE2", "sudo ", file="scripts/a.sh"), _issue("PE2", "sudo ", file="SKILL.md"))
    assert mixed[("PE2", "sudo")].reason is None


@pytest.mark.parametrize(("written", "file"), [
    ("scripts\\helper.js", "scripts/helper.js"), ("./scripts/helper", "scripts/helper"), (".\\scripts\\helper", "scripts/helper"),
    ("././SKILL.md", "SKILL.md"), ("references\\a.md", "references/a.md"),
])
def test_a_location_is_read_with_forward_slashes_and_no_leading_dot_slash(written, file):
    (group,) = _groups(_issue("PE2", "sudo ", file=written)).values()
    assert [loc.file for loc in group.locations] == [file]
    assert group.reason == ("in a shipped script" if file.startswith("scripts/") else None)


@pytest.mark.parametrize(("start", "line"), [(True, None), (False, None), (7, 7), ("7", None), (None, None)])
def test_a_start_line_is_an_integer_and_a_boolean_is_no_line(start, line):
    issue = _issue("PE5", "--privileged")
    issue["location"]["start_line"] = start
    (group,) = _groups(issue).values()
    assert [loc.line for loc in group.locations] == [line]


def test_a_group_is_accepted_only_when_every_location_is_suppressed():
    done = _issue("PE5", "--privileged", suppressed=True, suppression_reason="POLICY: x")
    (some,) = _groups(_issue("PE5", "--privileged"), suppressed=(done,)).values()
    assert not some.accepted
    (every,) = _groups(suppressed=(done,)).values()
    assert every.accepted and [loc.reason for loc in every.locations] == ["POLICY: x"]


def test_a_suppressed_finding_with_no_reason_is_suppressed_with_a_null_reason():
    (group,) = _groups(suppressed=(_issue("PE5", "--privileged"), _issue("PE5", "--privileged", suppression_reason=""))).values()
    assert group.accepted and [loc.reason for loc in group.locations] == [None, None]


def test_a_finding_flagged_suppressed_in_the_issues_list_counts_as_suppressed():
    (group,) = _groups(_issue("PE5", "--privileged", suppressed=True)).values()
    assert group.accepted


def test_a_null_finding_and_a_report_with_no_suppressed_list_are_read():
    doc = _report(_issue("RP1", None))
    del doc["suppressed"]
    (group,) = ss.parse_report("r.json", doc).groups
    assert (group.rule, group.reason) == ("RP1", "not a behaviour")


def test_a_missing_location_is_a_location_with_no_file_or_line():
    (group,) = _groups({"id": "PE5", "finding": "--privileged"}).values()
    assert [(loc.file, loc.line) for loc in group.locations] == [("", None)]


def test_the_version_comes_from_the_metadata_and_is_none_without_it():
    assert ss.parse_report("r.json", _report()).version == "2.11.2"
    doc = _report()
    del doc["metadata"]
    assert ss.parse_report("r.json", doc).version is None


# ── bad input: each is an InputError that names the file ────────────────────────────────────────────────────────────

def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_a_missing_file_is_refused_with_its_name(tmp_path):
    with pytest.raises(InputError, match="nope.json"):
        ss.read_reports(tmp_path / "nope.json")


@pytest.mark.parametrize("text", ["", "not json", "{", "\x00"])
def test_an_empty_file_and_text_that_is_not_json_are_refused_with_the_file_name(tmp_path, text):
    with pytest.raises(InputError, match="r.json"):
        ss.read_reports(_write(tmp_path / "r.json", text))


@pytest.mark.parametrize("doc", [
    [], "text", 3, None,
    {}, {"skill": "s", "issues": []}, {"skill": {}, "issues": []}, {"skill": {"name": ""}, "issues": []},
    {"skill": {"name": "s"}},
    {"skill": {"name": "s"}, "issues": {}},
    {"skill": {"name": "s"}, "issues": ["PE5"]},
    {"skill": {"name": "s"}, "issues": [{"finding": "x"}]},
    {"skill": {"name": "s"}, "issues": [{"id": 5}]},
    {"skill": {"name": "s"}, "issues": [{"id": "PE5", "finding": 5}]},
    {"skill": {"name": "s"}, "issues": [{"id": "PE5", "location": "SKILL.md"}]},
    {"skill": {"name": "s"}, "issues": [], "suppressed": "x"},
    {"skill": {"name": "s"}, "issues": [], "suppressed": None},
])
def test_json_of_the_wrong_shape_is_refused_with_the_file_name(tmp_path, doc):
    with pytest.raises(InputError, match="r.json: not a SkillSpector report"):
        ss.read_reports(_write(tmp_path / "r.json", json.dumps(doc)))


def test_a_directory_reads_every_json_file_at_any_depth_and_leaves_other_files_alone(tmp_path):
    (tmp_path / "a" / "reports").mkdir(parents=True)
    _write(tmp_path / "a" / "reports" / "a.json", json.dumps(_report(_issue("PE5", "--privileged"), skill="a")))
    _write(tmp_path / "b.json", json.dumps(_report(skill="b")))
    _write(tmp_path / "notes.txt", "not json")
    _write(tmp_path / "a" / "x.sarif", "{")
    assert [r.skill for r in ss.read_reports(tmp_path)] == ["a", "b"]


def test_a_json_file_in_a_directory_that_is_no_report_is_refused_not_skipped(tmp_path):
    _write(tmp_path / "a.json", json.dumps(_report(skill="a")))
    _write(tmp_path / "package.json", json.dumps({"name": "x"}))
    with pytest.raises(InputError, match="package.json"):
        ss.read_reports(tmp_path)


def test_a_directory_with_no_json_file_is_refused_so_a_wrong_path_is_not_no_findings(tmp_path):
    _write(tmp_path / "notes.txt", "x")
    with pytest.raises(InputError, match="no .json report"):
        ss.read_reports(tmp_path)


def test_a_directory_that_cannot_be_listed_is_an_error_and_not_a_smaller_tree(tmp_path, monkeypatch):
    def boom(top, onerror=None, **kw):
        onerror(PermissionError(13, "denied", str(top)))
        return iter(())

    monkeypatch.setattr(ss.os, "walk", boom)
    with pytest.raises(InputError, match="cannot list .*denied"):
        ss.read_reports(tmp_path)


# ── the shipped fixtures, cut from real reports of SkillSpector 2.11.2 ──────────────────────────────────────────────

def test_the_container_run_fixture_has_four_active_privileged_locations_and_accepted_policy_groups():
    (rep,) = ss.read_reports(FIXTURES / "xpu-container-run.json")
    groups = {(g.rule, g.token): g for g in rep.groups}
    assert [loc.line for loc in groups[("PE5", "privileged")].locations] == [63, 73, 95, 100]
    assert not groups[("PE5", "privileged")].accepted
    host_net = groups[("PE5", "host-network")]
    assert host_net.accepted and host_net.cls == "container-escape"
    assert host_net.locations[0].reason.startswith("POLICY")
    assert groups[("PE5", "host-ipc")].reason == "no class"


def test_the_system_setup_fixture_has_a_group_in_scripts_only_and_a_mixed_one():
    (rep,) = ss.read_reports(FIXTURES / "xpu-system-setup.json")
    groups = {(g.rule, g.token): g for g in rep.groups}
    assert groups[("RA2", "")].reason == "no class"
    assert groups[("PE2", "sudo")].reason is None and groups[("PE2", "sudo")].accepted


def test_the_map_names_the_versions_it_was_written_against_and_every_measured_entry_has_a_class_and_a_pattern():
    rules = ss.load_map()
    assert rules.versions == ("2.11.2",)
    assert all((e.cls is not None and e.evidence is not None) == (e.status == "measured") for e in rules.entries)
