# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Code spans of the shapes #1747 and #2075 add to the identifier claims, end to end through ``repo scan``.

#1747: a SCREAMING_CASE name or a capital-first word after leading underscores (``_FFT_PRIVATE``, ``_Fft``).
#2075: an acronym with one word after it (``MKLMemory``), the issue's reproduction.
"""

from __future__ import annotations

import json
from pathlib import Path

from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
BASE = {
    MANIFEST: "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\n"
              "guidance:\n  instructions: all\n",
}


def _run(root: Path, files: dict[str, str], *extra: str, capsys) -> tuple[int, list[dict]]:
    """Write ``files`` over ``root`` and scan it; the exit code and the identifier claims."""
    for rel, text in {**BASE, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--json", *extra])
    code = 0
    try:
        args.func(args)
    except SystemExit as stop:
        code = int(stop.code or 0)
    claims = json.loads(capsys.readouterr().out)["data"]["claims"]
    return code, [c for c in claims if c["kind"] == "identifier"]


def _statuses(claims: list[dict]) -> dict[str, str]:
    return {c["claim"]: c["status"] for c in claims}


def test_a_private_screaming_or_camel_name_is_ok_while_the_code_has_it_and_fails_once_renamed(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- `_FFT_PRIVATE` and `_Fft` live in `pkg/fft.py`.\n"
    code = "_FFT_PRIVATE = 1\n\n\nclass _Fft:\n    pass\n"
    files = {"AGENTS.md": agents, ".github/dokimi/scan.toml": 'identifiers = "fail"\n', "pkg/fft.py": code}
    _, claims = _run(tmp_path, files, capsys=capsys)
    assert _statuses(claims) == {"_FFT_PRIVATE": "ok", "_Fft": "ok"}
    renamed = {**files, "pkg/fft.py": "FFT_PRIVATE = 1\n\n\nclass Fft:\n    pass\n"}
    exit_code, claims = _run(tmp_path, renamed, "--fail-on", "fail", capsys=capsys)
    assert _statuses(claims) == {"_FFT_PRIVATE": "unresolved", "_Fft": "fail"}  # ALL_CAPS: maybe read outside
    assert exit_code == 1


def test_a_missing_private_all_caps_name_is_unresolved_as_one_without_the_underscore(tmp_path, capsys):
    files = {"AGENTS.md": "# AGENTS.md\n\n- `_NPY_INT32` and `NPY_INT32` come from NumPy.\n",
             ".github/dokimi/scan.toml": 'identifiers = "fail"\n', "pkg/a.py": "x = 1\n"}
    _, claims = _run(tmp_path, files, capsys=capsys)
    assert _statuses(claims) == {"_NPY_INT32": "unresolved", "NPY_INT32": "unresolved"}


def test_an_underscore_name_too_short_for_a_shape_gives_no_claim(tmp_path, capsys):
    files = {"AGENTS.md": "# AGENTS.md\n\n- `_A`, `_ABC` and `_` are not names.\n", "pkg/a.py": "x = 1\n"}
    assert _run(tmp_path, files, capsys=capsys)[1] == []


def test_an_acronym_class_with_one_word_is_ok_and_fails_once_renamed(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- `MKLMemory` allocates aligned memory\n- `MKLRandomState` holds the generator state\n"
    files = {"AGENTS.md": agents, ".github/dokimi/scan.toml": 'identifiers = "fail"\n',
             "pkg/__init__.py": "class MKLMemory:\n    pass\n\n\nclass MKLRandomState:\n    pass\n"}
    _, claims = _run(tmp_path, files, capsys=capsys)
    assert _statuses(claims) == {"MKLMemory": "ok", "MKLRandomState": "ok"}
    renamed = {**files, "pkg/__init__.py": "class MklMemory:\n    pass\n\n\nclass MklRandomState:\n    pass\n"}
    exit_code, claims = _run(tmp_path, renamed, "--fail-on", "fail", capsys=capsys)
    assert [(c["line"], c["claim"], c["status"]) for c in claims] == [(3, "MKLMemory", "fail"), (4, "MKLRandomState", "fail")]
    assert exit_code == 1


def test_an_acronym_builtin_is_ok_builtin_and_a_plural_acronym_is_no_claim(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- `IOError` is raised on the `CPUs`, `URLs`, `APIs`, `TODOs`, `PRs`, `DLLs` and `JSONs`.\n"
    files = {"AGENTS.md": agents, ".github/dokimi/scan.toml": 'identifiers = "fail"\n', "pkg/a.py": "x = 1\n"}
    assert _statuses(_run(tmp_path, files, capsys=capsys)[1]) == {"IOError": "ok_builtin"}
