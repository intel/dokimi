# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The toy repository with the host-constrained task ``fix_race``, a fake host probe, and ``repo run`` on them.

Shared by the tests of task.json ``host`` requirements (``test_repo_host.py`` and the files beside it).
"""

from __future__ import annotations

import json

from dokimi.repos.container import ContainerResult, ContainerSpec
from dokimi.repos.host import PROBE
from repo_eval_fixture import FakeRunner, cli_parser, fake_harness, make_repo

INTEL_CPUINFO = ("processor\t: 0\nvendor_id\t: GenuineIntel\nmodel name\t: Intel(R) Xeon(R) Platinum 8480+\n"
                 "flags\t\t: fpu sse2 avx2 avx512f\n")
AMD_CPUINFO = "processor\t: 0\nvendor_id\t: AuthenticAMD\nmodel name\t: AMD EPYC 7763\nflags\t\t: fpu sse2 avx2\n"
RACE = {"family": "fix", "grader": "calc", "gate": ["tests_pass"], "setup_patch": "setup.patch",
        "prompt": "add() races; fix it.", "host": {"min_cpus": 4, "cpu_vendors": ["GenuineIntel"]}}


def probe_out(affinity=8, cpuinfo=INTEL_CPUINFO, cpu_max="max 100000\n"):
    return {"affinity": affinity, "cpu_max": cpu_max, "cfs_quota_us": None, "cfs_period_us": None,
            "cpuinfo": cpuinfo}


class HostRunner(FakeRunner):
    """:class:`FakeRunner` whose host-probe container prints ``probe`` (or fails when it is ``None``)."""

    def __init__(self, probe):
        super().__init__()
        self.probe = probe
        self.probes: list[ContainerSpec] = []

    def run(self, spec, *, stdout, stderr, timeout_s):
        if spec.argv[:3] == ["python3", "-c", PROBE]:
            self.probes.append(spec)
            stdout.write_text("" if self.probe is None else json.dumps(self.probe) + "\n")
            stderr.write_text("python3: not found\n" if self.probe is None else "")
            return ContainerResult(returncode=0 if self.probe is not None else 127, timed_out=False, wall_s=0.0)
        return super().run(spec, stdout=stdout, stderr=stderr, timeout_s=timeout_s)


def race_repo(tmp_path, host=None):
    task = dict(RACE, host=host) if host is not None else RACE
    root, _ = make_repo(tmp_path, {"fix_race": task})
    return root


def host_cli(argv, monkeypatch, runner):
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: runner)
    args = cli_parser().parse_args(argv)
    args.func(args)


def run_repo(root, out, runner, monkeypatch, *extra):
    exe, profile = fake_harness(out.parent)
    monkeypatch.setenv("FAKE_ACTION", "fix")
    host_cli(["repo", "run", f"{root}@HEAD", "--manifest", ".agent-eval/repo-eval.yaml", "--harness", str(profile),
              "--bin", str(exe), "--model", "m-1", "--name", "b1", "--out", str(out), "--cache-root",
              str(out / "caches"), "--agent-network", "host", "--arm", "guidance:raw", "--reps", "2", *extra],
             monkeypatch, runner)
