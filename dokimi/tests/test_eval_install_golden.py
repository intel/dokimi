# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval install`` and the golden path of the AI-Ready scanner's product manifest: ``success`` as a regular
expression, ``env``, ``timeout``, ``install_timeout``, and the fields and kinds the command does not run.

The format's words, quoted in the docstrings below: the manifest template has ``success: "ok \\d+"  # regex on
stdout+stderr; exit code must be 0``, ``timeout: 300`` and ``expect_warning: ""  # retired: regex of the import
warning naming the successor``; the scanner's validator lists the golden path fields ``install, run, success,
timeout, install_timeout, expect_warning, env, kind, ...``, defaults ``kind`` to ``python`` and reports
``<where>.golden_path.<field>: bad regex: <error>`` for ``success`` and ``expect_warning``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

from dokimi import process
from dokimi.files import InputError
from dokimi.scorecard import install, install_agents, install_golden

GPU_OUTPUT = ("Array x allocated on the device: Device(level_zero:gpu:0)\n"
              "Result y is located on the device: Device(level_zero:gpu:0)\n"
              "Shape of y is: ()\ny = 6\n")
RUN = r"""      import dpnp as np

      x = np.asarray([1, 2, 3])
      print("Array x allocated on the device:", x.device)

      y = np.sum(x)

      print("Result y is located on the device:", y.device)  # The same device as x
      print("Shape of y is:", y.shape)  # 0-dimensional array
      print("y =", y)  # Expect 6
"""
MANIFEST = r"""product: dpnp
profiles:
- id: ubuntu24-xeon-py312-gpu
  os: linux
  device: gpu
  python: '3.12'
  channel: pypi
  golden_path: &gpu_path
    install: [dpnp]
    run: |
""" + RUN + r"""    success: 'allocated on the device: Device\(\w+:gpu[\s\S]*y = 6'
- id: ubuntu24-xeon-py312
  os: linux
  device: cpu
  python: '3.12'
  channel: pypi
  golden_path: &cpu_path
    install: [dpnp]
    env: {ONEAPI_DEVICE_SELECTOR: '*:cpu'}    # stands for a CPU-only machine when the runner has a GPU
    run: |
""" + RUN + r"""    success: 'allocated on the device: Device\(\w+:cpu[\s\S]*y = 6'
"""
GPU, CPU = "ubuntu24-xeon-py312-gpu", "ubuntu24-xeon-py312"


def write_manifest(tmp_path: Path, text: str = MANIFEST) -> Path:
    path = tmp_path / "manifest.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def profile_of(tmp_path: Path, profile_id: str, text: str = MANIFEST) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = install.load_manifest(write_manifest(tmp_path, text))
    return manifest, next(p for p in manifest["profiles"] if p["id"] == profile_id)


def single(golden: str) -> str:
    """A one-profile manifest whose golden path is the given YAML lines (indented four spaces by the caller)."""
    return f"product: p\nprofiles:\n- id: a\n  os: linux\n  golden_path:\n{golden}\n"


def golden_runner(output: str = GPU_OUTPUT, install_rc: int = 0, *, timed_out: bool = False) -> process.FakeRunner:
    def handler(call: process.Call) -> process.Completed:
        if call.argv[1:2] == ("-c",):
            return process.reply(output)
        return process.reply(returncode=install_rc, timed_out=timed_out)
    return process.FakeRunner(handler)


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/bin/{name}" if name == "uv" else None)


def run_one(manifest: dict[str, Any], profile: dict[str, Any], runner: process.FakeRunner, **kw: Any) -> dict[str, Any]:
    return install.run_profile(manifest, profile, os_name="linux", runner=runner, **kw)


def cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], path: Path, *args: str) -> tuple[int, str]:
    from dokimi.cli import main

    monkeypatch.setattr(install, "host_os", lambda: "linux")
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "install", str(path), *args])
    code = 0
    try:
        main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


