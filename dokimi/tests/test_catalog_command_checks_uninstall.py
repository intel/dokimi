# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``npx tsc`` is not exempt once the ``typescript`` that provided it is uninstalled."""

from __future__ import annotations

from dokimi.external.command_checks import _findings_in


def test_npx_tsc_is_counted_again_after_typescript_is_uninstalled():
    """An ``npm uninstall typescript`` takes ``tsc`` away: ``npx tsc`` after it fetches the unrelated ``tsc`` package."""
    gone = _findings_in([("run.sh", "npm install typescript@5.9.3\nnpm uninstall typescript\nnpx tsc\n")])
    kept = _findings_in([("run.sh", "npm install typescript@5.9.3\nnpx tsc\n")])
    assert any("npx tsc" in msg for _, msg in gone), gone
    assert not any("npx tsc" in msg for _, msg in kept), kept


def _tsc_found(script: str) -> bool:
    return any("npx tsc" in msg for _, msg in _findings_in([("run.sh", script)]))


def test_an_uninstall_aimed_at_another_directory_leaves_the_root_typescript():
    """``npm uninstall --prefix tools typescript`` does not remove the root install, so ``npx tsc`` stays covered."""
    assert not _tsc_found("npm install typescript@5.9.3\nnpm uninstall --prefix tools typescript\nnpx tsc\n")
    assert _tsc_found("npm install typescript@5.9.3\nnpm uninstall typescript\nnpx tsc\n")
    assert _tsc_found("npm install --prefix tools typescript@5.9.3\nnpm uninstall --prefix tools typescript\ncd tools\nnpx tsc\n")


def test_a_dry_run_uninstall_leaves_typescript_installed():
    """``npm uninstall --dry-run typescript`` removes nothing, so ``npx tsc`` stays covered."""
    assert not _tsc_found("npm install typescript@5.9.3\nnpm uninstall --dry-run typescript\nnpx tsc\n")


def test_a_global_uninstall_leaves_the_local_typescript():
    """``npm uninstall -g typescript`` does not touch ``node_modules``, so ``npx tsc`` stays covered (#1271)."""
    for removal in ("npm uninstall -g typescript", "npm uninstall --global typescript", "pnpm remove -g typescript",
                    "npm uninstall --location=global typescript"):
        install = "pnpm add typescript@5.9.3" if removal.startswith("pnpm") else "npm install typescript@5.9.3"
        assert not _tsc_found(f"{install}\n{removal}\nnpx tsc\n"), removal


def test_a_split_location_global_uninstall_leaves_the_local_typescript():
    """``npm uninstall --location global typescript`` is as global as ``--location=global``."""
    assert not _tsc_found("npm install typescript@5.9.3\nnpm uninstall --location global typescript\nnpx tsc\n")
    assert _tsc_found("npm install typescript@5.9.3\nnpm uninstall --location project typescript\nnpx tsc\n")


def test_a_lockfile_only_uninstall_leaves_the_local_typescript():
    """``--package-lock-only`` and ``--lockfile-only`` write only the lockfile, so ``npx tsc`` stays covered."""
    for flag in ("--package-lock-only", "--lockfile-only"):
        assert not _tsc_found(f"npm install typescript@5.9.3\nnpm uninstall {flag} typescript\nnpx tsc\n"), flag


def test_many_installs_removals_and_npx_calls_stay_linear(monkeypatch):
    """Each ``npx`` reads the packages present per directory, not every install against every removal."""
    from dokimi.external import command_dirs

    n = 800
    script = "".join(f"npm install pkg{i}\nnpm uninstall other{i}\nnpx tool{i}\n" for i in range(n))
    calls = []
    real = command_dirs.provided
    monkeypatch.setattr(command_dirs, "provided", lambda *a: calls.append(len(a[2])) or real(*a))
    found = _findings_in([("run.sh", script)])
    assert len(calls) == n
    assert max(calls) <= 1  # one entry per directory, not every install so far
    assert any("npx tool" in msg for _, msg in found), found


def test_a_reinstall_after_an_uninstall_covers_npx_tsc_again():
    assert not _tsc_found("npm install typescript@5.9.3\nnpm uninstall typescript\nnpm install typescript@5.9.3\nnpx tsc\n")
