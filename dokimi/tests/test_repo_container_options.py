# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``--container-prefix`` and ``--cpus``: the names and the CPU cap of the containers a repo command starts."""

from __future__ import annotations

import pytest

from dokimi import process
from dokimi.cli import build_parser
from dokimi.repos.container import ContainerError, ContainerSpec, DockerRunner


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