@pytest.mark.usefixtures("tools")
def test_gpu_pattern_matches_the_logged_output(tmp_path: Path) -> None:
    """Template: ``success: "ok \\d+"  # regex on stdout+stderr``. The GPU profile's pattern against the recorded log."""
    manifest, gpu = profile_of(tmp_path, GPU)
    assert run_one(manifest, gpu, golden_runner())["status"] == "PASS"


@pytest.mark.usefixtures("tools")
def test_cpu_pattern_on_gpu_output_fails_with_the_pattern_reason(tmp_path: Path) -> None:
    """Template: ``success`` is a regex on stdout+stderr. The CPU profile must not pass on a GPU log (the false PASS)."""
    manifest, cpu = profile_of(tmp_path, CPU)
    row = run_one(manifest, cpu, golden_runner())
    assert row["status"] == "FAIL"
    assert row["reason"] == f"success pattern {cpu['golden_path']['success']!r} does not match the output"
    assert "level_zero:gpu:0" in row["log_tail"]


def test_escaped_dot_pattern_of_the_pilot_manifests_passes(tmp_path: Path) -> None:
    """Scanner examples escape their patterns: ``sum 16777216\\.0 device_type\\.cpu`` is a regex, never literal text."""
    golden = {"run": "print()", "success": r"sum 16777216\.0 device_type\.cpu"}
    runner = golden_runner("sum 16777216.0 device_type.cpu\n")
    assert install.golden_check(Path("python"), golden, tmp_path, runner=runner) == {"status": "PASS"}
    other = golden_runner("sum 16777216x0 device_type_cpu\n")
    assert install.golden_check(Path("python"), golden, tmp_path, runner=other)["status"] == "FAIL"


def test_success_text_with_a_metacharacter_reads_as_a_pattern(tmp_path: Path) -> None:
    """Template: ``success`` is a regex. A text that was literal before, ``ok (1)``, is now the group ``ok 1``."""
    golden = {"run": "print()", "success": "ok (1)"}
    printed = golden_runner("ok (1)\n")
    assert install.golden_check(Path("python"), golden, tmp_path, runner=printed)["status"] == "FAIL"
    matched = golden_runner("ok 1\n")
    assert install.golden_check(Path("python"), golden, tmp_path, runner=matched)["status"] == "PASS"


def test_success_matches_stderr_and_needs_exit_zero(tmp_path: Path) -> None:
    """Template: regex on stdout+stderr; exit code must be 0."""
    golden = {"run": "print()", "success": r"ok \d+"}
    on_stderr = process.FakeRunner(lambda call: process.reply(stderr="ok 12"))
    assert install.golden_check(Path("python"), golden, tmp_path, runner=on_stderr)["status"] == "PASS"
    failed = process.FakeRunner(lambda call: process.reply("ok 12", returncode=1))
    assert install.golden_check(Path("python"), golden, tmp_path, runner=failed)["reason"] == "golden path failed with exit 1"


@pytest.mark.parametrize("field", ["success", "expect_warning"])
def test_bad_pattern_exits_2_naming_the_field_before_any_install(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], field: str) -> None:
    """Validator: ``<where>.golden_path.<field>: bad regex: <error>`` for ``success`` and ``expect_warning``."""
    body = f"    install: [x]\n    run: print(1)\n    success: ok\n    {field}: 'ok ('"
    monkeypatch.setattr(install, "run_profile", lambda *a, **k: pytest.fail("a profile was run"))
    code, out = cli(monkeypatch, capsys, write_manifest(tmp_path, single(body)))
    assert code == 2
    assert f"profiles[0].golden_path.{field}: bad regex" in out


def test_empty_expect_warning_and_success_patterns_are_not_errors(tmp_path: Path) -> None:
    """Template: ``expect_warning: ""`` is the retired default; an empty pattern compiles."""
    manifest = install.load_manifest(write_manifest(tmp_path, single(
        "    install: [x]\n    run: print(1)\n    success: ok\n    expect_warning: ''")))
    assert manifest["profiles"][0]["golden_path"]["expect_warning"] == ""


