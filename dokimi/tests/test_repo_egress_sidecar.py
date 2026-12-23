# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo run --egress-proxy``: the per-cell sidecar, its records, and its cleanup. Docker is a stand-in
that records each subcommand; nothing here starts a container."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import process
from dokimi.harnesses import egress_sidecar
from dokimi.repos import egress as repo_egress
from dokimi.repos.container import ContainerError, ContainerSpec, DockerError, DockerRunner
from dokimi.repos.egress import PROXIED_NETWORK
from dokimi.repos.runner import AgentOptions, agent_network, execution_record
from dokimi.repos.harness_profile import load_profile
from repo_eval_fixture import fake_harness


class RecordingDocker:
    """A docker CLI stand-in: records each call; ``logs`` answers with the sidecar's ready line and ``rows``."""

    def __init__(self, rows=(), fail=(), logs_fail=False):
        self.calls: list[list[str]] = []
        self.rows = list(rows)
        self.fail = set(fail)  # subcommands that exit 1
        self.logs_fail = logs_fail

    def __call__(self, args, log, *, check=True, timeout=None, **_):
        self.calls.append(list(args))
        verb = args[0]
        if verb == "logs" and self.logs_fail:
            return process.Completed(argv=tuple(args), returncode=1)
        rc = 1 if verb in self.fail else 0
        out = ""
        if verb == "logs":
            out = '{"ready": true, "port": 3128}\n' + "".join(
                json.dumps(r) + "\n" for r in self.rows
            )
        if check and rc:
            raise RuntimeError(f"docker {verb} failed")
        return process.Completed(argv=tuple(args), returncode=rc, stdout_bytes=out.encode())

    def verbs(self) -> list[str]:
        return [" ".join(c[:2]) for c in self.calls]


class DockerStandIn:
    """What :class:`EgressSidecar` needs from a runner: ``docker_call``, which goes to a :class:`RecordingDocker`."""

    def __init__(self, docker: RecordingDocker):
        self.docker_call = docker


def test_create_internal_network_refuses_any_route_out():
    docker = RecordingDocker()
    egress_sidecar.create_internal_network(docker, "dokimi.run=x", "dokimi-net-x", None)
    assert docker.calls == [
        ["network", "create", "--internal", "--label", "dokimi.run=x", "dokimi-net-x"]
    ]


def test_start_sidecar_listens_on_the_internal_network_alias_only():
    docker = RecordingDocker()
    egress_sidecar.start_sidecar(
        docker,
        None,
        name="dokimi-egress-x",
        network="dokimi-net-x",
        label="l",
        allow=["api.example.com:443"],
        image="img@sha256:0",
    )
    create = docker.calls[0]
    assert create[:6] == ["create", "--name", "dokimi-egress-x", "--network", "bridge", "--label"]
    assert "--allow" in create and create[create.index("--allow") + 1] == "api.example.com:443"
    assert "--bind" in create and create[create.index("--bind") + 1] == "egress"
    assert [
        "network",
        "connect",
        "--alias",
        "egress",
        "dokimi-net-x",
        "dokimi-egress-x",
    ] in docker.calls


def test_open_then_close_records_every_decision_outside_the_mounts(tmp_path: Path):
    rows = [
        {"t": 1, "host": "api.example.com", "port": 443, "decision": "allowed", "reason": ""},
        {"t": 2, "host": "api.example.com", "port": 443, "decision": "error", "reason": "upstream timeout"},
        {
            "t": 3,
            "host": "evil.example",
            "port": 443,
            "decision": "denied",
            "reason": "not on the allowlist",
        },
    ]
    docker = RecordingDocker(rows=rows)
    sidecar = repo_egress.EgressSidecar.open(DockerStandIn(docker), "cell-1", ["api.example.com"])
    assert sidecar.network.startswith("dokimi-") and sidecar.network != sidecar.name
    cell = tmp_path / "cell"
    cell.mkdir()
    sidecar.close(cell)
    written = [json.loads(line) for line in (cell / "egress.jsonl").read_text().splitlines()]
    assert written == rows
    assert sidecar.summary() == {
        "network": sidecar.network,
        "allow": ["api.example.com:443"],
        "requests": 2,
        "denied": 1,
        "log_known": True,
        "removed": True,
    }
    assert ["rm", "-f", sidecar.name] in docker.calls
    assert ["network", "rm", sidecar.network] in docker.calls


