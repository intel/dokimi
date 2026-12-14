# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1531: the run envelope names the commit of the dokimi that wrote the file (``dokimi_commit``).

The resolver reads the PEP 610 ``direct_url.json`` of the installed distribution first, then the
HEAD of a source checkout, else ``None``; ``repo scan`` writes it and ``report summary`` shows it.
"""

from __future__ import annotations

import json
import subprocess
from importlib import metadata
from pathlib import Path

import pytest

from dokimi import dokimi_commit as resolver
from dokimi.cli import build_parser
from dokimi.report.summary import render, summarize

SHA = "00a761c118c40cb92af62a419c9be6f528cd50d7"
CHECKOUT_SHA = "1234567890abcdef1234567890abcdef12345678"


class _Dist:
    def __init__(self, text: str | None, package: Path | None = None):
        self._text = text
        self._package = package or Path(resolver.__file__).parent

    def locate_file(self, name: str) -> Path:
        assert name == "dokimi"
        return self._package

    def read_text(self, name: str) -> str | None:
        assert name == "direct_url.json"
        return self._text


def _install(monkeypatch, record: object, *, git: str | None = None, package: Path | None = None) -> list[str]:
    """Patch the installed distribution's record (a str, None, or an exception), the directory of its
    ``dokimi`` package (the running module's by default) and the checkout's HEAD."""
    calls: list[str] = []

    def distribution(name: str):
        assert name == "dokimi"
        if isinstance(record, Exception):
            raise record
        return _Dist(record if record is None or isinstance(record, str) else json.dumps(record), package)

    def checkout() -> str | None:
        calls.append("git")
        return git

    monkeypatch.setattr(metadata, "distribution", distribution)
    monkeypatch.setattr(resolver, "_own_checkout_commit", checkout)
    resolver.dokimi_commit.cache_clear()
    return calls


@pytest.fixture(autouse=True)
def _fresh_cache():
    resolver.dokimi_commit.cache_clear()
    yield
    resolver.dokimi_commit.cache_clear()


def test_a_vcs_install_gives_its_commit_and_runs_no_git(monkeypatch):
    calls = _install(monkeypatch, {"url": "https://example.invalid/dokimi", "vcs_info": {
        "vcs": "git", "commit_id": SHA}}, git=CHECKOUT_SHA)
    assert resolver.dokimi_commit() == SHA
    assert calls == []


def test_an_install_of_another_dokimi_is_not_the_running_ones_commit(monkeypatch, tmp_path):
    """A checkout run in an environment that has a VCS install of another commit: the install's record
    describes the installed package, not the code that was imported."""
    record = {"url": "u", "vcs_info": {"vcs": "git", "commit_id": SHA}}
    calls = _install(monkeypatch, record, git=CHECKOUT_SHA, package=tmp_path / "site-packages" / "dokimi")
    assert resolver.install_commit() is None
    assert resolver.dokimi_commit() == CHECKOUT_SHA
    assert calls == ["git"]


def test_an_install_whose_package_directory_cannot_be_located_is_not_the_running_ones(monkeypatch):
    """``locate_file`` fails with an OSError (an unreadable or dangling path): the record is not trusted
    and the checkout's HEAD answers."""
    record = {"url": "u", "vcs_info": {"vcs": "git", "commit_id": SHA}}
    calls = _install(monkeypatch, record, git=CHECKOUT_SHA)

    def unlocatable(self, name: str) -> Path:
        raise PermissionError(name)

    monkeypatch.setattr(_Dist, "locate_file", unlocatable)
    assert resolver.install_commit() is None
    assert resolver.dokimi_commit() == CHECKOUT_SHA
    assert calls == ["git"]


def _not_installed(name: str):
    raise metadata.PackageNotFoundError(name)


def _sha256_checkout(root: Path) -> str:
    root.mkdir()
    git = ["git", "-C", str(root)]
    (root / "pyproject.toml").write_text('[project]\nname = "dokimi"\n', encoding="utf-8")
    for args in (["init", "-q", "--object-format=sha256"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"], ["add", "pyproject.toml"], ["commit", "-q", "-m", "c"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def test_a_sha256_checkout_names_no_commit_but_novelty_still_reads_its_hash(monkeypatch, tmp_path):
    head = _sha256_checkout(tmp_path / "src")
    assert len(head) == 64
    monkeypatch.setattr(metadata, "distribution", _not_installed)
    monkeypatch.setattr(resolver, "source_root", lambda module_file, depth: tmp_path / "src")
    resolver.dokimi_commit.cache_clear()
    assert resolver.dokimi_commit() is None
    assert resolver.checkout_commit(tmp_path / "src") == head


def test_a_source_archive_under_another_repository_names_no_commit(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    git = ["git", "-C", str(outer)]
    for args in (["init", "-q"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"],
                 ["commit", "-q", "--allow-empty", "-m", "c"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    archive = outer / "dokimi-src"
    archive.mkdir()
    (archive / "pyproject.toml").write_text('[project]\nname = "dokimi"\n', encoding="utf-8")
    assert resolver.checkout_commit(outer) is None
    assert resolver.checkout_commit(archive) is None


def test_a_directory_install_falls_back_to_the_checkout(monkeypatch):
    calls = _install(monkeypatch, {"url": "file:///src/dokimi", "dir_info": {"editable": True}}, git=CHECKOUT_SHA)
    assert resolver.dokimi_commit() == CHECKOUT_SHA
    assert calls == ["git"]


@pytest.mark.parametrize("record", [
    None,
    "{not json",
    "[]",
    "null",
    {"url": "u", "dir_info": {}},
    {"url": "u", "vcs_info": "git"},
    {"url": "u", "vcs_info": {"vcs": "git"}},
    {"url": "u", "vcs_info": {"vcs": "git", "commit_id": 7}},
    {"url": "u", "vcs_info": {"vcs": "git", "commit_id": "main"}},
    {"url": "u", "vcs_info": {"vcs": "git", "commit_id": SHA[:39]}},
    {"url": "u", "vcs_info": {"vcs": "git", "commit_id": SHA.upper()}},
    {"url": "u", "vcs_info": {"vcs": "git", "commit_id": SHA + "\n"}},
    metadata.PackageNotFoundError("dokimi"),
], ids=lambda r: str(r)[:40])
def test_a_record_that_names_no_commit_gives_none_and_never_raises(monkeypatch, record):
    calls = _install(monkeypatch, record, git=None)
    assert resolver.dokimi_commit() is None
    assert calls == ["git"]


@pytest.mark.parametrize("vcs", ["hg", "svn", None])
def test_a_record_of_another_vcs_names_no_commit(monkeypatch, vcs):
    calls = _install(monkeypatch, {"url": "u", "vcs_info": {"vcs": vcs, "commit_id": SHA}}, git=None)
    assert resolver.install_commit() is None
    assert resolver.dokimi_commit() is None
    assert calls == ["git"]


def test_a_record_that_is_not_utf8_gives_none_and_never_raises(monkeypatch):
    class _Undecodable(_Dist):
        def read_text(self, name: str) -> str | None:
            b"\xff".decode("utf-8")
            return None

    monkeypatch.setattr(metadata, "distribution", lambda name: _Undecodable(None))
    monkeypatch.setattr(resolver, "_own_checkout_commit", lambda: CHECKOUT_SHA)
    assert resolver.install_commit() is None
    assert resolver.dokimi_commit() == CHECKOUT_SHA


def test_the_commit_is_resolved_once_per_process(monkeypatch):
    calls = _install(monkeypatch, None, git=CHECKOUT_SHA)
    assert resolver.dokimi_commit() == resolver.dokimi_commit() == CHECKOUT_SHA
    assert calls == ["git"]


def test_a_missing_record_logs_nothing_above_debug(monkeypatch, caplog):
    _install(monkeypatch, metadata.PackageNotFoundError("dokimi"))
    with caplog.at_level("INFO", logger="dokimi.dokimi_commit"):
        resolver.dokimi_commit()
        resolver.install_commit()
    assert caplog.records == []


MANIFEST = """schema: repo_manifest.v1
id: commit-repro
source: {url: https://github.com/example/commit-repro}
guidance:
  globs: ["**/AGENTS.md"]
"""


def _scan(root: Path, capsys, *flags: str) -> str:
    (root / ".github/dokimi").mkdir(parents=True)
    (root / ".github/dokimi/repo.yaml").write_text(MANIFEST, encoding="utf-8")
    (root / "AGENTS.md").write_text("### Notes\n\n- `old_helper` parses the config.\n", encoding="utf-8")
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", str(root / ".github/dokimi/repo.yaml"),
                                      *flags])
    args.func(args)
    return capsys.readouterr().out


def test_repo_scan_writes_the_commit_in_both_files_and_report_summary_shows_it(tmp_path, monkeypatch, capsys):
    _install(monkeypatch, {"url": "u", "vcs_info": {"vcs": "git", "commit_id": SHA}})
    out = tmp_path / "repo-readiness.json"
    scan = tmp_path / "repo-scan.json"
    scan.write_text(_scan(tmp_path / "tree", capsys, "--out", str(out), "--json"), encoding="utf-8")
    assert json.loads(out.read_text(encoding="utf-8"))["dokimi_commit"] == SHA
    doc = json.loads(scan.read_text(encoding="utf-8"))
    assert (doc["summary"]["dokimi_commit"], doc["data"]["dokimi_commit"]) == (SHA, SHA)
    summary = summarize([str(scan)])
    assert summary["checks"][0]["dokimi_commit"] == SHA
    md = render(summary, "markdown")
    assert f"`{SHA[:12]}`" in md and SHA[:13] not in md and "dokimi_commit" not in md


def test_report_summary_shows_nothing_new_when_no_commit_is_known(tmp_path, monkeypatch, capsys):
    _install(monkeypatch, None, git=None)
    scan = tmp_path / "repo-scan.json"
    scan.write_text(_scan(tmp_path / "tree", capsys, "--json"), encoding="utf-8")
    assert json.loads(scan.read_text(encoding="utf-8"))["summary"]["dokimi_commit"] is None
    summary = summarize([str(scan)])
    assert "dokimi_commit" not in summary["checks"][0]
    md = render(summary, "markdown")
    assert "commit" not in md.replace("commit-repro", "") and "None" not in md  # the repository subject is named commit-repro


def test_two_summaries_written_by_two_commits_have_no_spurious_difference(tmp_path, monkeypatch, capsys):
    rows = []
    for n, sha in enumerate((SHA, CHECKOUT_SHA)):
        _install(monkeypatch, {"url": "u", "vcs_info": {"vcs": "git", "commit_id": sha}})
        scan = tmp_path / f"scan{n}.json"
        scan.write_text(_scan(tmp_path / f"tree{n}", capsys, "--json"), encoding="utf-8")
        rows.append(summarize([str(scan)])["checks"][0]["summary"])
    assert rows[0] == rows[1] and not any("dokimi" in key for key in rows[0])