def test_a_pattern_field_that_is_not_text_is_not_compiled(tmp_path: Path) -> None:
    """Validator: ``re.compile`` runs on a string ``success`` or ``expect_warning``; another type is no pattern to report."""
    errors = install.validate({"product": "p", "profiles": [
        {"id": "a", "golden_path": {"success": 5, "expect_warning": ["x"]}}]})
    assert errors == ["profiles[0].golden_path.success must be a string"]
    manifest = install.load_manifest(write_manifest(tmp_path, single(
        "    install: [x]\n    run: print(1)\n    success: ok\n    expect_warning: [x]")))
    assert install.plan_profile(manifest, manifest["profiles"][0], Path("<env>"), os_name="linux")["status"] == "INCONCLUSIVE"


def test_env_reaches_the_golden_run_child(tmp_path: Path) -> None:
    """Validator: ``env`` is a golden path field. A real child sees ``ONEAPI_DEVICE_SELECTOR=*:cpu``, as the CPU profile asks."""
    text = single("    install: [x]\n    env: {ONEAPI_DEVICE_SELECTOR: '*:cpu'}\n"
                  "    run: |\n      import os\n      print('selector=' + os.environ.get('ONEAPI_DEVICE_SELECTOR', 'unset'))\n"
                  "    success: 'selector=\\*:cpu$'")
    _, prof = profile_of(tmp_path, "a", text)
    assert install.golden_check(Path(sys.executable), prof["golden_path"], tmp_path)["status"] == "PASS"
    without = {**prof["golden_path"], "env": None}
    row = install.golden_check(Path(sys.executable), without, tmp_path)
    assert row["status"] == "FAIL" and "selector=unset" in row["log_tail"]


@pytest.mark.usefixtures("tools")
def test_env_is_set_for_the_run_and_not_for_the_install(tmp_path: Path) -> None:
    """Validator: ``env`` is a golden path field; this command applies it to the golden run only."""
    manifest, cpu = profile_of(tmp_path, CPU)
    runner = golden_runner()
    run_one(manifest, cpu, runner)
    *installs, golden = runner.calls
    assert golden.env["ONEAPI_DEVICE_SELECTOR"] == "*:cpu"
    assert installs and all("ONEAPI_DEVICE_SELECTOR" not in call.env for call in installs)


def test_manifest_env_wins_over_the_tool_env_names(tmp_path: Path) -> None:
    """Validator: ``env`` is a golden path field. A name the tool env sets itself takes the manifest's value."""
    runner = golden_runner()
    base = {"run": "print()", "success": "y = 6"}
    install.golden_check(Path("python"), base, tmp_path, runner=runner)
    install.golden_check(Path("python"), {**base, "env": {"PIP_NO_INPUT": "0", "PYTHONNOUSERSITE": ""}}, tmp_path,
                         runner=runner)
    default, override = runner.calls
    assert (default.env["PIP_NO_INPUT"], default.env["PYTHONNOUSERSITE"]) == ("1", "1")
    assert (override.env["PIP_NO_INPUT"], override.env["PYTHONNOUSERSITE"]) == ("0", "")


@pytest.mark.parametrize("env", [
    "[ONEAPI_DEVICE_SELECTOR]", "'*:cpu'", "4", "{OMP_NUM_THREADS: 4}", "{1: x}", "{OMP_NUM_THREADS: [4]}",
    "{OMP_NUM_THREADS: null}", "{'': x}", "{'A=B': x}", "{A: \"a\\0b\"}", "{\"A\\0B\": x}",
])
def test_env_of_the_wrong_shape_is_refused(tmp_path: Path, env: str) -> None:
    """Validator: ``env`` is a golden path field; a map of names to strings (``OMP_NUM_THREADS: 4`` is a number)."""
    path = write_manifest(tmp_path, single(f"    install: [x]\n    run: print(1)\n    success: x\n    env: {env}"))
    with pytest.raises(InputError, match=r"profiles\[0\]\.golden_path\.env must be a map"):
        install.load_manifest(path)


