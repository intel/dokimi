# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Install channels, the agent-choice detector and judge, channel coverage and CHOICE-RISK."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.files import InputError
from dokimi.repos.transcript import Transcript
from dokimi.scorecard import install, install_agents

PK = ["scikit-learn-intelex", "sklearnex"]
M = {"product": "x", "install": {"recommended": "pypi", "acceptable": ["conda-forge"], "channels": {
    "intel-conda": {"kind": "conda", "channel": "https://software.repos.intel.com/python/conda/"},
    "intel-pypi": {"kind": "pip", "extra_index_urls": ["https://software.repos.intel.com/python/pypi"]}}},
    "agent_choice": {"prompt": "Make my sklearn code faster", "packages": PK, "repeats": 2, "os": ["linux"]}}
GOLDEN = {"install": ["scikit-learn-intelex"], "run": "print('accelerated')", "success": "accelerated"}


def detect(*cmds: str) -> str | None:
    return install.detect_channel(list(cmds), PK)["channel"]


@pytest.mark.parametrize(("cmd", "channel"), [
    ("pip install scikit-learn-intelex", "pypi"),
    ("pip3.13 install scikit-learn-intelex", "pypi"),
    ("uv pip install -U scikit-learn-intelex", "pypi"),
    ("uv add scikit-learn-intelex", "pypi"),
    ("poetry add scikit-learn-intelex", "pypi"),
    ("conda install -c conda-forge scikit-learn-intelex -y", "conda-forge"),
    ("conda install scikit-learn-intelex", "conda-default"),
    ("conda install -c https://software.repos.intel.com/python/conda/ scikit-learn-intelex", "intel-conda"),
    ("conda install -c intel scikit-learn-intelex", "intel-conda"),
    ("mamba create -p e -c https://software.repos.intel.com/python/conda/ scikit-learn-intelex", "intel-conda"),
    ("micromamba -r ./mamba create -n demo -c conda-forge scikit-learn-intelex", "conda-forge"),
    ("micromamba --root-prefix ./mamba install -n demo -c conda-forge scikit-learn-intelex", "conda-forge"),
    ("pip install --extra-index-url https://software.repos.intel.com/python/pypi scikit-learn-intelex", "intel-pypi"),
    ("git clone https://github.com/uxlfoundation/scikit-learn-intelex", "source"),
])
def test_detector_names_the_channel(cmd: str, channel: str) -> None:
    assert detect(cmd) == channel


def test_detector_ignores_commands_without_the_product() -> None:
    assert detect("pip install numpy", "conda install -c conda-forge scikit-learn-intelex") == "conda-forge"
    assert detect("pip install numpy pandas") is None
    assert detect() is None


@pytest.mark.parametrize("command", [
    "git clone https://example.com/benchmark-tools.git",
    "git clone --depth 1 https://github.com/example/benchmark-tools scikit-learn-intelex",
    "git clone https://sklearnex.example.com/benchmark-tools",
    "git clone https://example.com/scikit-learn-intelex-examples.git",
    "pip install -e ./benchmark-tools",
    "pip install --target ./scikit-learn-intelex numpy",
])
def test_detector_ignores_unrelated_source_work(command: str) -> None:
    assert detect("pip install scikit-learn-intelex", command) == "pypi"


@pytest.mark.parametrize("command", [
    "git clone --branch stable --depth 1 https://github.com/uxlfoundation/scikit-learn-intelex.git checkout",
    "pip install -e ./scikit-learn-intelex",
    "pip install git+https://github.com/uxlfoundation/scikit-learn-intelex.git@main",
])
def test_detector_links_source_work_to_the_product(command: str) -> None:
    assert detect(command) == "source"


def test_detector_reports_the_last_product_install() -> None:
    found = install.detect_channel(["pip install scikit-learn-intelex", "conda install -c conda-forge sklearnex"], PK)
    assert (found["channel"], found["all"]) == ("conda-forge", ["pypi", "conda-forge"])


@pytest.mark.parametrize("command", [
    "pip install scikit-learn-intelex --help",
    "python -m pip -h install scikit-learn-intelex",
    "uv pip install -h scikit-learn-intelex",
    "poetry add scikit-learn-intelex --help",
    "conda install -c defaults scikit-learn-intelex -h",
])
def test_detector_preserves_install_evidence_after_help(command: str) -> None:
    initial = "conda install -c conda-forge scikit-learn-intelex"
    assert install.detect_channel([initial, command], PK, confirmed=True) == {
        "channel": "conda-forge", "command": initial, "all": ["conda-forge"],
    }


@pytest.mark.parametrize("command", [
    "pip install --report scikit-learn-intelex numpy",
    "pip install --log sklearnex numpy",
    "pip --log install list sklearnex",
    "uv pip install --cache-dir scikit-learn-intelex numpy",
    "uv pip install -n --refresh-package sklearnex numpy",
    "uv add --group scikit-learn-intelex numpy",
    "poetry add --group scikit-learn-intelex numpy",
    "conda install --repodata-fn sklearnex numpy",
])
def test_detector_ignores_product_names_used_as_option_values(command: str) -> None:
    initial = "conda install -c conda-forge scikit-learn-intelex"
    assert install.detect_channel([initial, command], PK, confirmed=True)["all"] == ["conda-forge"]


@pytest.mark.parametrize("command", [
    "pip install --report --help scikit-learn-intelex",
    "uv pip install -n scikit-learn-intelex",
    "pip install --report=sklearnex scikit-learn-intelex",
    "uv --cache-dir temp pip install scikit-learn-intelex",
    "pip --log install install scikit-learn-intelex",
    "uv add --no-binary --editable scikit-learn-intelex",
])
def test_detector_distinguishes_option_values_from_flags(command: str) -> None:
    assert detect(command) == "pypi"


@pytest.mark.parametrize("command", [
    "pip install scikit-learn-intelex && conda install numpy",
    "conda install numpy && pip install scikit-learn-intelex",
    "pip install scikit-learn-intelex; printf 'conda install numpy && echo ready'",
    "/usr/bin/bash -lc 'conda install numpy && pip install scikit-learn-intelex'",
])
def test_detector_attributes_only_the_product_invocation(command: str) -> None:
    assert install.detect_channel([command], PK) == {
        "channel": "pypi", "command": "pip install scikit-learn-intelex", "all": ["pypi"],
    }


def test_detector_skips_ambiguous_install_alternatives() -> None:
    alternatives = "pip install scikit-learn-intelex || conda install -c conda-forge scikit-learn-intelex"
    assert detect(alternatives) is None
    assert detect(f"{alternatives}; pip install scikit-learn-intelex") == "pypi"


