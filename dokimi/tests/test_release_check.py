# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import shutil

import pytest

from dokimi import process
from dokimi.artifacts import save_artifact
from dokimi.scorecard.release import checks


@pytest.fixture
def spec(tmp_path):
    (tmp_path / "guide.md").write_text(
        '# Quick start\n\nInstall example now.\n\n```sh\nprintf "ready" > output\n```\n\n'
        '```sh\ntest "$(cat output)" = ready\n```\n', encoding="utf-8",
    )
    (tmp_path / "simple.json").write_text('{"project-status":{"status":"archived"}}', encoding="utf-8")
    (tmp_path / "old.md").write_text('# Archived\n\nUse new-package for current releases.\n', encoding="utf-8")
    (tmp_path / "pypi.json").write_text('{"info":{"version":"1.0","project_urls":{"Home":"https://example.org"}}}', encoding="utf-8")
    (tmp_path / "llms.txt").write_text('# Example\n\n[Quick start](guide.md)\n', encoding="utf-8")
    return {"product": "example", "profile": "wheel Linux Xeon", "quickstart": {
        "install": {"source": "guide.md", "block": 1}, "run": {"source": "guide.md", "block": 2}, "shell": "sh"},
        "retirements": [{"package": "old-package", "module": "old_package", "final_version": "1.0",
                         "successor": "new-package", "simple_api": "simple.json", "readme": "old.md", "docs": "old.md"}],
        "listings": [{"id": "pypi", "source": "pypi.json", "fields": {"info.version": "1.0", "info.project_urls.Home": "https://example.org"}}],
        "pages": [{"id": "guide", "source": "guide.md", "title": ["Quick start"], "lead": ["Install example"], "markdown": "guide.md"}],
        "docs_files": {"llms.txt": "llms.txt", "llms-full.txt": "llms.txt"}}


@pytest.mark.parametrize("wrong", [False, True])
def test_release_controls_distinguish_opening_listing_retirement_and_workaround(tmp_path, spec, wrong):
    commands = []

    def run(argv, **kwargs):
        commands.append(argv)
        warning = b"DeprecationWarning: Use new-package instead\n" if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    if wrong:
        spec["quickstart"]["workaround"] = True
        (tmp_path / "simple.json").write_text('{"project-status":{"status":"active"}}', encoding="utf-8")
        (tmp_path / "pypi.json").write_text('{"info":{"version":"1.0","project_urls":{"Home":"https://old.example.org"}}}', encoding="utf-8")
        spec["pages"][0]["lead"] = ["Install old-package"]
    data = save_artifact("release_check", checks(spec, tmp_path, runner=run), tmp_path / "report.json")
    assert set(data["actions"].values()) == ({"FAIL"} if wrong else {"PASS"})
    if not wrong:
        assert commands[1][-1] == 'printf "ready" > output\n\ntest "$(cat output)" = ready\n'
    assert "ready" not in json.dumps(data)


@pytest.mark.parametrize("error", [b"ProxyError", b"No available GPU", b"Cannot connect to the Docker daemon"])
def test_environment_failure_during_as_pasted_install_is_inconclusive(tmp_path, spec, error):
    spec["retirements"] = []

    def run(argv, **kwargs):
        failed = argv[0] in {"sh", "cmd"}
        return process.Completed(tuple(map(str, argv)), int(failed), stderr_bytes=error if failed else b"")

    report = checks(spec, tmp_path, runner=run)
    assert report["actions"]["1"] == "INCONCLUSIVE"
    assert report["actions"]["2"] == "PASS"


def test_import_information_is_not_considered_a_retirement_warning(tmp_path, spec):
    def run(argv, **kwargs):
        return process.Completed(tuple(map(str, argv)), 0,
                                 stderr_bytes=b"Info: Package retired, see new-package\n" if "-W" in argv else b"")

    report = checks(spec, tmp_path, runner=run)
    assert report["actions"]["2"] == "FAIL"
    assert next(row for row in report["items"] if row["item"].endswith("import warning"))["status"] == "FAIL"


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
@pytest.mark.parametrize("expected", ["ready", "different"])
def test_as_pasted_quickstart_preserves_shell_state(tmp_path, spec, expected):
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text(
        '# Quick start\n\nInstall example now.\n\n```sh\nexport EXAMPLE_READY=ready\n```\n'
        f'\n```sh\ntest "$EXAMPLE_READY" = {expected}\n```\n', encoding="utf-8",
    )
    assert checks(spec, tmp_path)["actions"]["1"] == ("PASS" if expected == "ready" else "FAIL")