def test_env_absent_null_or_empty_is_accepted(tmp_path: Path) -> None:
    """Validator: ``env`` is optional (the template has no ``env`` line)."""
    for env in ("", "    env:\n", "    env: {}\n", "    env: {OMP_NUM_THREADS: '4'}\n"):
        manifest = install.load_manifest(write_manifest(tmp_path, single(
            f"    install: [x]\n    run: print(1)\n    success: x\n{env}")))
        assert manifest["profiles"][0]["golden_path"]["success"] == "x"


class Clock:
    """A clock the install step reads; each install command the runner gets takes ``step`` seconds."""

    def __init__(self, step: float = 0) -> None:
        self.now, self.step = 0.0, step

    def monotonic(self) -> float:
        return self.now

    def runner(self, *, timed_out_after: float | None = None) -> process.FakeRunner:
        def handler(call: process.Call) -> process.Completed:
            if call.argv[1:2] == ("-c",):
                return process.reply(GPU_OUTPUT)
            self.now += self.step
            return process.reply(timed_out=timed_out_after is not None and self.now >= timed_out_after)
        return process.FakeRunner(handler)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(install, "time", fake)
    return fake


@pytest.mark.usefixtures("tools")
def test_install_timeout_is_one_deadline_for_the_install_commands(tmp_path: Path, clock: Clock) -> None:
    """Changelog: ``install_timeout`` limits the install. A second command gets what the first left of it."""
    text = single("    install: [x]\n    run: print(1)\n    success: y = 6\n    install_timeout: 45")
    manifest, prof = profile_of(tmp_path, "a", text)
    clock.step = 30
    runner = clock.runner(timed_out_after=60)
    row = run_one(manifest, prof, runner)
    assert [c.timeout for c in runner.calls] == [45, 15]
    assert (row["status"], row["reason"]) == ("INCONCLUSIVE", "install timed out after 45 s")


@pytest.mark.usefixtures("tools")
def test_no_install_command_starts_after_the_deadline(tmp_path: Path, clock: Clock) -> None:
    """Changelog: ``install_timeout`` limits the install. A first command that ends past it leaves no time for the second."""
    text = single("    install: [x]\n    run: print(1)\n    success: y = 6\n    install_timeout: 45")
    manifest, prof = profile_of(tmp_path, "a", text)
    clock.step = 50
    runner = clock.runner()
    row = run_one(manifest, prof, runner)
    assert len(runner.calls) == 1
    assert (row["status"], row["reason"]) == ("INCONCLUSIVE", "install timed out after 45 s")


@pytest.mark.usefixtures("tools")
def test_timeout_and_install_timeout_reach_the_runner(tmp_path: Path, clock: Clock) -> None:
    """Template: ``timeout: 300``; validator: ``install_timeout`` is a golden path field. Defaults stay 1200 and 600."""
    text = single("    install: [x]\n    run: print(1)\n    success: y = 6\n    timeout: 300\n    install_timeout: 45.5")
    manifest, prof = profile_of(tmp_path, "a", text)
    runner = golden_runner()
    run_one(manifest, prof, runner)
    assert [c.timeout for c in runner.calls] == [45.5, 45.5, 300]
    plain, plain_prof = profile_of(tmp_path, GPU)
    default = golden_runner()
    run_one(plain, plain_prof, default)
    assert [c.timeout for c in default.calls] == [1200, 1200, 600]
    caller = golden_runner()
    run_one(plain, plain_prof, caller, timeout=77)
    assert [c.timeout for c in caller.calls] == [77, 77, 600]