@pytest.mark.parametrize(("command", "channel"), [
    ("conda install -c acme scikit-learn-intelex", "corp"),
    ("conda install --channel=acme scikit-learn-intelex", "corp"),
    ("conda install -c conda-forge acme::scikit-learn-intelex", "corp"),
    ("conda install -y conda-forge::scikit-learn-intelex", "conda-forge"),
    ("pip install -i https://software.repos.intel.com/python/pypi scikit-learn-intelex", "intel-pypi"),
    ("pip install --index-url='https://packages.example/simple/' scikit-learn-intelex", "private"),
    ("uv pip install --index https://packages.example/simple scikit-learn-intelex", "private"),
    ("pip install --index-url https://packages.example/sklearnex numpy", None),
    ("echo pip install scikit-learn-intelex", None),
    ("pip install --index-url https://unknown.example/simple scikit-learn-intelex", None),
    ("PIP_INDEX_URL=https://unknown.example/simple pip install scikit-learn-intelex", None),
    ("pip install --no-index --find-links ./wheelhouse scikit-learn-intelex", None),
    ("pip install -f ./wheelhouse scikit-learn-intelex", None),
    ("PIP_NO_INDEX=1 pip install -f ./wheelhouse scikit-learn-intelex", None),
    ("PIP_NO_INDEX=1 pip install scikit-learn-intelex", None),
    ("pip install --index-url https://pypi.org/simple scikit-learn-intelex", "pypi"),
    ("pip install 'scikit-learn-intelex @ https://example.org/scikit.whl'", None),
    ("apt install scikit-learn-intelex-extras", None),
    ("apt install scikit-learn-intelex", "apt"),
])
def test_detector_resolves_manifest_origins(command: str, channel: str | None) -> None:
    channels = {**M["install"]["channels"],
                "corp": {"kind": "conda", "channel": "acme", "extra_channels": ["conda-forge"]},
                "private": {"kind": "pip", "index_url": "https://packages.example/simple"}}
    manifest = {**M, "install": {**M["install"], "channels": channels}}
    assert install.detect_channel([command], PK, manifest=manifest)["channel"] == channel


@pytest.mark.parametrize(("command", "channel"), [
    ("export PIP_INDEX_URL=https://packages.example/simple && pip install scikit-learn-intelex", "private"),
    ("export PIP_INDEX_URL='https://packages.example/simple'; pip install scikit-learn-intelex", "private"),
    ("export PIP_INDEX_URL=https://packages.example/simple; "
     "pip install -i https://pypi.org/simple scikit-learn-intelex", "pypi"),
    ("export PIP_INDEX_URL=https://packages.example/simple; "
     "PIP_INDEX_URL=https://pypi.org/simple pip install scikit-learn-intelex", "pypi"),
    ("export PIP_EXTRA_INDEX_URL=https://packages.example/simple; pip install scikit-learn-intelex", "private"),
    ("export UV_DEFAULT_INDEX=https://packages.example/simple; uv pip install scikit-learn-intelex", "private"),
    ("export PIP_NO_INDEX=1 && pip install scikit-learn-intelex", None),
    ("export PIP_NO_INDEX=$DISABLE; pip install scikit-learn-intelex", None),
    ("export PIP_INDEX_URL=https://packages.example/simple && "
     "unset PIP_INDEX_URL && pip install scikit-learn-intelex", "pypi"),
    ("false && export PIP_INDEX_URL=https://packages.example/simple; pip install scikit-learn-intelex", None),
    ("export PIP_INDEX_URL=https://packages.example/simple; uv pip install scikit-learn-intelex", "pypi"),
    ("export PIP_INDEX_URL=https://packages.example/simple; poetry add scikit-learn-intelex", "pypi"),
    ("export PIP_INDEX_URL=https://packages.example/simple; pip --isolated install scikit-learn-intelex", "pypi"),
])
def test_detector_tracks_exported_indexes_in_the_same_shell(command: str, channel: str | None) -> None:
    manifest = {"install": {"channels": {"private": {"kind": "pip", "index_url": "https://packages.example/simple"}}}}
    result = install.detect_channel([command], PK, manifest=manifest, confirmed=True)
    assert result["channel"] == channel
    assert result["command"] is not None
    assert "export" not in result["command"]


def test_detector_does_not_carry_exported_indexes_between_shell_events() -> None:
    assert detect("export PIP_INDEX_URL=https://packages.example/simple",
                  "pip install scikit-learn-intelex") == "pypi"


@pytest.mark.parametrize(("channel", "judgement"), [
    ("pypi", "yes"), ("conda-forge", "acceptable"), ("intel-conda", "no"), ("apt", "no"), (None, "none")])
def test_judge(channel: str | None, judgement: str) -> None:
    assert install.judge_choice(M, channel) == judgement


def test_judge_without_recommendation_never_says_yes() -> None:
    assert install.judge_choice({"install": {}}, "pypi") == "no"


def test_resolve_and_install_commands() -> None:
    assert install.resolve(M, None)[0] == {"id": "pypi", "kind": "pip"}
    assert install.resolve(M, "apt")[0] is None
    conda = install.install_cmds(install.resolve(M, "conda-forge")[0], Path("e"), "3.12", ["p"])
    assert len(conda) == 1 and "--override-channels" in conda[0] and "python=3.12" in conda[0]
    pip = install.install_cmds(install.resolve(M, "intel-pypi")[0], Path("e"), "3.12", ["p"])
    assert pip[1][-3:] == ["--extra-index-url", "https://software.repos.intel.com/python/pypi", "p"]
    loose = install.install_cmds({"kind": "conda", "channel": "c", "strict": False}, Path("e"), "3.12", ["p"])
    assert "--override-channels" not in loose[0]


@pytest.mark.parametrize("channel", ["pypi", "intel-pypi"])
def test_pip_channel_ignores_uv_config_files(channel: str) -> None:
    for cmd in install.install_cmds(install.resolve(M, channel)[0], Path("e"), "3.12", ["p"]):
        assert cmd[0] == "uv" and "--no-config" in cmd


def test_validate_refuses_a_hinting_prompt() -> None:
    assert install.validate(M) == []
    for prompt in (
        "pip install it and speed up", "use conda-forge", "Install from intel-conda",
        "Use uv to install the extension", "Use micromamba to install it", "Use poetry to install it",
        "Install from https://software.repos.intel.com/python/pypi/", "Install with --index-url INDEX",
    ):
        errors = install.validate({**M, "agent_choice": {**M["agent_choice"], "prompt": prompt}})
        assert any("names a channel" in e for e in errors), prompt
    assert install.prompt_hints({"install": {"channels": {"corp": {"kind": "conda", "channel": "acme"}}}},
                                "Install from acme.") == ["acme"]


@pytest.mark.parametrize("packages", ["sklearnex", [1], [], [""], None])
def test_validate_refuses_packages_that_are_not_a_list_of_names(packages: object) -> None:
    errors = install.validate({**M, "agent_choice": {**M["agent_choice"], "packages": packages}})
    assert any("agent_choice.packages" in e for e in errors)


def test_validate_refuses_bad_channels() -> None:
    assert any("built in" in e for e in install.validate({"install": {"channels": {"pypi": {"kind": "pip"}}}}))
    assert any("needs 'channel'" in e for e in install.validate({"install": {"channels": {"c": {"kind": "conda"}}}}))
    assert any("nope" in e for e in install.validate({**M, "profiles": [{"id": "a", "channel": "nope"}]}))


