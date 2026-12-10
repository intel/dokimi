# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``--container-prefix`` and ``--cpus``: the names and the CPU cap of the containers a repo command starts."""

from __future__ import annotations

import json

import pytest

from dokimi import process
from dokimi.cli import build_parser
from dokimi.repos.container import ContainerError, ContainerSpec, DockerRunner
from dokimi.repos.grading import EvalContext
from dokimi.repos.host import match_report, probe_host, shortfall_kinds, unmet
from dokimi.repos.manifest import parse_manifest
from repo_eval_fixture import MANIFEST
from test_repo_host import HostRunner, _probe_out, _task
from test_repo_run import _run, setup as setup


def _name_of(argv: list[str]) -> str:
    return argv[argv.index("--name") + 1]


def test_the_default_prefix_names_a_container_dokimi(tmp_path):
    spec = ContainerSpec(image="img", argv=["true"], name="dokimi-cell-grade-1")
    assert _name_of(DockerRunner().argv(spec)) == "dokimi-cell-grade-1"


def test_a_caller_prefix_replaces_the_dokimi_prefix_of_each_run(tmp_path):
    # A caller can identify every container by its chosen prefix.
    fake = process.FakeRunner()
    spec = ContainerSpec(image="img", argv=["true"], name="dokimi-cell-grade-1")
    DockerRunner(runner=fake, name_prefix="ab-ci").run(spec, stdout=tmp_path / "o", stderr=tmp_path / "e", timeout_s=5)
    (call,) = fake.calls
    assert _name_of(list(call.argv)) == "ab-ci-cell-grade-1"


@pytest.mark.parametrize("cpus", [0.01, 2.5])
def test_cpus_cap_every_container_the_runner_starts(cpus):
    spec = ContainerSpec(image="img", argv=["true"], name="dokimi-cell-agent-1")
    argv = DockerRunner(cpus=cpus).argv(spec)
    assert argv[argv.index("--cpus") + 1] == str(cpus)
    assert "--cpus" not in DockerRunner().argv(spec)


@pytest.mark.parametrize("prefix", ["bad prefix", "-lead", "a/b", ""])
def test_a_container_prefix_docker_would_refuse_is_refused(prefix):
    with pytest.raises(ContainerError, match="container prefix"):
        DockerRunner(name_prefix=prefix)


@pytest.mark.parametrize("command", [
    ["repo", "run", "/x", "--arm", "guidance:raw", "--model", "m", "--name", "b"],
    ["eval", "check", "/x"],
])
def test_run_and_eval_check_take_both_options(command):
    args = build_parser().parse_args([*command, "--container-prefix", "ab-ci", "--cpus", "2.5"])
    assert args.container_prefix == "ab-ci" and args.cpus == 2.5


@pytest.mark.parametrize("cpus", [0, -1, 0.001, 0.009999, float("nan"), float("inf")])
def test_a_cpu_limit_must_be_finite_and_meet_dockers_minimum(cpus):
    with pytest.raises(ContainerError, match="--cpus"):
        DockerRunner(cpus=cpus)


@pytest.mark.parametrize("cpus", ["0", "-1", "0.009", "nan", "inf", "unlimited"])
def test_eval_check_refuses_a_bad_limit_at_parse_time(cpus, tmp_path, capsys):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["eval", "check", str(tmp_path), "--out-dir", str(out), f"--cpus={cpus}"])
    assert exc.value.code == 2
    assert "--cpus" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize("prefix", ["bad prefix", "-x", "", "a/b"])
@pytest.mark.parametrize("command", [["repo", "run", "--arm", "guidance:raw", "--model", "m", "--name", "b"],
                                     ["eval", "check"]])
