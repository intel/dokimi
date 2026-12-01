# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1276: the examples in docs/adding-doc-source.md work when copied."""

from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path
from textwrap import dedent

import pytest

PAGE = Path(__file__).resolve().parents[1] / "docs" / "adding-doc-source.md"


def _example_commands() -> str:
    section = PAGE.read_text().split("## Examples", 1)[1].split("\n---", 1)[0]
    blocks = re.findall(r"```bash\n(.*?)```", section, re.S)
    return re.sub(r"\\\n\s*", " ", "\n".join(blocks))


def test_questions_file_is_made_before_answers_generate():
    cmds = _example_commands().splitlines()
    make = [i for i, c in enumerate(cmds) if "eval questions generate" in c]
    use = [i for i, c in enumerate(cmds) if "answers generate" in c]
    assert make and use and make[0] < use[0]
    assert "--out questions/oneTBB.json" in cmds[make[0]]


def test_personas_are_made_before_questions_generate():
    """#1276: `eval questions generate --personas personas/oneTBB.json` exits 2 unless the file exists."""
    cmds = _example_commands().splitlines()
    persona = [i for i, c in enumerate(cmds) if "eval personas discover" in c and "--product oneTBB" in c]
    make = [i for i, c in enumerate(cmds) if "eval questions generate" in c]
    assert persona and make and persona[0] < make[0]


def test_okf_evaluate_example_names_a_repo():
    """#1276: `evaluate` exits 2 without `--repo` or `--description`, so the okf: example gives `--repo`."""
    cmds = [c for c in _example_commands().splitlines() if "evaluate" in c and "okf:" in c]
    assert cmds
    assert all("--repo uxlfoundation/oneTBB" in c for c in cmds)


@pytest.mark.parametrize("url", ["https://wiki.example.com", "https://wiki.example.com/wiki"])
def test_confluence_factory_keeps_the_whole_url(url, monkeypatch, tmp_path):
    """#1276: the factory branch in "Register in the factory" must not cut the URL at its first slash."""
    blocks = [b.split("\n```", 1)[0] for b in PAGE.read_text().split("```python\n")[1:]]
    clients = [b for b in blocks if "class ConfluenceClient" in b]
    registrations = [b for b in blocks if "confluence:" in b and "class ConfluenceClient" not in b]
    assert len(clients) == 1 and len(registrations) == 1, f"expected one client and one factory snippet in {PAGE.name}"
    client_code, registration = clients[0], registrations[0]
    pkg = tmp_path / "doc_source_page_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("class MCPClient: ...\n\n\nclass MCPConnectionError(Exception): ...\n")
    (pkg / "confluence.py").write_text(client_code)
    branch = dedent(registration.split("\n", 1)[1])
    (pkg / "factory.py").write_text(
        "def create_doc_source_client(doc_source):\n" + "\n".join("    " + ln for ln in branch.splitlines()) + "\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("CONFLUENCE_TOKEN", "xxx")
    try:
        factory = importlib.import_module("doc_source_page_pkg.factory")
        assert factory.create_doc_source_client("confluence:" + url).base_url == url
    finally:
        for name in [m for m in sys.modules if m.startswith("doc_source_page_pkg")]:
            del sys.modules[name]