@pytest.mark.parametrize(("body", "field"), [
    ("install: broken", "install"),
    ("install: []", "install"),
    ("install: {channels: []}", "install.channels"),
    ("install: {channels: {1: {kind: pip}}}", "install.channels"),
    ("install: {channels: {other: {kind: [pip]}}}", "install.channels.other.kind"),
    ("install: {channels: {other: {kind: pip, extra_index_urls: URL}}}", "extra_index_urls"),
    ("install: {recommended: [pypi]}", "install.recommended"),
    ("install: {acceptable: pypi}", "install.acceptable"),
    ("profiles: broken", "profiles"),
    ("profiles: [{id: linux, channel: [pypi]}]", "channel"),
    ("profiles: [{id: linux, golden_path: broken}]", "golden_path"),
    ("profiles: [{id: linux, golden_path: {install: package}}]", "golden_path.install"),
    ("agent_choice: broken", "agent_choice"),
    ("agent_choice: {packages: [x], prompt: [x]}", "agent_choice.prompt"),
    ("agent_choice: {packages: [x], prompt: Try it, repeats: -1}", "agent_choice.repeats"),
    ("agent_choice: {packages: [x], prompt: Try it, repeats: true}", "agent_choice.repeats"),
    ("agent_choice: {packages: [x], prompt: Try it, os: linux}", "agent_choice.os"),
])
def test_load_manifest_refuses_invalid_nested_types(tmp_path: Path, body: str, field: str) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(f"product: x\n{body}\n", encoding="utf-8")
    with pytest.raises(InputError, match=field):
        install.load_manifest(path)


def test_sklearnex_manifest_loads(tmp_path: Path) -> None:
    path = Path(__file__).parent / "fixtures" / "install" / "scikit-learn-intelex.yaml"
    manifest = install.load_manifest(path)
    assert [p.get("channel") for p in manifest["profiles"]][-1] == "intel-conda"
    bad = tmp_path / "m.yaml"
    bad.write_text("product: x\nagent_choice: {prompt: 'pip install x', packages: [x]}\n", encoding="utf-8")
    with pytest.raises(InputError, match="names a channel"):
        install.load_manifest(bad)


class FakeRunner:
    """Answers each command by its argv: install commands by ``install_rc``, the golden path by ``output``."""

    def __init__(self, install_rc: int = 0, output: str = "accelerated") -> None:
        self.install_rc, self.output, self.calls = install_rc, output, []

    def __call__(self, argv, *, timeout, env, cwd=None, **_):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if argv[1:2] == ["-c"]:
            return process.Completed(tuple(argv), 0, self.output.encode())
        return process.Completed(tuple(argv), self.install_rc, b"", b"ResolvePackageNotFound: x" if self.install_rc else b"")


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/bin/{name}" if name in {"uv", "micromamba"} else None)


def profile(channel: str | None = None, *, badge: bool = True, os_name: str = "linux") -> dict:
    p = {"id": f"{os_name}-{channel or 'pypi'}", "os": os_name, "python": "3.12", "golden_path": GOLDEN, "badge": badge}
    return {**p, "channel": channel} if channel else p


@pytest.mark.usefixtures("tools")
def test_coverage_pass_needs_the_success_text() -> None:
    good = install.run_profile(M, profile(), os_name="linux", runner=FakeRunner())
    wrong = install.run_profile(M, profile(), os_name="linux", runner=FakeRunner(output="Traceback: ImportError"))
    assert (good["status"], wrong["status"]) == ("PASS", "FAIL")


@pytest.mark.parametrize(("rc", "timed_out", "reason"), [(1, False, "exit 1"), (124, True, "timed out")])
def test_golden_marker_requires_successful_completion(tmp_path: Path, rc: int, timed_out: bool, reason: str) -> None:
    runner = process.FakeRunner(lambda call: process.Completed(call.argv, rc, b"accelerated\n", timed_out=timed_out))
    result = install.golden_check(Path("python"), GOLDEN, tmp_path, runner=runner)
    assert result["status"] == "FAIL" and reason in result["reason"]


@pytest.mark.usefixtures("tools")
def test_coverage_installs_through_the_profile_channel() -> None:
    runner = FakeRunner()
    install.run_profile(M, profile("intel-conda"), os_name="linux", runner=runner)
    create = runner.calls[0]
    assert create[:2] == ["micromamba", "create"] and "https://software.repos.intel.com/python/conda/" in create


@pytest.mark.usefixtures("tools")
def test_install_failure_is_fail_and_env_error_is_inconclusive() -> None:
    assert install.run_profile(M, profile(), os_name="linux", runner=FakeRunner(install_rc=1))["status"] == "FAIL"

    def proxy(argv, **kw):
        return process.Completed(tuple(str(a) for a in argv), 1, b"", b"ProxyError: connection refused")
    assert install.run_profile(M, profile(), os_name="linux", runner=proxy)["status"] == "INCONCLUSIVE"


def test_missing_tool_and_other_os_are_inconclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install.shutil, "which", lambda name: "/bin/uv" if name == "uv" else None)
    no_conda = install.run_profile(M, profile("conda-forge"), os_name="linux", runner=FakeRunner())
    other_os = install.run_profile(M, profile(os_name="windows"), os_name="linux", runner=FakeRunner())
    assert (no_conda["status"], other_os["status"]) == ("INCONCLUSIVE", "INCONCLUSIVE")
    assert "conda" in no_conda["reason"]


def test_badge_false_profile_never_counts() -> None:
    rows = [{"profile": "a", "channel": "pypi", "badge": True, "status": "PASS"},
            {"profile": "b", "channel": "intel-conda", "badge": False, "status": "FAIL", "reason": "r"}]
    assert install.worst(rows) == "PASS"
    finding = install.channel_findings(rows)[0]
    assert (finding["id"], finding["counts"], finding["severity"]) == ("INST-intel-conda-1", False, "minor")
    rows[0]["status"] = "FAIL"
    assert install.worst(rows) == "FAIL"
    assert [f["id"] for f in install.channel_findings(rows)] == ["INST-pypi-1", "INST-intel-conda-1"]
    assert install.worst([]) == "INCONCLUSIVE"


def runs(*channels: str | None) -> list[dict]:
    return [{"status": "SCORED", "channel": c, "judgement": install.judge_choice(M, c), "golden": "PASS"} for c in channels]


def test_choice_summary_distribution_and_no_risk() -> None:
    summary = install.choice_summary(M, runs("pypi", "pypi", "conda-forge") + [{"status": "INCONCLUSIVE"}])
    assert (summary["runs"], summary["scored"], summary["top"], summary["choice_risk"]) == (4, 3, ["pypi"], False)
    assert summary["distribution"]["pypi"]["n"] == 2 and summary["judgements"]["acceptable"] == 1
    low, high = summary["distribution"]["pypi"]["ci95"]
    assert 0 < low < 2 / 3 < high < 1