@pytest.mark.usefixtures("tools")
def test_install_timeout_reason_names_the_timeout_used(tmp_path: Path) -> None:
    """Validator: ``install_timeout`` is a golden path field; the reason names the limit that ran out."""
    text = single("    install: [x]\n    run: print(1)\n    success: y = 6\n    install_timeout: 45")
    manifest, prof = profile_of(tmp_path, "a", text)
    row = run_one(manifest, prof, golden_runner(timed_out=True))
    assert (row["status"], row["reason"]) == ("INCONCLUSIVE", "install timed out after 45 s")


@pytest.mark.parametrize("field", ["timeout", "install_timeout"])
@pytest.mark.parametrize("value", ["'300'", "true", "0", "-1", ".nan", ".inf", "-.inf", "[300]", "1.0e999", "10" + "0" * 400])
def test_wrong_timeout_values_are_refused(tmp_path: Path, field: str, value: str) -> None:
    """Template: ``timeout: 300``, a number of seconds; a string, bool, zero, negative or non-finite one cannot be a limit."""
    path = write_manifest(tmp_path, single(f"    install: [x]\n    run: print(1)\n    success: x\n    {field}: {value}"))
    with pytest.raises(InputError, match=rf"profiles\[0\]\.golden_path\.{field} must be a finite number"):
        install.load_manifest(path)


@pytest.mark.parametrize("value", ["1", "0.5", "300", "1.5e+3", "null"])
def test_timeouts_above_zero_and_null_are_accepted(tmp_path: Path, value: str) -> None:
    """Template: ``timeout: 300``, seconds; a small positive number and an absent (null) value are not errors."""
    body = f"    install: [x]\n    run: print(1)\n    success: x\n    timeout: {value}\n    install_timeout: {value}"
    manifest = install.load_manifest(write_manifest(tmp_path, single(body)))
    assert manifest["profiles"][0]["golden_path"]["timeout"] == manifest["profiles"][0]["golden_path"]["install_timeout"]


@pytest.mark.usefixtures("tools")
def test_null_timeouts_use_the_defaults(tmp_path: Path, clock: Clock) -> None:
    """Template: ``timeout`` is optional; a null value leaves the default limits (1200 s install, 600 s run)."""
    body = "    install: [x]\n    run: print(1)\n    success: y = 6\n    timeout:\n    install_timeout:"
    manifest, prof = profile_of(tmp_path, "a", single(body))
    runner = golden_runner()
    run_one(manifest, prof, runner)
    assert [c.timeout for c in runner.calls] == [1200, 1200, 600]


@pytest.mark.parametrize(("lines", "reason"), [
    ("    kind: cmake\n    install: [x]\n    cmake_args: ['-DX=1']", "golden_path.kind 'cmake' is not run by eval install"),
    ("    kind: docker\n    image: img\n    cmd: run", "golden_path.kind 'docker' is not run by eval install"),
    ("    install: [x]\n    run: print(1)\n    success: x\n    expect_warning: 'Deprecat'",
     "golden_path.expect_warning is not checked by eval install"),
])
@pytest.mark.usefixtures("tools")
def test_a_kind_or_field_not_implemented_is_inconclusive_and_installs_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], lines: str,
        reason: str) -> None:
    """Validator: ``kind`` is ``python``, ``cmake`` or ``docker``; template: ``expect_warning`` is a regex of the import warning."""
    path = write_manifest(tmp_path, single(lines))
    manifest, prof = profile_of(tmp_path, "a", single(lines))
    runner = golden_runner()
    row = run_one(manifest, prof, runner)
    assert (row["status"], row["reason"]) == ("INCONCLUSIVE", reason)
    assert runner.calls == []
    assert install.plan_profile(manifest, prof, Path("<env>"), os_name="linux")["reason"] == reason
    code, out = cli(monkeypatch, capsys, path, "--dry-run")
    assert code == 0 and f"INCONCLUSIVE a [pypi] ({reason})" in out