def test_a_bad_container_prefix_is_refused_at_parse_time(prefix, command, tmp_path, capsys):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args([*command, str(tmp_path), "--out-dir", str(out), f"--container-prefix={prefix}"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "--container-prefix" in err and "is not a docker name" in err
    assert not out.exists()


@pytest.mark.parametrize("name, prefix", [("dokimi-cell-grade-1", "ab-ci-cell-grade-1"), (None, "ab-ci-session-")])
def test_session_uses_the_prefix_for_start_and_cleanup(name, prefix, tmp_path):
    fake = process.FakeRunner()
    docker = DockerRunner(runner=fake, name_prefix="ab-ci", cpus=0.5)
    spec = ContainerSpec(image="img", argv=["true"], name=name)
    with docker.session(spec, stdout=tmp_path / "o", stderr=tmp_path / "e"):
        pass
    start, kill = fake.calls
    actual = _name_of(list(start.argv))
    assert actual.startswith(prefix)
    assert start.argv[start.argv.index("--cpus") + 1] == "0.5"
    assert kill.argv[-1] == actual


def test_repo_run_forwards_the_container_options_to_its_runner(setup, monkeypatch):
    def runner_factory(docker, *, name_prefix, cpus):
        assert docker == "docker" and name_prefix == "ci-probe" and cpus == 2.5
        return setup["runner"]

    monkeypatch.setattr("dokimi.repos.container.DockerRunner", runner_factory)
    _run(setup, "--arm", "guidance:raw", "--task", "fix_add", "--container-prefix", "ci-probe", "--cpus", "2.5")
    assert setup["runner"].specs


def test_cpu_cap_is_in_the_batch_pin_and_each_cell(setup):
    setup["runner"].cpus = 2.5
    _run(setup, "--arm", "guidance:raw", "--task", "fix_add", "--cpus", "2.5")
    batch = setup["out"] / "b1"
    cell = batch / "fix_add__guidance-raw__m-1__r1"
    assert json.loads((batch / "_eval" / "batch.json").read_text())["cpus"] == 2.5
    assert json.loads((cell / "meta.json").read_text())["container_cpus"] == 2.5
    assert json.loads((cell / "result.json").read_text())["agent"]["cpus"] == 2.5


@pytest.mark.parametrize("first, second", [(None, "2.5"), ("2.5", None), ("2.5", "3")])
def test_a_batch_cannot_resume_under_a_different_cpu_cap(setup, capsys, first, second):
    base = ("--arm", "guidance:raw", "--task", "fix_add")
    _run(setup, *base, *(["--cpus", first] if first else []))
    pin = setup["out"] / "b1/_eval/batch.json"
    if first is None:  # a pin from a version predating the CPU option
        assert "cpus" not in json.loads(pin.read_text())
        _run(setup, *base)
    before = pin.read_bytes()
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        _run(setup, *base, *(["--cpus", second] if second else []))
    assert exc.value.code == 1
    assert f"cpus {first}, not cpus {second}" in capsys.readouterr().err
    assert pin.read_bytes() == before


@pytest.mark.parametrize("cap, minimum", [(3.5, 4), (0.5, 2)])
def test_the_host_probe_keeps_explicit_fractional_caps(cap, minimum, tmp_path):
    runner = HostRunner(_probe_out(cpu_max=f"{int(cap * 100_000)} 100000"))
    runner.cpus = cap
    ctx = EvalContext(manifest=parse_manifest(MANIFEST), git_dir=tmp_path, content_dir=tmp_path, image="img:1",
                      runner=runner)
    task = _task({"min_cpus": minimum, "cpu_flags": ["avx2"]})
    facts = probe_host(ctx, tmp_path / "w")
    assert facts["cpus"] == cap
    assert match_report(task, facts)["met"] is False
    reason, kind = unmet(task, facts)
    assert kind == "host" and f"{cap} CPU(s) < min_cpus {minimum}" in reason


@pytest.mark.parametrize("host, field", [
    ({"cpu_vendors": ["GenuineIntel"]}, "cpu_vendors"),
    ({"cpu_flags": ["avx2"]}, "cpu_flags.avx2"),
    ({"min_cpus": 1, "cpu_flags": ["avx2"]}, "cpu_flags.avx2"),
])
def test_a_sub_cpu_cap_allows_a_matching_vendor_or_flag(host, field):
    # The host requirements in contract §9 use 1 as the default, with no CPU count test.
    task = _task(host)
    facts = {"cpus": 0.5, "cpu_vendor": "GenuineIntel", "cpu_flags": ["avx2"]}
    report = match_report(task, facts)
    assert report["met"] is True
    assert [match["field"] for match in report["fields"]] == [field]
    assert unmet(task, facts) == (None, None)
    assert shortfall_kinds(task, facts) == set()