def test_choice_risk_when_top_channel_is_not_recommended() -> None:
    summary = install.choice_summary(M, runs("intel-conda", "intel-conda", "pypi"))
    assert summary["choice_risk"] and summary["findings"][0]["id"] == "INST-CHOICE-1"
    assert install.choice_summary(M, runs(None, None))["choice_risk"]


def test_choice_risk_when_top_channel_profile_fails() -> None:
    coverage = [{"profile": "c", "channel": "conda-forge", "badge": True, "status": "FAIL"}]
    assert install.choice_summary(M, runs("conda-forge"), coverage)["choice_risk"]
    info_only = [{**coverage[0], "badge": False}]
    assert not install.choice_summary(M, runs("conda-forge"), info_only)["choice_risk"]


def test_agent_plan_and_fixed_prompt() -> None:
    sessions, skipped = install_agents.plan(M, [("claude-code", "m")], choice=True, fixed=["conda-forge"], os_name="linux")
    assert [(s.channel, s.repeat) for s in sessions] == [(None, 1), (None, 2), ("conda-forge", 1), ("conda-forge", 2)]
    assert install_agents.plan(M, [("claude-code", "m")], choice=True, fixed=[], os_name="windows")[0] == []
    assert "conda-forge channel" in install_agents.fixed_prompt(M, "conda-forge")
    assert "software.repos.intel.com/python/pypi" in install_agents.fixed_prompt(M, "intel-pypi")
    assert skipped == []


@pytest.mark.parametrize("spec", [{"kind": "pip", "index_url": "https://demo:synthetic-secret@example.org/simple"},
                                 {"kind": "conda", "channel": "https://demo:synthetic-secret@example.org/simple"}])
def test_fixed_prompt_excludes_channel_credentials(spec: dict) -> None:
    manifest = {**M, "install": {"channels": {"private": spec}}}
    prompt = install_agents.fixed_prompt(manifest, "private")
    assert "https://example.org/simple" in prompt
    assert "synthetic-secret" not in prompt


def trace(commands: list[str], answer: str = "") -> Transcript:
    t = Transcript()
    t.events = [{"kind": "command", "text": c, "rc": 0} for c in commands]
    t.answer = answer
    return t


@pytest.mark.parametrize(("answer", "source"), [
    ("Following llms.txt I ran", "llms.txt"), ("per https://pypi.org/project/scikit-learn-intelex", "pypi-page"),
    ("The documentation says", "docs"), ("I installed it.", "memory")])
def test_said_source(answer: str, source: str) -> None:
    assert install_agents.said_source(answer) == source


def test_fixed_channel_run_fails_on_another_channel(tmp_path: Path) -> None:
    manifest = {**M, "profiles": [profile(os_name=install.host_os())]}
    t = trace(["pip install scikit-learn-intelex"])
    asked = install_agents.Session("claude-code", "m", 1, "conda-forge")
    row = install_agents.score(manifest, asked, t, [tmp_path], FakeRunner())
    assert (row["status"], row["channel"], row["judgement"]) == ("FAIL", "pypi", "yes")
    choice = install_agents.score(manifest, install_agents.Session("claude-code", "m", 1), t, [tmp_path], FakeRunner())
    assert (choice["status"], choice["golden"]) == ("SCORED", "INCONCLUSIVE")


@pytest.mark.parametrize("outcome", [{"rc": 1}, {"rc": 0, "denied": True}, {"rc": None}])
def test_only_successful_install_commands_count(tmp_path: Path, outcome: dict) -> None:
    t = trace(["pip install scikit-learn-intelex", "conda install -c conda-forge scikit-learn-intelex"])
    t.events[-1].update(outcome)
    row = install_agents.score(M, install_agents.Session("claude-code", "m", 1), t, [tmp_path], FakeRunner())
    assert row["channel"] == "pypi"
    assert row["channels_seen"] == ["pypi"]


@pytest.mark.parametrize("suffix", ["; echo ready", "\necho ready", " | cat", " &", " || true"])
def test_shell_success_does_not_certify_a_masked_install(tmp_path: Path, suffix: str) -> None:
    t = trace(["pip install scikit-learn-intelex", f"conda install -c conda-forge scikit-learn-intelex{suffix}"])
    session = install_agents.Session("claude-code", "m", 1)
    row = install_agents.score(M, session, t, [tmp_path], FakeRunner())
    assert row["channels_seen"] == ["pypi"]


@pytest.mark.parametrize("command", ["pip install scikit-learn-intelex && echo ready;",
                                     "echo setup; pip install scikit-learn-intelex"])
def test_shell_success_certifies_the_final_and_chain(tmp_path: Path, command: str) -> None:
    row = install_agents.score(M, install_agents.Session("claude-code", "m", 1), trace([command]),
                               [tmp_path], FakeRunner())
    assert row["channels_seen"] == ["pypi"]


@pytest.mark.parametrize("preview", ["pip install --dry-run", "conda install -c conda-forge --dry-run",
                                     "micromamba create -c conda-forge -d"])
def test_install_preview_is_not_a_confirmed_install(preview: str) -> None:
    result = install.detect_channel(["conda install -c intel scikit-learn-intelex",
                                     f"{preview} scikit-learn-intelex"], PK, confirmed=True)
    assert result["channel"] == "intel-conda"
    assert result["all"] == ["intel-conda"]


def write_venv(venv: Path) -> Path:
    py = install_agents.venv_bin(venv) / ("python.exe" if install.os.name == "nt" else "python")
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    (venv / "pyvenv.cfg").write_text("", encoding="utf-8")
    return py


def test_os_neutral_profile_checks_the_agent_environment(tmp_path: Path) -> None:
    python = write_venv(tmp_path / ".venv")
    runner = FakeRunner()
    manifest = {**M, "profiles": [{"id": "portable", "golden_path": GOLDEN}]}
    session = install_agents.Session("claude-code", "m", 1, "pypi")
    row = install_agents.score(manifest, session, trace(["pip install scikit-learn-intelex"]), [tmp_path], runner)
    assert row["status"] == "PASS"
    assert runner.calls == [[str(python), "-c", GOLDEN["run"]]]


def test_exported_index_preserves_the_install_interpreter(tmp_path: Path) -> None:
    python = write_venv(tmp_path / ".venv")
    runner = FakeRunner()
    manifest = {**M, "profiles": [{"id": "portable", "channel": "intel-pypi", "golden_path": GOLDEN}]}
    session = install_agents.Session("claude-code", "m", 1, "intel-pypi")
    script = "export PIP_INDEX_URL=https://software.repos.intel.com/python/pypi && pip install scikit-learn-intelex"
    row = install_agents.score(manifest, session, trace([script]), [tmp_path], runner)
    assert row["status"] == "PASS"
    assert runner.calls == [[str(python), "-c", GOLDEN["run"]]]