def test_no_requests_is_a_known_empty_log(tmp_path: Path):
    docker = RecordingDocker()
    sidecar = repo_egress.EgressSidecar.open(DockerStandIn(docker), "cell-2", [])
    sidecar.close(tmp_path)
    assert (
        tmp_path / "egress.jsonl"
    ).read_text() == ""  # known and empty: the agent made no request


def test_unreadable_log_writes_no_file_and_still_cleans_up(tmp_path: Path):
    docker = RecordingDocker()
    sidecar = repo_egress.EgressSidecar.open(DockerStandIn(docker), "cell-3", ["api.example.com"])
    docker.logs_fail = True  # the sidecar was ready; its log cannot be read at teardown
    sidecar.close(tmp_path)
    assert not (tmp_path / "egress.jsonl").exists()  # unknown is not "no requests"
    assert sidecar.summary()["log_known"] is False and sidecar.summary()["removed"] is True
    assert sidecar.summary()["requests"] is None and sidecar.summary()["denied"] is None
    assert ["rm", "-f", sidecar.name] in docker.calls and [
        "network",
        "rm",
        sidecar.network,
    ] in docker.calls


def test_a_failed_start_removes_the_network_it_made():
    docker = RecordingDocker(fail={"start"})
    with pytest.raises(DockerError):
        repo_egress.EgressSidecar.open(DockerStandIn(docker), "cell-4", ["api.example.com"])
    assert docker.calls[-1][:2] == ["network", "rm"]


def test_sidecar_container_and_network_use_the_runner_prefix(monkeypatch):
    runner = DockerRunner(name_prefix="acme")
    docker = RecordingDocker()
    monkeypatch.setattr(runner, "docker_call", docker)

    sidecar = repo_egress.EgressSidecar.open(runner, "cell", ["api.example.com"])

    assert sidecar.name.startswith("acme-")
    assert sidecar.network.startswith("acme-")
    assert any(call[:3] == ["create", "--name", sidecar.name] for call in docker.calls)


def test_a_wildcard_host_is_refused_before_any_docker_call():
    docker = RecordingDocker()
    with pytest.raises(ContainerError, match="wildcard|no wildcards"):
        repo_egress.EgressSidecar.open(DockerStandIn(docker), "cell-5", ["*.pythonhosted.org"])
    assert docker.calls == []


def test_docker_call_runs_the_cli_and_raises_only_when_asked(tmp_path: Path):
    fake = process.FakeRunner(lambda call: process.Completed(argv=tuple(call.argv), returncode=3))
    runner = DockerRunner(runner=fake)
    out = tmp_path / "log"
    with out.open("w") as log:
        assert runner.docker_call(["network", "rm", "n"], log, check=False).returncode == 3
        with pytest.raises(DockerError):
            runner.docker_call(["network", "rm", "n"], log, check=True)
    assert all(c.argv[1:3] == ("network", "rm") for c in fake.calls)


def test_a_spec_on_a_named_private_network_needs_the_flag():
    runner = DockerRunner()
    spec = ContainerSpec(image="img", argv=["true"], network="dokimi-net-cell")
    with pytest.raises(ContainerError, match="unknown network"):
        runner.argv(spec)
    argv = runner.argv(
        ContainerSpec(image="img", argv=["true"], network="dokimi-net-cell", own_network=True)
    )
    assert argv[argv.index("--network") + 1] == "dokimi-net-cell"


def test_egress_and_canaries_independently_change_the_execution_id(tmp_path: Path):
    # A resume with the other setting is refused, as --canaries is: the flag is part of how the agent started.
    exe, profile_yaml = fake_harness(tmp_path)
    profile = load_profile(profile_yaml)
    plain = AgentOptions(profile=profile, model="m", harness_bin=exe)
    assert plain.egress_proxy is False
    ids = {
        execution_record(AgentOptions(profile=profile, model="m", harness_bin=exe,
                                      egress_proxy=egress, canaries=canaries))["id"]
        for egress in (False, True)
        for canaries in (False, True)
    }
    assert len(ids) == 4
    assert execution_record(plain)["id"] == execution_record(
        AgentOptions(profile=profile, model="m", harness_bin=exe, egress_proxy=False, canaries=False)
    )["id"]


