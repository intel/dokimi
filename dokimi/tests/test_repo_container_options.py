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
    # a wrapper's --name must not be overridden by ours: the caller's prefix is the name every container gets
    fake = process.FakeRunner()
    spec = ContainerSpec(image="img", argv=["true"], name="dokimi-cell-grade-1")
    DockerRunner(runner=fake, name_prefix="ab-ci").run(spec, stdout=tmp_path / "o", stderr=tmp_path / "e", timeout_s=5)
    (call,) = fake.calls
    assert _name_of(list(call.argv)) == "ab-ci-cell-grade-1"


def test_cpus_cap_every_container_the_runner_starts(tmp_path):
    spec = ContainerSpec(image="img", argv=["true"], name="dokimi-cell-agent-1")
    argv = DockerRunner(cpus=2.5).argv(spec)
    assert argv[argv.index("--cpus") + 1] == "2.5"
    assert "--cpus" not in DockerRunner().argv(spec)


@pytest.mark.parametrize("prefix", ["bad prefix", "-lead", "a/b", ""])
def test_a_container_prefix_docker_would_refuse_is_refused(prefix):
    with pytest.raises(ContainerError, match="container prefix"):
        DockerRunner(name_prefix=prefix)


@pytest.mark.parametrize("command", [
    ["repo", "run", "/x", "--arm", "guidance:raw", "--model", "m", "--name", "b"],
    ["eval", "check", "/x"],
])
def test_run_and_tasks_check_take_both_options(command):
    args = build_parser().parse_args([*command, "--container-prefix", "ab-ci", "--cpus", "2.5"])
    assert args.container_prefix == "ab-ci" and args.cpus == 2.5


@pytest.mark.parametrize("cpus", [0, -1, float("nan"), float("inf")])
def test_a_cpu_limit_must_be_a_positive_finite_number(cpus):
    with pytest.raises(ContainerError, match="--cpus"):
        DockerRunner(cpus=cpus)