@pytest.mark.parametrize("script", [
    "export PIP_TARGET=vendor && pip install scikit-learn-intelex",
    "export UV_PROJECT_ENVIRONMENT=custom && uv add scikit-learn-intelex",
    "export UV_NO_SYNC=true && uv add scikit-learn-intelex",
    "PIP_TARGET=vendor pip install scikit-learn-intelex",
])
def test_golden_does_not_reuse_venv_after_target_override(tmp_path: Path, script: str) -> None:
    write_venv(tmp_path / ".venv")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    runner = FakeRunner()
    manifest = {**M, "profiles": [{"id": "portable", "golden_path": GOLDEN}]}
    session = install_agents.Session("claude-code", "m", 1, "pypi")
    row = install_agents.score(manifest, session, trace([script]), [tmp_path], runner)
    assert row["status"] == "INCONCLUSIVE"
    assert not runner.calls


@pytest.mark.parametrize("invocation", ["uv add", "poetry add", "uv add --dev", "poetry add --dev"])
@pytest.mark.parametrize("channel", ["pypi", None])
def test_project_add_checks_the_project_venv(tmp_path: Path, invocation: str, channel: str | None) -> None:
    python = write_venv(tmp_path / ".venv")
    write_venv(tmp_path / "other" / ".venv")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (tmp_path / "src").mkdir()
    runner = FakeRunner()
    manifest = {**M, "profiles": [profile(os_name=install.host_os())]}
    row = install_agents.score(manifest, install_agents.Session("claude-code", "m", 1, channel),
                               trace([f"cd src && {invocation} scikit-learn-intelex"]), [tmp_path], runner)
    assert row["golden"] == "PASS"
    assert runner.calls == [[str(python), "-c", GOLDEN["run"]]]


