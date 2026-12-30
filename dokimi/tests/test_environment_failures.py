# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A failure of the machine is INCONCLUSIVE in `release check` and `eval install`, from one list of wordings.

docs/start/automation.md, "AI-Ready release checks": "So does an install or retirement step ... that fails with an
environment failure in its output: a network or disk error, or a missing GPU or Docker." and "Once the documented
quickstart begins, a nonzero exit is recorded as a failed check."
"""

import json
import os
import re
import shutil
import sys
from functools import partial
from pathlib import Path

import pytest

from dokimi import cli, process
from dokimi.scorecard import install
from dokimi.scorecard.release import check_items
from dokimi.scorecard.run_output import (
    ENVIRONMENT_ERROR,
    GPU_OR_DOCKER_WORDS,
    NETWORK_OR_DISK_WORDS,
)
from tests.fast_venv import without_pip
from tests.release_cli import run_release_check

POSIX_SHELL = pytest.mark.skipif(os.name == "nt" or not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
ITEM = "install and quickstart as pasted"
SPEC = {"product": "example", "profile": "Linux CPU", "quickstart": {
    "install": {"source": "quickstart.md", "block": 1}, "run": {"source": "quickstart.md", "block": 2}}}
CHANNEL = "https://software.repos.intel.com/python/conda/"
MANIFEST = {"product": "example", "install": {"channels": {"intel-conda": {"kind": "conda", "channel": CHANNEL}}}}
PROFILE = {"id": "intel-conda", "channel": "intel-conda",
           "golden_path": {"install": ["dpnp"], "run": "import dpnp", "success": "ok"}}
QUOTA = "ERROR: Could not install packages due to an OSError: [Errno 122] Disk quota exceeded"
FULL = "ERROR: Could not install packages due to an OSError: [Errno 28] No space left on device"
# The end of a `micromamba create` that could not reach its channel.
MICROMAMBA_TIMEOUT = "    Download error (28) Timeout was reached [https://software.repos.intel.com/python/conda/noarch/repodata.json]"
MICROMAMBA_CONNECT = "    Failed to connect to software.repos.intel.com:443 after 135166 ms: Could not connect to server"
MICROMAMBA = ("critical libmamba Multiple errors occurred:", MICROMAMBA_TIMEOUT, MICROMAMBA_CONNECT,
              "    Subdir https://software.repos.intel.com/python/conda/noarch not loaded!")
# The line of `curl`'s refused connection, and the last line of a `uv pip install` whose index did not resolve.
CURL_CONNECT = "curl: (7) Failed to connect to 127.0.0.1 port 1 after 1 ms: Couldn't connect to server"
UV_LOOKUP = "  cause: failed to lookup address information: Name or service not known"
TRACEBACK = ("Traceback (most recent call last):", '  File "setup.py", line 1, in <module>', "KeyError: 'version'")

NETWORK_OR_DISK = [
    "ProxyError('Cannot connect to proxy.')",
    "urllib3.exceptions.ConnectTimeoutError",
    "[Errno 111] Connection refused",
    "curl: (28) Connection timed out after 5001 milliseconds",
    "WARNING: Retrying after connection broken by 'ProtocolError'",
    "ConnectionResetError: [Errno 104] Connection reset by peer",
    "SSLCertVerificationError: certificate verify failed",
    "[Errno -3] Temporary failure in name resolution",
    "curl: (6) Could not resolve host: pypi.example.invalid",
    "NameResolutionError: Failed to resolve 'pypi.example.invalid'",
    "[Errno 101] Network is unreachable",
    MICROMAMBA_CONNECT,
    CURL_CONNECT,
    UV_LOOKUP,
    MICROMAMBA_TIMEOUT,
    FULL,
    QUOTA,
    "CondaHTTPError: HTTP 000 CONNECTION FAILED",
    "HTTP 503 SERVICE UNAVAILABLE",
]
GPU_OR_DOCKER = [
    "error: missing required Docker",
    "RuntimeError: No available GPU",
    "RuntimeError: no CUDA-capable device is detected",
    "Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
    "RuntimeError: GPU is not available",
    "docker not available",
]


def _printing(lines, argv, **kwargs):
    """A real process in place of the install: it prints ``lines`` to stderr and exits 1."""
    code = f"import sys; sys.stderr.write({chr(10).join(lines) + chr(10)!r}); sys.exit(1)"
    return process.run([sys.executable, "-c", code], **kwargs)


def _run_profile(monkeypatch, runner):
    monkeypatch.setattr(install, "missing_tool", lambda spec: None)
    return install.run_profile(MANIFEST, PROFILE, os_name="linux", runner=runner)


def _release(monkeypatch, tmp_path: Path, install_block: str, run_block: str = "echo run"):
    (tmp_path / "quickstart.md").write_text(f"```sh\n{install_block}\n```\n\n```sh\n{run_block}\n```\n", encoding="utf-8")
    code, record = run_release_check(monkeypatch, tmp_path, SPEC, without_pip)
    [row] = [row for row in record["items"] if row["action"] == 1]
    return code, row


@POSIX_SHELL
@pytest.mark.parametrize("line", [QUOTA, FULL], ids=["quota", "full-disk"])
def test_release_check_keeps_an_install_that_filled_the_disk_inconclusive(tmp_path, monkeypatch, line):
    """automation.md: an install "that fails with an environment failure in its output: a network or disk error" is
    inconclusive, and the command exits 3; the row keeps pip's line in `log_tail`."""
    code, row = _release(monkeypatch, tmp_path, f'echo "{line}" >&2\nexit 1')
    assert (code, row["status"], row["reason"]) == (3, "INCONCLUSIVE", "environment failed during documented install")
    assert row["log_tail"] == line