def test_agent_network_of_a_proxied_cell_is_the_marker_and_needs_no_opt_in():
    opts = AgentOptions(
        profile=SimpleNamespace(egress=("api.example.com",), name="p", endpoint_env=None,
                                env=lambda _: process.Env.only(())),
        model="m",
        harness_bin=Path("/x"),
        egress_proxy=True,
    )
    ctx = SimpleNamespace(manifest=SimpleNamespace(image=SimpleNamespace(network="none")))
    task = SimpleNamespace(egress=())
    assert agent_network(opts, ctx, task) == PROXIED_NETWORK


def _repo_run(tmp_path: Path, monkeypatch, *extra: str, task: str = "fix_add", extra_tasks: dict | None = None):
    """One cell of ``repo run`` on the fake harness, with the runner's docker stand-in (see _run_cell)."""
    from repo_eval_fixture import FakeRunner, cli_parser, make_repo

    root, _ = make_repo(tmp_path, extra_tasks)
    exe, profile = fake_harness(tmp_path)
    runner = FakeRunner()
    monkeypatch.setattr("dokimi.repos.container.DockerRunner", lambda *a, **k: runner)
    monkeypatch.setenv("FAKE_ACTION", "fix")
    out = tmp_path / "runs"
    argv = [
        "repo",
        "run",
        f"{root}@HEAD",
        "--manifest",
        ".agent-eval/repo-eval.yaml",
        "--harness",
        str(profile),
        "--bin",
        str(exe),
        "--model",
        "m-1",
        "--name",
        "b1",
        "--out",
        str(out),
        "--cache-root",
        str(out / "caches"),
        "--arm",
        "guidance:raw",
        "--task",
        task,
        *extra,
    ]
    args = cli_parser().parse_args(argv)
    return runner, args, out / "b1"


@pytest.mark.outcome("cjm-repo-run-egress")
def test_proxied_task_egress_uses_the_image_network_for_grading(tmp_path, monkeypatch):
    tasks = {"fix_pip": {"family": "fix", "grader": "calc", "egress": ["pypi.org"], "prompt": "x"}}
    runner, args, batch = _repo_run(tmp_path, monkeypatch, "--egress-proxy", task="fix_pip", extra_tasks=tasks)

    args.func(args)

    (result,) = batch.glob("*/result.json")
    cell = json.loads(result.read_text())
    assert cell["grade"]["status"] == "graded"
    assert cell["agent"]["egress_proxy"]["allow"] == ["api.example.com:443", "pypi.org:443"]
    (grader,) = [spec for spec in runner.specs if any(arg.endswith("/grade.py") for arg in spec.argv)]
    assert grader.network == "none"


def test_the_agent_gets_a_private_network_and_its_requests_are_kept(tmp_path, monkeypatch):
    runner, args, batch = _repo_run(tmp_path, monkeypatch, "--egress-proxy")
    runner.sidecar_rows = [
        {"t": 1, "host": "evil.example", "port": 443, "decision": "denied", "reason": "x"}
    ]
    args.func(args)
    (rd,) = batch.glob("*/result.json")
    cell = rd.parent
    (spec,) = [s for s in runner.specs if s.name and "-agent-" in s.name]
    assert spec.own_network and spec.network.startswith("dokimi-") and spec.network.endswith("-net")
    assert (
        spec.env["HTTPS_PROXY"] == "http://egress:3128"
        and spec.env["NO_PROXY"] == "localhost,127.0.0.1,::1"
    )
    assert [
        json.loads(x)["decision"] for x in (cell / "egress.jsonl").read_text().splitlines()
    ] == ["denied"]
    assert ["network", "rm", spec.network] in runner.docker_calls
    recorded = json.loads(rd.read_text())
    assert (
        recorded["agent"]["egress_proxy"]["denied"] == 1
        and recorded["agent"]["network"] == "egress-proxy"
    )
    assert json.loads((cell / "meta.json").read_text())["egress_proxy"] is True