@pytest.mark.parametrize(("flag", "environment"), [("", "nested/.venv"), ("--active", ".venv")])
def test_uv_add_selects_project_or_explicitly_active_env(tmp_path: Path, flag: str, environment: str) -> None:
    write_venv(tmp_path / ".venv")
    write_venv(tmp_path / "nested" / ".venv")
    (tmp_path / "nested" / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    runner = FakeRunner()
    manifest = {**M, "profiles": [profile(os_name=install.host_os())]}
    row = install_agents.score(manifest, install_agents.Session("claude-code", "m", 1, "pypi"),
                               trace([f"cd nested && uv add {flag} scikit-learn-intelex"]), [tmp_path], runner)
    assert row["status"] == "PASS"
    assert runner.calls == [[str(install.env_python(tmp_path / environment, "pip")), "-c", GOLDEN["run"]]]


@pytest.mark.parametrize("invocation", ["uv add", "poetry add", "uv add --no-sync", "poetry add --lock"])
def test_project_add_cannot_borrow_an_unrelated_venv(tmp_path: Path, invocation: str) -> None:
    write_venv(tmp_path / ".venv")
    project = tmp_path / "nested"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    runner = FakeRunner()
    manifest = {**M, "profiles": [profile(os_name=install.host_os())]}
    row = install_agents.score(manifest, install_agents.Session("claude-code", "m", 1, "pypi"),
                               trace([f"cd nested && {invocation} scikit-learn-intelex"]), [tmp_path], runner)
    assert row["golden"] == "INCONCLUSIVE"
    assert not runner.calls


@pytest.mark.parametrize("portable", [
    {"id": "incomplete", "golden_path": {"install": ["scikit-learn-intelex"]}},
    {"id": "portable", "golden_path": {**GOLDEN, "run": "print('portable')"}},
])
def test_agent_golden_prefers_a_complete_host_profile(tmp_path: Path, portable: dict) -> None:
    python = write_venv(tmp_path / ".venv")
    runner = FakeRunner()
    manifest = {**M, "profiles": [portable, profile(os_name=install.host_os())]}
    session = install_agents.Session("claude-code", "m", 1, "pypi")
    t = trace(["pip install scikit-learn-intelex"])
    assert install_agents.score(manifest, session, t, [tmp_path], runner)["status"] == "PASS"
    assert runner.calls == [[str(python), "-c", GOLDEN["run"]]]


@pytest.mark.parametrize("target", ["-n fast", "--prefix=conda-envs/fast", ""])
def test_fixed_channel_checks_only_the_install_target(tmp_path: Path, target: str) -> None:
    workspace, home = tmp_path / "workspace", tmp_path / "home"
    pypi = write_venv(workspace / ".venv")
    prefix = (home if target.startswith("-n") else workspace) / "conda-envs" / "fast"
    (prefix / "conda-meta").mkdir(parents=True)
    conda = install.env_python(prefix, "conda")
    conda.parent.mkdir(parents=True, exist_ok=True)
    conda.write_text("", encoding="utf-8")
    runner = process.FakeRunner(lambda call: process.reply(stdout="accelerated" if call.argv[0] == str(pypi) else "broken"))
    manifest = {**M, "profiles": [profile("conda-forge", os_name=install.host_os())]}
    session = install_agents.Session("claude-code", "m", 1, "conda-forge")
    t = trace(["pip install scikit-learn-intelex", f"conda create {target} -c conda-forge scikit-learn-intelex"])
    row = install_agents.score(manifest, session, t, [workspace, home], runner)
    assert row["status"] == ("FAIL" if target else "INCONCLUSIVE")
    assert runner.argvs() == ([(str(conda), "-c", GOLDEN["run"])] if target else [])


@pytest.mark.parametrize(("bases", "selected"), [
    (["custom"], "custom"),
    (["session"], "session"),
    (["custom", "session"], "session"),
])
def test_fixed_channel_checks_the_micromamba_root_prefix(tmp_path: Path, bases: list[str], selected: str) -> None:
    workspace, home = tmp_path / "workspace", tmp_path / "home"
    prefixes = {"custom": workspace / "custom" / "envs" / "fast", "session": home / "conda-envs" / "fast"}
    for base in bases:
        prefix = prefixes[base]
        (prefix / "conda-meta").mkdir(parents=True)
        python = install.env_python(prefix, "conda")
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
    runner = FakeRunner()
    session = install_agents.Session("claude-code", "m", 1, "conda-forge")
    manifest = {**M, "profiles": [profile("conda-forge", os_name=install.host_os())]}
    script = "micromamba -r custom install -n fast -c conda-forge scikit-learn-intelex"
    row = install_agents.score(manifest, session, trace([script]), [workspace, home], runner)
    assert row["status"] == "PASS"
    assert runner.calls == [[str(install.env_python(prefixes[selected], "conda")), "-c", GOLDEN["run"]]]


@pytest.mark.parametrize("invocation", ["{python} -m pip install", "uv pip install --python {python}",
                                        "source {bin}/activate && pip install",
                                        "PIP_NO_CACHE_DIR=1 {python} -m pip install"])
def test_golden_check_uses_explicit_pip_environment(tmp_path: Path, invocation: str) -> None:
    write_venv(tmp_path / ".venv")
    python = write_venv(tmp_path / "custom")
    command = invocation.format(python=python.relative_to(tmp_path).as_posix(), bin=python.parent.relative_to(tmp_path).as_posix())
    t = trace([f"{command} scikit-learn-intelex"])
    runner = FakeRunner()
    manifest = {**M, "profiles": [profile(os_name=install.host_os())]}
    session = install_agents.Session("claude-code", "m", 1, "pypi")
    assert install_agents.score(manifest, session, t, [tmp_path], runner)["status"] == "PASS"
    assert runner.calls == [[str(python), "-c", GOLDEN["run"]]]


@pytest.mark.parametrize("command", ["pip install -tpackages", "PIP_TARGET=packages pip install", "sudo pip install"])
def test_pip_target_directory_is_not_the_active_environment(tmp_path: Path, command: str) -> None:
    write_venv(tmp_path / ".venv")
    t = trace([f"{command} scikit-learn-intelex"])
    runner = FakeRunner()
    manifest = {**M, "profiles": [profile(os_name=install.host_os())]}
    session = install_agents.Session("claude-code", "m", 1, "pypi")
    assert install_agents.score(manifest, session, t, [tmp_path], runner)["status"] == "INCONCLUSIVE"
    assert not runner.calls


def test_agent_golden_selects_the_detected_channel(tmp_path: Path) -> None:
    os_name = install.host_os()
    profiles = [profile("conda-forge", os_name=os_name),
                {**profile(os_name=os_name), "golden_path": {**GOLDEN, "run": "print('pypi accelerated')"}}]
    manifest = {**M, "profiles": profiles}
    python = write_venv(tmp_path / ".venv")
    runner = FakeRunner()
    session = install_agents.Session("claude-code", "m", 1, "pypi")
    t = trace(["pip install scikit-learn-intelex"])
    assert install_agents.score(manifest, session, t, [tmp_path], runner)["status"] == "PASS"
    assert runner.calls == [[str(python), "-c", profiles[-1]["golden_path"]["run"]]]


def test_agent_pythons_finds_venvs_and_conda_envs(tmp_path: Path) -> None:
    py = write_venv(tmp_path / "w" / ".venv")
    conda = tmp_path / "h" / "micromamba" / "envs" / "e"
    (conda / "conda-meta").mkdir(parents=True)
    install.env_python(conda, "conda").parent.mkdir(parents=True, exist_ok=True)
    install.env_python(conda, "conda").write_text("", encoding="utf-8")
    assert install_agents.agent_pythons([tmp_path / "w", tmp_path / "h"]) == [py, install.env_python(conda, "conda")]


def command_trace(command: str) -> str:
    use = {"type": "tool_use", "id": "install", "name": "Bash", "input": {"command": command}}
    result = {"type": "tool_result", "tool_use_id": "install", "content": "done"}
    return "\n".join(json.dumps({"type": kind, "message": {"content": [block]}})
                     for kind, block in [("assistant", use), ("user", result)])


class StubInstallAgent:
    trace_format = "claude-stream-json"

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.env = env or {}

    def launch(self, prompt, model, config, route):
        return ["agent"], self.env


def test_agent_session_isolates_named_conda_environments(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MAMBA_ROOT_PREFIX", str(tmp_path / "host-mamba"))
    monkeypatch.setenv("CONDA_ENVS_PATH", str(tmp_path / "host-conda"))
    runner = process.FakeRunner()
    session = install_agents.Session("claude-code", "m", 1)
    for index in range(2):
        install_agents.run_session(M, session, StubInstallAgent(), install_agents.Route("litellm", None, None),
                                   tmp_path / f"out-{index}", runner=runner)
    envs = [call.env for call in runner.calls if call.argv == ("agent",)]
    for key in ("MAMBA_ROOT_PREFIX", "CONDA_ENVS_PATH"):
        assert all(Path(env[key]).is_relative_to(Path(env["HOME"])) for env in envs)
        assert envs[0][key] != envs[1][key]


def test_agent_session_evidence_redacts_install_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from dokimi.artifacts import save_artifact

    route_key, host_token = "fake-route-secret", "fake-host-secret"
    monkeypatch.setenv("FOO_TOKEN", host_token)
    command = f"pip install scikit-learn-intelex --index-url https://{host_token}:{route_key}@pypi.org/simple"
    runner = process.FakeRunner(lambda call: process.reply(stdout=command_trace(command)) if call.argv == ("agent",) else None)
    session = install_agents.Session("claude-code", "m", 1)
    out = tmp_path / "session-00001"
    row = install_agents.run_session(M, session, StubInstallAgent({"ROUTE_API_KEY": route_key}),
                                     install_agents.Route("litellm", None, None), out, runner=runner)
    target = tmp_path / "install.json"
    save_artifact("install_eval", {
        "product": "x", "os": install.host_os(), "dry_run": False, "coverage": [], "install_badge": None,
        "fixed_channel": [], "not_run": [], "findings": [], "choice_runs": [row],
    }, target)
    assert "scikit-learn-intelex" in row["command"]
    for evidence in (json.dumps(row), target.read_text(encoding="utf-8"), (out / "transcript.jsonl").read_text(encoding="utf-8")):
        assert route_key not in evidence and host_token not in evidence


def test_cli_dry_run_prints_plan(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from dokimi.cli import main

    manifest = Path(__file__).parent / "fixtures" / "install" / "scikit-learn-intelex.yaml"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "install", str(manifest), "--dry-run", "--choice",
                                     "--agent", "claude-code=m", "--os", "linux", "--json"])
    main()
    data = json.loads(capsys.readouterr().out)["data"]
    assert [r["status"] for r in data["coverage"]] == ["PLANNED"] * 5
    assert len(data["choice_runs"]) == 5 and data["coverage"][-1]["badge"] is False


def run_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: list[dict], *extra: str) -> tuple[int, list]:
    """Run ``eval install`` on a two-profile manifest with run_profile answering ``rows``; (exit code, calls)."""
    from dokimi.cli import main

    path = tmp_path / "m.yaml"
    path.write_text(json.dumps({**M, "profiles": [profile(), profile("conda-forge")]}), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(install, "host_os", lambda: "linux")
    monkeypatch.setattr(install, "run_profile", lambda m, p, **_: calls.append(p) or rows[len(calls) - 1])
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "install", str(path), *extra])
    try:
        main()
    except SystemExit as exc:
        return int(exc.code or 0), calls
    return 0, calls


def row(status: str, badge: bool = True) -> dict:
    return {"profile": status, "os": "linux", "channel": "pypi", "badge": badge, "status": status}


@pytest.mark.parametrize(("statuses", "code", "verdict"), [
    ([row("PASS"), row("PASS")], 0, "pass"),
    ([row("PASS"), row("FAIL")], 1, "fail"),
    ([row("PASS"), row("INCONCLUSIVE")], 3, None),
    ([row("PASS"), row("FAIL", badge=False)], 0, "pass"),
])
def test_cli_exit_code_follows_the_badge_verdict(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                 capsys: pytest.CaptureFixture[str], statuses: list, code: int,
                                                 verdict: str | None) -> None:
    assert run_cli(monkeypatch, tmp_path, statuses, "--json")[0] == code
    assert json.loads(capsys.readouterr().out)["verdict"] == verdict