@POSIX_SHELL
def test_release_check_keeps_a_product_failure_of_the_install_failed(tmp_path, monkeypatch):
    """automation.md: "1 means a failed check": an install that names no failure of the machine."""
    code, row = _release(monkeypatch, tmp_path, "echo \"KeyError: 'version'\" >&2\nexit 1")
    assert (code, row["status"], row["reason"]) == (1, "FAIL", "documented install exited 1")


@POSIX_SHELL
def test_release_check_keeps_a_quickstart_that_prints_a_disk_word_failed(tmp_path, monkeypatch):
    """automation.md: "Once the documented quickstart begins, a nonzero exit is recorded as a failed check"."""
    code, row = _release(monkeypatch, tmp_path, "echo installed", f'echo "{QUOTA}" >&2\nexit 1')
    assert (code, row["status"], row["reason"]) == (1, "FAIL", "documented quickstart exited 1")


@pytest.mark.parametrize(("lines", "expected", "code", "findings"), [
    (MICROMAMBA, ("INCONCLUSIVE", "install hit a network or disk error"), 3, []),
    (TRACEBACK, ("FAIL", "install through the channel failed"), 1, ["INST-intel-conda-1"]),
], ids=["unreachable-channel", "product-traceback"])
def test_eval_install_files_no_finding_against_the_product_for_an_unreachable_channel(
        tmp_path, monkeypatch, capsys, lines, expected, code, findings):
    """`eval install --help`: "1 on a failure ..., 3 when evidence is inconclusive and nothing failed"."""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(json.dumps({**MANIFEST, "profiles": [PROFILE]}), encoding="utf-8")
    monkeypatch.setattr(install, "missing_tool", lambda spec: None)
    monkeypatch.setattr(install, "run_profile", partial(install.run_profile, runner=partial(_printing, lines)))
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "install", str(manifest), "--out-dir", str(tmp_path / "out")])
    with pytest.raises(SystemExit) as ended:
        cli.main()
    record = json.loads((tmp_path / "out" / "install.json").read_text(encoding="utf-8"))
    [row] = record["coverage"]
    assert (ended.value.code, row["status"], row["reason"]) == (code, *expected)
    assert [finding["id"] for finding in record["findings"]] == findings