@pytest.mark.parametrize("extra", ["", "    kind: python\n", "    expect_warning: ''\n", "    unknown_field: 1\n"])
@pytest.mark.usefixtures("tools")
def test_python_kind_empty_expect_warning_and_unknown_fields_run_as_before(tmp_path: Path, extra: str) -> None:
    """Validator: ``kind`` defaults to ``python``; template: ``expect_warning: ""`` is the retired default."""
    manifest, prof = profile_of(tmp_path, "a", single(f"    install: [x]\n    run: print(1)\n    success: y = 6\n{extra}"))
    runner = golden_runner()
    assert run_one(manifest, prof, runner)["status"] == "PASS"
    assert len(runner.calls) == 3


NESTED = "(a|aa)+$"
BACKTRACKING_OUTPUT = "a" * 100 + "!"


@pytest.fixture
def short_match_bound(monkeypatch: pytest.MonkeyPatch) -> float:
    """The match bound patched down, so a test that loses the bound ends by pytest-timeout and not in minutes."""
    monkeypatch.setattr(install_golden, "MATCH_TIMEOUT", 0.25)
    return 0.25


def test_a_pattern_that_backtracks_for_ever_is_inconclusive_within_the_bound(
        tmp_path: Path, short_match_bound: float) -> None:
    """Template: ``success`` is a regex on stdout+stderr. ``(a|aa)+$`` on 100 ``a`` and ``!`` must not stall the parent."""
    golden = {"run": "print()", "success": NESTED, "timeout": 1}
    runner = golden_runner(BACKTRACKING_OUTPUT)
    started = time.perf_counter()
    row = install.golden_check(Path("python"), golden, tmp_path, runner=runner)
    assert time.perf_counter() - started < 20 * short_match_bound  # timing-ok: 20x the 0.25 s bound: a stalled match takes minutes
    assert row == {"status": "INCONCLUSIVE", "reason": f"success pattern {NESTED!r} did not finish matching in 0.25 s",
                   "log_tail": BACKTRACKING_OUTPUT}


@pytest.mark.usefixtures("tools")
def test_a_slow_pattern_is_inconclusive_for_a_profile_and_the_badge(tmp_path: Path, short_match_bound: float) -> None:
    """Template: ``success`` is a regex. A match that did not finish judged nothing: INCONCLUSIVE, never FAIL or PASS."""
    text = single(f"    install: [x]\n    run: print(1)\n    success: '{NESTED}'\n    timeout: 1\n")
    manifest, prof = profile_of(tmp_path, "a", text)
    row = run_one(manifest, prof, golden_runner(BACKTRACKING_OUTPUT))
    assert row["status"] == "INCONCLUSIVE"
    assert row["reason"].startswith(f"success pattern {NESTED!r} did not finish matching in ")
    assert install.worst([{**row, "badge": True}]) == "INCONCLUSIVE"


def test_nested_quantifier_pattern_that_regex_settles_at_once_is_a_plain_fail(tmp_path: Path) -> None:
    """Template: ``success`` is a regex. ``(a+)+$`` (``re`` backtracks for ever on it) is answered by ``regex`` with no match."""
    golden = {"run": "print()", "success": "(a+)+$"}
    row = install.golden_check(Path("python"), golden, tmp_path, runner=golden_runner(BACKTRACKING_OUTPUT))
    assert row["reason"] == "success pattern '(a+)+$' does not match the output"


def test_a_slow_pattern_on_a_run_that_failed_is_not_matched(tmp_path: Path, short_match_bound: float) -> None:
    """Template: exit code must be 0. A run that exited 1 is a FAIL by its exit, with no match attempted."""
    runner = process.FakeRunner(lambda call: process.reply(BACKTRACKING_OUTPUT, returncode=1))
    row = install.golden_check(Path("python"), {"run": "print()", "success": NESTED}, tmp_path, runner=runner)
    assert row["reason"] == "golden path failed with exit 1"