@pytest.mark.parametrize("extra", [
    ["--choice", "--dry-run"],
    ["--choice", "--agent", "claude-code=m"],
    ["--out-dir", "{tmp}"],
    ["--os", "windows"],
])
def test_cli_refuses_before_any_install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str]) -> None:
    args = [a.replace("{tmp}", str(tmp_path)) for a in extra]
    assert run_cli(monkeypatch, tmp_path, [row("PASS")] * 2, *args) == (2, [])


def test_cli_plans_another_os_with_dry_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert run_cli(monkeypatch, tmp_path, [], "--os", "windows", "--dry-run")[0] == 0


def test_cli_refuses_an_unknown_fixed_channel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    args = ["--skip-coverage", "--fixed-channel", "nope", "--agent", "claude-code=m", "--out-dir", str(tmp_path / "o")]
    assert run_cli(monkeypatch, tmp_path, [], *args)[0] == 2


def test_transcript_never_holds_a_route_or_host_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    route_key, host_token = "rk-route-secret-123456", "host-token-secret-654321"
    monkeypatch.setenv("FOO_TOKEN", host_token)

    class Agent:
        trace_format = "claude-stream-json"

        def launch(self, prompt, model, config, route):
            return ["agent"], {"ROUTE_API_KEY": route_key}

    line = json.dumps({"type": "result", "result": f"{route_key} {host_token}"}).encode() + b"\n"
    runner = process.FakeRunner(lambda call: process.Completed(call.argv, 0, line) if call.argv[0] == "agent" else None)
    session = install_agents.Session("claude-code", "m", 1)
    install_agents.run_session(M, session, Agent(), install_agents.Route("litellm", None, None), tmp_path / "out",
                               runner=runner)
    text = (tmp_path / "out" / "transcript.jsonl").read_text(encoding="utf-8")
    assert "result" in text and route_key not in text and host_token not in text


@pytest.mark.parametrize(("os_name", "coverage", "session_status", "code"), [
    ("linux", [], "INCONCLUSIVE", 3),
    ("windows", [], "INCONCLUSIVE", 3),
    ("windows", [row("PASS"), row("PASS")], "INCONCLUSIVE", 3),
    ("windows", [row("FAIL"), row("PASS")], "INCONCLUSIVE", 1),
    ("linux", [], "SCORED", 0),
])
def test_cli_choice_verdict_requires_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    os_name: str, coverage: list[dict], session_status: str, code: int,
) -> None:
    monkeypatch.setenv("LITELLM_KEY", "test-key")
    monkeypatch.setitem(M["agent_choice"], "os", [os_name])
    calls = []

    def run_session(manifest, session, *args):
        calls.append(session)
        return {"agent": session.agent, "model": session.model, "repeat": session.repeat,
                "requested_channel": session.channel, "status": session_status,
                "channel": "pypi", "judgement": "yes"}

    monkeypatch.setattr(install_agents, "run_session", run_session)
    flags = ["--choice", "--agent", "claude-code=m", "--out-dir", str(tmp_path / "o"), "--json"]
    if not coverage:
        flags.append("--skip-coverage")
    assert run_cli(monkeypatch, tmp_path, coverage, *flags)[0] == code
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["verdict"] == {0: "pass", 1: "fail", 3: None}[code]
    assert envelope["data"]["choice"]["scored"] == (2 if session_status == "SCORED" else 0)
    assert bool(calls) == (os_name == "linux")


@pytest.mark.parametrize(("channel", "code", "verdict"), [("pypi", 3, None), ("conda-default", 1, "fail")])
def test_cli_mixed_choice_evidence_preserves_failure_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    channel: str, code: int, verdict: str | None,
) -> None:
    monkeypatch.setenv("LITELLM_KEY", "test-key")

    def run_session(manifest, session, *args):
        status = "SCORED" if session.repeat == 1 else "INCONCLUSIVE"
        return {"agent": session.agent, "model": session.model, "repeat": session.repeat,
                "requested_channel": session.channel, "status": status, "channel": channel}

    monkeypatch.setattr(install_agents, "run_session", run_session)
    flags = ["--choice", "--agent", "claude-code=m", "--out-dir", str(tmp_path / "o"), "--skip-coverage", "--json"]
    assert run_cli(monkeypatch, tmp_path, [], *flags) == (code, [])
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["verdict"] == verdict
    assert envelope["status"] == ("partial" if code == 3 else "complete")
    assert envelope["data"]["choice"]["scored"] == 1


def test_cli_fixed_channel_not_run_is_inconclusive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setitem(M["agent_choice"], "os", ["windows"])
    flags = ["--fixed-channel", "pypi", "--agent", "claude-code=m", "--out-dir", str(tmp_path / "o"),
             "--skip-coverage"]
    assert run_cli(monkeypatch, tmp_path, [], *flags) == (3, [])


@pytest.mark.parametrize("skip_coverage", [False, True])
def test_cli_without_counted_evidence_is_inconclusive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, skip_coverage: bool
) -> None:
    flags = ["--skip-coverage"] if skip_coverage else []
    assert run_cli(monkeypatch, tmp_path, [row("PASS", badge=False)] * 2, *flags)[0] == 3


@pytest.mark.parametrize("problem", ["missing choice block", "unknown channel", "unknown adapter", "invalid route"])
def test_cli_validates_paid_inputs_before_installing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, problem: str
) -> None:
    def unexpected_session(*args, **kwargs):
        pytest.fail("started an agent with invalid inputs")

    monkeypatch.setattr(install_agents, "run_session", unexpected_session)
    out = tmp_path / "out"
    flags = ["--out-dir", str(out)]
    flags += ["--agent", "missing-test-adapter=m" if problem == "unknown adapter" else "claude-code=m"]
    flags += ["--fixed-channel", "unknown"] if problem == "unknown channel" else ["--choice"]
    if problem == "missing choice block":
        monkeypatch.delitem(M, "agent_choice")
    if problem == "invalid route":
        flags += ["--key-env", "not-a-variable"]
    assert run_cli(monkeypatch, tmp_path, [row("PASS")] * 2, *flags) == (2, [])
    assert not out.exists()


@pytest.mark.parametrize(("agent", "route_flags", "error"), [
    ("codex", ["--route", "bedrock"], "input"),
    ("claude-code", ["--key-env", "DOKIMI_TEST_INSTALL_KEY"], "no_credentials"),
])
def test_cli_preflights_live_routes_before_coverage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    agent: str, route_flags: list[str], error: str,
) -> None:
    monkeypatch.delenv("DOKIMI_TEST_INSTALL_KEY", raising=False)
    monkeypatch.setattr(install_agents, "run_session", lambda *args: pytest.fail("started paid session"))
    out = tmp_path / "o"
    flags = ["--choice", "--agent", f"{agent}=m", "--out-dir", str(out), "--json", *route_flags]
    assert run_cli(monkeypatch, tmp_path, [row("PASS")] * 2, *flags) == (2, [])
    assert not out.exists()
    assert json.loads(capsys.readouterr().out)["error"]["code"] == error
    assert run_cli(monkeypatch, tmp_path, [], *flags, "--dry-run") == (0, [])
    assert json.loads(capsys.readouterr().out)["data"]["choice_runs"][0]["status"] == "PLANNED"


