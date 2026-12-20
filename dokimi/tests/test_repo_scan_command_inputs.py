# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2076: ``repo scan`` reads the files a guidance command is given and the script or module it runs, as ``path`` claims.

Contract: repo-evaluation-contract.md, section 8, the ``generic`` row ("``python <script>`` paths and the files it is given").
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n  instructions: all\n"


def _tree(root: Path, guidance: str, *files: str) -> Path:
    for rel, text in {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": guidance, **dict.fromkeys(files, "")}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _claims(data: dict) -> list[tuple[str, str, str]]:
    return [(c["kind"], c["claim"], c["status"]) for c in data["claims"] if c["kind"] != "link"]


def test_deleting_a_file_a_python_command_reads_fails_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python tools/show.py data/config.yaml` to print the config.\n", "tools/show.py", "data/config.yaml", "data/other.yaml")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("script_path", "tools/show.py", "ok"), ("path", "data/config.yaml", "ok")]
    assert before["claims"][1]["match"] == "data/config.yaml"
    (root / "data/config.yaml").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and data["baseline"]["new"] == 1
    assert _claims(data) == [("script_path", "tools/show.py", "ok"), ("path", "data/config.yaml", "fail_regressed")]
    assert _scan(capsys, root, "--fail-on", "fail")[0] == 0  # a push without a baseline lists it, `unresolved`, and passes


def test_an_argument_the_tree_lacks_is_unresolved_not_fail_since_the_command_may_write_it(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npython gen.py docs/api.md data/in.yaml\n```\n", "gen.py", "docs/index.md")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [("script_path", "gen.py", "ok"), ("path", "docs/api.md", "unresolved"), ("path", "data/in.yaml", "unresolved")]


def test_each_positional_argument_after_the_script_is_a_claim_at_the_directory_of_a_cd(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncd tools\npython show.py data/a.yaml data/b.yaml\n```\n", "tools/show.py", "tools/data/a.yaml", "data/b.yaml")
    assert _claims(_scan(capsys, root)[1]) == [("script_path", "show.py", "ok"), ("path", "data/a.yaml", "ok"), ("path", "data/b.yaml", "unresolved")]


@pytest.mark.parametrize("command", ["sphinx-build -M html docs/source docs/build", "sphinx-build -b html -j auto -D a=b docs/source docs/build -W"])
def test_the_source_directory_of_a_sphinx_build_is_a_claim_whose_miss_fails_and_its_output_is_none(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"- Build the docs with `{command}`.\n", "docs/source/conf.py")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(data) == [("path", "docs/source", "ok")]
    (root / "docs/source/conf.py").rename(root / "docs/conf.py")
    (root / "docs/source").rmdir()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("path", "docs/source", "fail")]


@pytest.mark.parametrize("command", ["sphinx-build -M html $SRC docs/build", "sphinx-build -b html /abs/src docs/build", "sphinx-build -b html -c docs/conf",
                                     "sphinx-build -M html <source> <build>", "sphinx-build -h"])
def test_a_sphinx_build_whose_source_is_not_a_relative_path_gives_no_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "docs/source/conf.py", "docs/conf")
    assert _claims(_scan(capsys, root)[1]) == []


@pytest.mark.parametrize("command", [
    "python ci/matrix.py --event pr",
    "python ci/build.py --python VERSION --output /tmp/out",
    "python ci/matrix.py --config data/config.yaml",
    "python ci/matrix.py -o data/config.yaml",
    "python ci/matrix.py --config=data/config.yaml",
    "python ci/matrix.py -data/config.yaml",
    "python ci/matrix.py /etc/hosts.yaml",
    "python ci/matrix.py https://example.com/data/config.yaml",
    "python ci/matrix.py $DIR/config.yaml",
    "python ci/matrix.py ${DIR}/data/config.yaml",
    "python ci/matrix.py <file>.yaml",
    "python ci/matrix.py {dir}/config.yaml",
    "python ci/matrix.py ~/config.yaml",
    "python ci/matrix.py -",
    "python ci/matrix.py pr",
    "python ci/matrix.py \"a b/config.yaml\"",
])
def test_an_option_its_value_an_absolute_path_a_url_or_a_placeholder_gives_no_claim_beyond_the_script(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "ci/matrix.py", "ci/build.py", "data/config.yaml")
    assert [k for k, _, _ in _claims(_scan(capsys, root)[1])] == ["script_path"]