def test_the_sidecar_is_removed_when_the_agent_cannot_run(tmp_path, monkeypatch):
    runner, args, batch = _repo_run(tmp_path, monkeypatch, "--egress-proxy")

    run = runner.run

    def boom(
        spec, **kwargs
    ):  # the agent's container only: the harness probe before it runs as usual
        if spec.name and "-agent-" in spec.name:
            raise OSError("the agent could not start")
        return run(spec, **kwargs)

    monkeypatch.setattr(runner, "run", boom)
    with contextlib.suppress(
        BaseException
    ):  # the batch may report the failure as an exit code, not a raise
        args.func(args)
    networks = [c[2] for c in runner.docker_calls if c[:2] == ["network", "rm"]]
    assert len(networks) == 1 and networks[0].endswith(
        "-net"
    )  # the one this cell made, removed before the raise


def test_the_flag_is_refused_with_an_agent_network(tmp_path, monkeypatch):
    from dokimi.files import InputError

    _, args, _ = _repo_run(tmp_path, monkeypatch, "--egress-proxy", "--agent-network", "host")
    with pytest.raises(InputError, match="drop --agent-network"):
        args.func(args)


@pytest.mark.parametrize("bedrock", [False, True])
def test_bundled_claude_resolves_concrete_provider_hosts(monkeypatch, bedrock):
    from dokimi.repos.harness_profile import PROFILE_DIR

    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1" if bedrock else "0")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    profile = load_profile(PROFILE_DIR / "claude-code.yaml")
    task = SimpleNamespace(egress=())
    expected = ("bedrock-runtime.us-west-2.amazonaws.com:443", "bedrock.us-west-2.amazonaws.com:443")
    assert repo_egress.allowed_hosts(repo_egress.egress_hosts(profile, task)) == (
        expected if bedrock else ("api.anthropic.com:443",)
    )


def test_a_custom_claude_profile_cannot_use_wildcard_hosts(tmp_path):
    from dokimi.repos.harness_profile import PROFILE_DIR

    path = tmp_path / "claude-code.yaml"
    path.write_bytes((PROFILE_DIR / "claude-code.yaml").read_bytes())
    with pytest.raises(ContainerError, match="no wildcards"):
        repo_egress.proxied_network(load_profile(path), SimpleNamespace(egress=()))


@pytest.mark.parametrize(("harness", "name", "value"), [
    ("claude-code", "ANTHROPIC_BASE_URL", "http://localhost:4000"),
    ("codex", "OPENAI_BASE_URL", "http://localhost:4000"),
    ("claude-code", "HTTPS_PROXY", "http://127.0.0.1:3128"),
])
def test_loopback_endpoints_are_refused_before_starting_cells(tmp_path, monkeypatch, capsys, harness, name, value):
    from dokimi.repos.harness_profile import PROFILE_DIR

    runner, args, _ = _repo_run(tmp_path, monkeypatch, "--egress-proxy")
    args.harness = str(PROFILE_DIR / f"{harness}.yaml")
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    assert "host loopback" in capsys.readouterr().err
    assert not runner.specs and not runner.docker_calls


def test_sign_in_preflight_runs_on_its_own_sidecar(tmp_path, monkeypatch):
    runner, args, _ = _repo_run(tmp_path, monkeypatch, "--egress-proxy")
    monkeypatch.setenv("DOKIMI_NO_PREFLIGHT", "0")
    args.func(args)
    (preflight,) = [s for s in runner.specs if s.name and "sign-in-agent" in s.name]
    assert preflight.own_network and preflight.network.endswith("-net")
    assert preflight.env["HTTPS_PROXY"] == "http://egress:3128"
    assert ["network", "rm", preflight.network] in runner.docker_calls


def test_proxied_agent_uses_sidecar_settings_with_forwarded_proxy_names(tmp_path, monkeypatch):
    import yaml

    runner, args, _ = _repo_run(tmp_path, monkeypatch, "--egress-proxy")
    profile_path = Path(args.harness)
    profile = yaml.safe_load(profile_path.read_text())
    for name in ("HTTPS_PROXY", "http_proxy", "NO_PROXY", "ALL_PROXY", "ftp_proxy"):
        profile.setdefault("env_allow", []).append(name)
        monkeypatch.setenv(name, "test-setting")
    profile_path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    args.func(args)
    (spec,) = [s for s in runner.specs if s.name and "-agent-" in s.name]
    assert set(spec.pass_env).isdisjoint({"HTTPS_PROXY", "http_proxy", "NO_PROXY", "ALL_PROXY", "ftp_proxy"})
    assert spec.env["ALL_PROXY"] == spec.env["ftp_proxy"] == "http://egress:3128"