def test_the_agent_path_records_a_slow_pattern_as_inconclusive(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_match_bound: float) -> None:
    """Template: ``success`` is a regex. The agent-run golden check shares ``golden_check``, so it gets the bound too."""
    monkeypatch.setattr(install, "host_os", lambda: "linux")
    manifest = {"profiles": [{"os": "linux", "channel": "pypi", "golden_path": {"run": "print()", "success": NESTED}}]}
    row = install_agents._golden(manifest, "pypi", tmp_path, Path("python"), golden_runner(BACKTRACKING_OUTPUT))
    assert row["status"] == "INCONCLUSIVE"
    assert row["reason"] == f"success pattern {NESTED!r} did not finish matching in 0.25 s"


@pytest.mark.parametrize(("extra", "reason"), [
    ({"expect_warning": "Retired module"}, "golden_path.expect_warning is not checked by eval install"),
    ({"kind": "cpp"}, "golden_path.kind 'cpp' is not run by eval install"),
])
def test_the_agent_path_does_not_pass_a_golden_it_cannot_evaluate(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict[str, str], reason: str) -> None:
    """Template: expect_warning and kind. The agent-run golden check gives INCONCLUSIVE, as the profile run does, and runs nothing."""
    monkeypatch.setattr(install, "host_os", lambda: "linux")
    golden = {"run": "print('hello 3')", "success": r"hello \d+", **extra}
    manifest = {"profiles": [{"os": "linux", "channel": "pypi", "golden_path": golden}]}
    runner = golden_runner("hello 3\n")
    row = install_agents._golden(manifest, "pypi", tmp_path, Path("python"), runner)
    assert row == {"status": "INCONCLUSIVE", "reason": reason}
    assert not runner.calls


def test_the_agent_path_runs_the_first_golden_path_this_command_runs(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Template: ``kind``. A cmake profile listed first does not hide the python one ``plan_profile`` runs."""
    monkeypatch.setattr(install, "host_os", lambda: "linux")
    cmake = {"kind": "cmake", "run": "cmake .", "success": "done"}
    python = {"run": "print('hello 3')", "success": r"hello \d+"}
    manifest = {"profiles": [{"os": "linux", "channel": "pypi", "golden_path": cmake},
                             {"os": "linux", "channel": "pypi", "golden_path": python}]}
    row = install_agents._golden(manifest, "pypi", tmp_path, Path("python"), golden_runner("hello 3\n"))
    assert row == {"status": "PASS"}
    manifest["profiles"].reverse()
    manifest["profiles"][1]["golden_path"] = {**cmake, "kind": "docker"}
    row = install_agents._golden(manifest, "pypi", tmp_path, Path("python"), golden_runner("hello 3\n"))
    assert row == {"status": "PASS"}
    only = {"profiles": [{"os": "linux", "channel": "pypi", "golden_path": {**cmake, "kind": "docker"}},
                         {"os": "linux", "channel": "pypi", "golden_path": cmake}]}
    row = install_agents._golden(only, "pypi", tmp_path, Path("python"), golden_runner())
    assert row == {"status": "INCONCLUSIVE", "reason": "golden_path.kind 'docker' is not run by eval install"}


def test_a_pattern_is_validated_by_the_module_that_matches_it(tmp_path: Path) -> None:
    """Validator: ``bad regex`` for a ``success`` that does not compile. ``\\p{L}`` is one ``regex`` takes and ``re`` rejects."""
    text = single("    install: [x]\n    run: print(1)\n    success: '\\p{L}+ \\d'\n    expect_warning: ''\n")
    _, prof = profile_of(tmp_path, "a", text)
    row = install.golden_check(Path("python"), prof["golden_path"], tmp_path, runner=golden_runner("été 5\n"))
    assert row == {"status": "PASS"}


def test_the_match_bound_is_a_few_seconds() -> None:
    """The unpatched bound: long enough for a real pattern on the 1 MiB capture, short enough to end a stuck run."""
    assert 1 <= install_golden.MATCH_TIMEOUT <= 10