@pytest.mark.parametrize("line", [
    "KeyError: 'version'",
    "Failed to connect to the database",
    "Failed to connect to localhost:5432",
    "AssertionError: Could not connect to server",
    "Couldn't connect to server",
    "LookupError: failed to lookup address information",
    "TimeoutError: Timeout was reached while waiting for the worker",
])
def test_a_product_failure_stays_failed_in_both_commands(tmp_path, monkeypatch, line):
    """automation.md: only "a network or disk error, or a missing GPU or Docker" makes the step inconclusive; the words
    of a connect or timeout error alone, without the tool's line around them, are a product's to print."""
    row = _run_profile(monkeypatch, partial(_printing, [line]))
    assert (row["status"], row["reason"]) == ("FAIL", "install through the channel failed")
    assert _release_row(tmp_path, line)["status"] == "FAIL"


def _release_row(tmp_path: Path, line: str) -> dict:
    """The row of a documented install that printed ``line`` and exited 1, the shell stubbed."""
    (tmp_path / "quickstart.md").write_text("```sh\necho install\n```\n\n```sh\necho run\n```\n", encoding="utf-8")

    def run(argv, **kwargs):
        failed = "-m" not in map(str, argv)
        return process.Completed(tuple(map(str, argv)), int(failed), stderr_bytes=line.encode() if failed else b"")

    [row] = check_items(SPEC, tmp_path, 1, ITEM, runner=run)
    return row


@pytest.mark.parametrize(("line", "device"), [*((line, False) for line in NETWORK_OR_DISK),
                                              *((line, True) for line in GPU_OR_DOCKER)])
def test_both_commands_read_every_wording_of_the_shared_list(tmp_path, monkeypatch, line, device):
    """An install step is inconclusive on every wording. A golden path runs the product's own code, so it reads the
    network and disk wordings only: a product that finds no GPU there failed (automation.md, the quickstart's rule)."""
    release = _release_row(tmp_path, line)
    assert (release["status"], release["reason"]) == ("INCONCLUSIVE", "environment failed during documented install")
    row = _run_profile(monkeypatch, partial(_printing, [line]))
    reason = "install needs a GPU or Docker that is missing" if device else "install hit a network or disk error"
    assert (row["status"], row["reason"]) == ("INCONCLUSIVE", reason)
    golden = install.golden_check(Path(sys.executable), {"run": f"raise SystemExit({line!r})", "success": "ok"}, tmp_path)
    assert (golden["status"], golden["reason"]) == (
        ("FAIL", "golden path failed with exit 1") if device
        else ("INCONCLUSIVE", "golden path hit a network or disk error"))


def test_every_wording_of_the_shared_list_has_one_sample():
    """automation.md names "a network or disk error, or a missing GPU or Docker": the test above holds each wording of
    that list only through a sample that no other wording matches."""
    for words, samples in ((NETWORK_OR_DISK_WORDS, NETWORK_OR_DISK), (GPU_OR_DOCKER_WORDS, GPU_OR_DOCKER)):
        matched = [[word for word in words if re.search(word, sample, re.I)] for sample in samples]
        assert [sample for sample, found in zip(samples, matched, strict=True) if len(found) != 1] == []
        assert set(words) == {word for found in matched for word in found}
    assert ENVIRONMENT_ERROR.pattern == "|".join(NETWORK_OR_DISK_WORDS + GPU_OR_DOCKER_WORDS)


def test_an_install_that_names_both_is_a_network_or_disk_error(monkeypatch):
    """automation.md lists "a network or disk error" first; `eval install` keeps that reason when both are printed."""
    row = _run_profile(monkeypatch, partial(_printing, ["warning: GPU is not available", FULL]))
    assert row["reason"] == "install hit a network or disk error"