def test_truncated_log_is_unknown(tmp_path):
    docker = RecordingDocker(rows=[{"decision": "allowed"}])
    sidecar = repo_egress.EgressSidecar.open(DockerStandIn(docker), "cell", [])
    sidecar.runner.docker_call = lambda args, *a, **kw: process.Completed(
        argv=tuple(args), returncode=0, stdout_bytes=b'{"decision": "allowed"}\n', truncated=True
    )
    sidecar.close(tmp_path)
    assert not (tmp_path / "egress.jsonl").exists()
    assert sidecar.summary()["log_known"] is False


def test_failed_publication_leaves_no_partial_log(tmp_path, monkeypatch):
    from dokimi import atomic_write

    docker = RecordingDocker(rows=[{"decision": "allowed"}])
    sidecar = repo_egress.EgressSidecar.open(DockerStandIn(docker), "cell", [])
    replace = atomic_write.os.replace

    def fail_publication(source, dest):
        if Path(dest) == tmp_path / "egress.jsonl":
            raise OSError("test publication failure")
        return replace(source, dest)

    monkeypatch.setattr(atomic_write.os, "replace", fail_publication)
    sidecar.close(tmp_path)
    assert not (tmp_path / "egress.jsonl").exists()
    assert sidecar.summary()["log_known"] is False


def test_teardown_launch_error_preserves_the_cell_result(tmp_path, monkeypatch):
    runner, args, batch = _repo_run(tmp_path, monkeypatch, "--egress-proxy")
    call = runner.docker_call

    def fail_remove(argv, log, **kwargs):
        result = call(argv, log, **kwargs)
        if argv[:2] == ["rm", "-f"]:
            raise OSError("test docker launch failure")
        return result

    monkeypatch.setattr(runner, "docker_call", fail_remove)
    args.func(args)
    (result,) = batch.glob("*/result.json")
    assert json.loads(result.read_text())["agent"]["egress_proxy"]["removed"] is False
    assert any(argv[:2] == ["network", "rm"] for argv in runner.docker_calls)
    assert "test docker launch failure" in (result.parent / "egress-sidecar.log").read_text()


def test_failed_start_keeps_its_diagnostic(tmp_path, monkeypatch, capsys):
    runner, args, batch = _repo_run(tmp_path, monkeypatch, "--egress-proxy")
    call = runner.docker_call

    def fail_start(argv, log, **kwargs):
        if argv[0] == "start":
            log.write("test startup diagnostic\n")
            raise DockerError("test startup failure")
        if argv[:2] == ["rm", "-f"]:
            raise OSError("test cleanup failure")
        return call(argv, log, **kwargs)

    monkeypatch.setattr(runner, "docker_call", fail_start)
    with contextlib.suppress(SystemExit, DockerError):
        args.func(args)
    (log,) = batch.rglob("egress-sidecar.log")
    assert "test startup diagnostic" in log.read_text()
    assert "test cleanup failure" in log.read_text()
    assert "test startup failure" in capsys.readouterr().out


def test_sidecar_lifetime_covers_the_agent_timeout(tmp_path, monkeypatch):
    runner, args, _ = _repo_run(tmp_path, monkeypatch, "--egress-proxy", "--timeout", "20000")
    args.func(args)
    (create,) = [argv for argv in runner.docker_calls if argv[0] == "create"]
    assert float(create[create.index("--max-seconds") + 1]) > 20000


def test_docker_create_has_the_step_timeout(tmp_path):
    from dokimi.docker_cmd import CALL_TIMEOUT_S, STEP_TIMEOUT_S

    fake = process.FakeRunner(lambda call: process.Completed(argv=tuple(call.argv), returncode=0))
    runner = DockerRunner(runner=fake)
    with (tmp_path / "log").open("w") as log:
        runner.docker_call(["create", "img"], log)
        runner.docker_call(["logs", "n"], log)
    assert [call.timeout for call in fake.calls] == [STEP_TIMEOUT_S, CALL_TIMEOUT_S]