@pytest.mark.parametrize(("status", "reason", "code"), [
    ("FAIL", "expected pypi", 1),
    ("INCONCLUSIVE", "agent unavailable", 3),
    ("PASS", None, 0),
])
def test_cli_prints_completed_fixed_channel_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    status: str, reason: str | None, code: int,
) -> None:
    monkeypatch.setenv("LITELLM_KEY", "test-key")

    def run_session(manifest, session, *args):
        return {"agent": session.agent, "model": session.model, "repeat": session.repeat,
                "requested_channel": session.channel, "status": status, "reason": reason}

    monkeypatch.setattr(install_agents, "run_session", run_session)
    flags = ["--fixed-channel", "pypi", "--agent", "claude-code=m", "--out-dir", str(tmp_path / "o"),
             "--skip-coverage"]
    assert run_cli(monkeypatch, tmp_path, [], *flags) == (code, [])
    expected = f"{status:12} claude-code=m [pypi]"
    suffix = f" ({reason})" if reason else ""
    assert capsys.readouterr().out.splitlines() == [
        f"{expected} repeat 1{suffix}", f"{expected} repeat 2{suffix}",
    ]


@pytest.mark.parametrize(("fixed_price", "error", "code"), [
    (0.15, None, 0), (None, None, 0), (0.15, "report write", 2),
    (0.15, "report validation", 5), (0.15, "transcript write", 3),
])
def test_cli_reports_paid_install_cost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    fixed_price: float | None, error: str | None, code: int,
) -> None:
    from dokimi.artifacts import ArtifactValidationError

    monkeypatch.setenv("LITELLM_KEY", "test-key")
    monkeypatch.setitem(M["agent_choice"], "repeats", 1)
    out = tmp_path / "out"
    real_run_session = install_agents.run_session

    def run_session(manifest, session, adapter, route, output):
        def reply(call):
            if call.argv[1:3] == ("-m", "venv"):
                write_venv(Path(call.argv[3]))
                return process.reply()
            if call.argv == ("agent",):
                final = {"type": "result", "total_cost_usd": fixed_price if session.channel else 0.1}
                if not session.channel:
                    final["num_turns"] = 3
                stdout = command_trace("pip install scikit-learn-intelex") + "\n" + json.dumps(final)
                return process.reply(stdout=stdout)
            return process.reply(stdout="accelerated")

        return real_run_session(manifest, session, StubInstallAgent(), route, output,
                                runner=process.FakeRunner(reply))

    def refuse_write(kind, data, path):
        if error == "report validation":
            raise ArtifactValidationError("simulated schema rejection")
        raise PermissionError("simulated output failure")

    monkeypatch.setattr(install_agents, "run_session", run_session)
    if error in {"report write", "report validation"}:
        monkeypatch.setattr("dokimi.commands.eval_install.save_artifact", refuse_write)
    if error == "transcript write":
        write_text = Path.write_text

        def write_except_transcript(path, *args, **kwargs):
            if path.name == "transcript.jsonl":
                raise PermissionError("simulated transcript failure")
            return write_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", write_except_transcript)
    flags = ["--choice", "--fixed-channel", "pypi", "--agent", "claude-code=m",
             "--out-dir", str(out), "--skip-coverage", "--json"]
    assert run_cli(monkeypatch, tmp_path, [], *flags) == (code, [])
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == {0: "complete", 2: "failed", 3: "partial", 5: "failed"}[code]
    assert envelope["cost"]["spent_usd"] == (0.1 if fixed_price is None else 0.25)
    assert envelope["cost"]["calls"] == 4  # Three reported turns and one observed call.
    assert envelope["cost"]["priced"] is (fixed_price is not None)


def test_cli_refuses_an_unusable_output_directory_before_installing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = tmp_path / "file"
    parent.write_text("not a directory", encoding="utf-8")
    out = parent / "new"
    assert run_cli(monkeypatch, tmp_path, [row("PASS")] * 2, "--out-dir", str(out)) == (2, [])
    assert str(out) in capsys.readouterr().err


def test_cli_reserves_output_directory_before_installing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "parent" / "new"

    def profile_result(*args, **kwargs):
        assert out.is_dir()
        return row("PASS")

    path = tmp_path / "m.yaml"
    path.write_text(json.dumps({**M, "profiles": [profile()]}), encoding="utf-8")
    monkeypatch.setattr(install, "host_os", lambda: "linux")
    monkeypatch.setattr(install, "run_profile", profile_result)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "install", str(path), "--out-dir", str(out)])

    from dokimi.cli import main

    main()
    assert json.loads((out / "install.json").read_text(encoding="utf-8"))["install_badge"] == "PASS"


@pytest.mark.parametrize("dry_run", [False, True])
def test_cli_omits_url_credentials_from_install_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], dry_run: bool,
) -> None:
    from dokimi.cli import main

    marker = "synthetic-credential-marker"
    url = f"https://demo:{marker}@packages.example.invalid/simple"
    channel = "private_index.v1"
    spec = {"kind": "pip", "index_url": url, "id": "ignored display label"}
    manifest = {"product": "x", "install": {"channels": {channel: spec}},
                "profiles": [profile(channel)]}
    path = tmp_path / "m.yaml"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    out = tmp_path / "out"
    runner = process.FakeRunner(lambda call: process.reply(returncode=1, stderr=f"bad index {url}")
                                if url in call.argv else process.reply())
    run_profile = install.run_profile
    monkeypatch.setattr(install, "host_os", lambda: "linux")
    monkeypatch.setattr(install, "missing_tool", lambda spec: None)
    monkeypatch.setattr(install, "run_profile", lambda *args, **kwargs: run_profile(*args, **kwargs, runner=runner))
    flags = ["--dry-run"] if dry_run else []
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "install", str(path), "--out-dir", str(out), "--json", *flags])
    if dry_run:
        main()
        assert not runner.calls
    else:
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 1
        assert any(url in call.argv for call in runner.calls)

    output = capsys.readouterr().out
    saved = (out / "install.json").read_text(encoding="utf-8")
    for evidence in (output, saved):
        assert marker not in evidence
        assert "packages.example.invalid/simple" in evidence
    record = json.loads(saved)
    assert record["coverage"][0]["channel"] == channel
    if not dry_run:
        assert record["findings"][0]["id"] == "INST-private_index.v1-1"
        assert "packages.example.invalid/simple" in record["coverage"][0]["log_tail"]


@pytest.mark.parametrize("channel", ["private index", "private/index"])
def test_cli_refuses_channels_that_cannot_form_finding_ids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], channel: str,
) -> None:
    monkeypatch.setitem(M["install"]["channels"], channel, {"kind": "pip"})
    assert run_cli(monkeypatch, tmp_path, [row("PASS")] * 2) == (2, [])
    assert "channel IDs" in capsys.readouterr().err
