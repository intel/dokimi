# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1487: the identifier check does not read dokimi's own files (scan.toml, manifest, scan reports) as code."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
TREE = {
    MANIFEST: "schema: repo_manifest.v1\nid: own-files\nsource: {url: https://github.com/example/own-files}\n"
              'guidance:\n  globs: ["**/AGENTS.md"]\n',
    "AGENTS.md": "### Notes\n\n- `sibling_pkg` is a sibling package.\n- `old_helper` parses the config.\n",
    "src/real.py": "def real_name(): ...\n",
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str, manifest: tuple[str, ...] = ("--manifest", MANIFEST)) -> dict:
    args = cli_parser().parse_args(["repo", "scan", str(root), *manifest, *argv, "--json"])
    try:
        args.func(args)
    except SystemExit:
        pass
    return json.loads(capsys.readouterr().out)["data"]


def _status(data: dict, claim: str) -> str:
    return next(c["status"] for c in data["claims"] if c["claim"] == claim)


def _tree(tmp_path: Path, config: str) -> Path:
    return _write(tmp_path / "repo", {**TREE, ".dokimi/scan.toml": config})


FAIL = 'identifiers = "fail"\n'


def test_an_ignore_with_a_literal_name_matches_its_claim(tmp_path, capsys):
    root = _tree(tmp_path, '[[ignore]]\npattern = "sibling_pkg"\nkind = "identifier"\nreason = "a sibling package"\n')
    data = _scan(capsys, root)
    assert _status(data, "sibling_pkg") == "unresolved_ignored"
    assert data["scan_config"]["ignore"][0]["hits"] == 1


def test_the_github_scan_toml_is_not_read_as_code_but_another_file_beside_it_is(tmp_path, capsys):
    # contract: the identifier check leaves out `.github/dokimi/scan.toml`, "that file alone"
    ignore = '[[ignore]]\npattern = "sibling_pkg"\nkind = "identifier"\nreason = "a sibling package"\n'
    root = _write(tmp_path / "repo", {**TREE, ".github/dokimi/scan.toml": ignore, ".github/dokimi/notes.yaml": "old_helper: 1\n"})
    data = _scan(capsys, root)
    assert _status(data, "sibling_pkg") == "unresolved_ignored"
    assert _status(data, "old_helper") == "ok"


def test_a_baseline_elsewhere_in_the_tree_does_not_resolve_its_claims(tmp_path, capsys):
    root = _tree(tmp_path, FAIL)
    _scan(capsys, root, "--out", str(root / "reports/base.json"))
    data = _scan(capsys, root, "--baseline", str(root / "reports/base.json"))
    assert _status(data, "old_helper") == "fail"
    assert data["baseline"]["known"] == 2 and data["baseline"]["fixed"] == 0


def test_a_json_envelope_report_in_the_tree_is_skipped_too(tmp_path, capsys):
    root = _tree(tmp_path, FAIL)
    first = _scan(capsys, root)
    (root / "reports").mkdir()
    (root / "reports/scan.json").write_text(json.dumps({"schema_version": "dokimi.cli.v1", "data": first}), encoding="utf-8")
    assert _status(_scan(capsys, root), "old_helper") == "fail"


def test_a_report_whose_version_is_json_escaped_is_skipped(tmp_path, capsys):
    root = _tree(tmp_path, FAIL)
    first = _scan(capsys, root, "--out", str(root / "reports/bare.json"))
    escaped = json.dumps({"schema_version": "dokimi.cli.v1", "data": first}).replace("repo_readiness.v1", "repo_readiness\\u002ev1")
    assert "repo_readiness.v1" not in escaped
    (root / "reports/bare.json").write_text(
        (root / "reports/bare.json").read_text(encoding="utf-8").replace("repo_readiness.v1", "repo_readiness\\u002ev1"), encoding="utf-8")
    (root / "reports/env.json").write_text(escaped, encoding="utf-8")
    assert _status(_scan(capsys, root), "old_helper") == "fail"


def test_an_uncommitted_report_does_not_change_the_next_scan(tmp_path, capsys):
    root = _tree(tmp_path, FAIL)
    first = _scan(capsys, root, "--out", str(root / "out.json"))
    second = _scan(capsys, root)
    assert [c["status"] for c in first["claims"]] == [c["status"] for c in second["claims"]]
    assert _status(second, "old_helper") == "fail"


def test_the_manifest_is_not_read_as_code(tmp_path, capsys):
    root = _write(tmp_path / "repo", TREE)
    (root / "AGENTS.md").write_text("Use `repo_manifest`.\n", encoding="utf-8")
    assert _status(_scan(capsys, root), "repo_manifest") == "unresolved_identifier"


def test_a_manifest_file_inside_the_tree_is_not_read_as_code(tmp_path, capsys):
    files = {k: v for k, v in TREE.items() if k != MANIFEST}
    root = _write(tmp_path / "repo", {**files, "config/eval.yaml": TREE[MANIFEST], "AGENTS.md": "Use `repo_manifest`.\n"})
    data = _scan(capsys, root, manifest=("--manifest-file", str(root / "config/eval.yaml")))
    assert _status(data, "repo_manifest") == "unresolved_identifier"


def test_a_manifest_named_with_a_dot_prefix_is_not_read_as_code(tmp_path, capsys):
    root = _write(tmp_path / "repo", TREE)
    (root / "AGENTS.md").write_text("Use `repo_manifest`.\n", encoding="utf-8")
    data = _scan(capsys, root, manifest=("--manifest", "./.github//dokimi/./repo.yaml"))
    assert _status(data, "repo_manifest") == "unresolved_identifier"


def test_a_dotdot_after_a_link_in_manifest_file_does_not_exclude_the_file_beside_the_link(tmp_path, capsys):
    files = {k: v for k, v in TREE.items() if k != MANIFEST}
    root = _write(tmp_path / "repo", {**files, "dir/sub/keep.txt": "x\n", "dir/eval.yaml": TREE[MANIFEST],
                                      "eval.yaml": "old_helper = 1\n", "AGENTS.md": "Use `old_helper`.\n"})
    (root / "link").symlink_to("dir/sub", target_is_directory=True)
    data = _scan(capsys, root, manifest=("--manifest-file", str(root / "link/../eval.yaml")))
    assert _status(data, "old_helper") == "ok"


def test_a_manifest_that_is_a_link_in_the_tree_is_skipped_through_its_target(tmp_path, capsys):
    files = {k: v for k, v in TREE.items() if k != MANIFEST}
    root = _write(tmp_path / "repo", {**files, "config/eval.yaml": TREE[MANIFEST], "AGENTS.md": "Use `repo_manifest`.\n"})
    (root / ".github/dokimi").mkdir(parents=True)
    (root / MANIFEST).symlink_to("../../config/eval.yaml")
    assert _status(_scan(capsys, root), "repo_manifest") == "unresolved_identifier"


def test_a_virtual_manifest_path_naming_code_does_not_hide_that_code_when_the_file_is_outside(tmp_path, capsys):
    files = {k: v for k, v in TREE.items() if k != MANIFEST}
    root = _write(tmp_path / "repo", {**files, "AGENTS.md": "Use `real_name`.\n"})
    outside = _write(tmp_path / "outside", {"scan.yaml": TREE[MANIFEST]}) / "scan.yaml"
    data = _scan(capsys, root, "--manifest-file", str(outside), manifest=("--manifest", "src/real.py"))
    assert _status(data, "real_name") == "ok"


def test_a_link_at_the_virtual_manifest_path_does_not_hide_its_code_target(tmp_path, capsys):
    files = {k: v for k, v in TREE.items() if k != MANIFEST}
    root = _write(tmp_path / "repo", {**files, "AGENTS.md": "Use `real_name`.\n"})
    (root / "virtual.yaml").symlink_to("src/real.py")
    outside = _write(tmp_path / "outside", {"scan.yaml": TREE[MANIFEST]}) / "scan.yaml"
    data = _scan(capsys, root, "--manifest-file", str(outside), manifest=("--manifest", "virtual.yaml"))
    assert _status(data, "real_name") == "ok"


def _commit(root: Path) -> str:
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def test_a_pinned_commit_with_an_outside_manifest_file_reads_the_code_at_the_manifest_path(tmp_path, capsys):
    files = {k: v for k, v in TREE.items() if k != MANIFEST}
    root = _write(tmp_path / "repo", {**files, "AGENTS.md": "Use `real_name`.\n"})
    outside = _write(tmp_path / "outside", {"scan.yaml": TREE[MANIFEST]}) / "scan.yaml"
    sha = _commit(root)
    data = _scan(capsys, f"{root}@{sha}", "--manifest-file", str(outside), manifest=("--manifest", "src/real.py"))
    assert _status(data, "real_name") == "ok"


def test_a_pinned_commit_skips_its_manifest_with_and_without_manifest_file(tmp_path, capsys):  # Test-narrowed: #1530 renamed it; --manifest-file no longer reads the manifest as code
    root = _write(tmp_path / "repo", {**TREE, "AGENTS.md": "Use `repo_manifest`.\n"})
    sha = _commit(root)
    assert _status(_scan(capsys, f"{root}@{sha}"), "repo_manifest") == "unresolved_identifier"
    data = _scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", str(root / MANIFEST), "--manifest", MANIFEST))
    assert _status(data, "repo_manifest") == "unresolved_identifier"


def test_a_deeply_nested_data_file_is_read_as_code(tmp_path, capsys):
    root = _tree(tmp_path, FAIL)
    nested = '{"note":"repo_readiness.v1","items":' + "[" * 200_000 + "0" + "]" * 200_000 + ', "n": "old_helper"}'
    _write(root, {"data/deep.json": nested})
    assert _status(_scan(capsys, root), "old_helper") == "ok"


def test_other_files_still_resolve_a_name(tmp_path, capsys):
    root = _tree(tmp_path, FAIL)
    _write(root, {"data/other.json": json.dumps({"schema_version": "other.v1", "name": "old_helper"}),
                  "data/broken.json": '{"schema_version": "repo_readiness.v1", sibling_pkg'})
    data = _scan(capsys, root)
    assert _status(data, "old_helper") == _status(data, "sibling_pkg") == "ok"


NESTED = "config/nested/eval.yaml"


def _pinned_manifest_file_tree(tmp_path: Path, extra: dict[str, str] | None = None) -> tuple[Path, str]:
    root = _write(tmp_path / "repo", {"AGENTS.md": "Use `repo_manifest`.\n", NESTED: TREE[MANIFEST], **(extra or {})})
    return root, _commit(root)


def test_a_pinned_nested_manifest_file_is_not_read_as_code_and_agents_md_still_claims_the_name(tmp_path, capsys):
    root, sha = _pinned_manifest_file_tree(tmp_path)
    data = _scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", str(root / NESTED), "--manifest", NESTED))
    claims = [c for c in data["claims"] if c["claim"] == "repo_manifest"]
    assert [(c["file"], c["status"]) for c in claims] == [("AGENTS.md", "unresolved_identifier")]
    assert _status(_scan(capsys, str(root), manifest=("--manifest-file", str(root / NESTED), "--manifest", NESTED)), "repo_manifest") == "unresolved_identifier"


def test_a_pinned_manifest_file_without_manifest_names_its_tree_path(tmp_path, capsys):
    root, sha = _pinned_manifest_file_tree(tmp_path)
    data = _scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", str(root / NESTED)))
    assert _status(data, "repo_manifest") == "unresolved_identifier"


def test_a_pinned_manifest_file_named_through_a_link_to_the_checkout_is_skipped(tmp_path, capsys):
    root, sha = _pinned_manifest_file_tree(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    data = _scan(capsys, f"{alias}@{sha}", manifest=("--manifest-file", str(root / NESTED)))
    assert _status(data, "repo_manifest") == "unresolved_identifier"


def test_a_pinned_manifest_file_named_through_a_link_to_the_checkout_when_the_commit_is_named_by_its_real_path_is_skipped(tmp_path, capsys):
    root, sha = _pinned_manifest_file_tree(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    data = _scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", str(alias / NESTED)))
    assert _status(data, "repo_manifest") == "unresolved_identifier"


def test_a_pinned_manifest_file_spelled_with_dotdot_is_skipped(tmp_path, capsys):
    root, sha = _pinned_manifest_file_tree(tmp_path)
    spelled = f"{root}/config/nested/../nested/eval.yaml"
    assert _status(_scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", spelled)), "repo_manifest") == "unresolved_identifier"


def test_a_pinned_dotdot_after_a_link_in_the_commit_names_the_file_beside_the_link_target(tmp_path, capsys):
    root = _write(tmp_path / "repo", {"AGENTS.md": "Use `repo_manifest` and `old_helper`.\n", "dir/sub/keep.txt": "x\n",
                                      "dir/eval.yaml": TREE[MANIFEST], "eval.yaml": "old_helper = 1\n"})
    (root / "link").symlink_to("dir/sub", target_is_directory=True)
    sha = _commit(root)
    data = _scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", f"{root}/link/../eval.yaml"))
    assert (_status(data, "repo_manifest"), _status(data, "old_helper")) == ("unresolved_identifier", "ok")


def test_a_pinned_manifest_file_through_a_link_out_of_the_commit_is_not_skipped(tmp_path, capsys):
    root = _write(tmp_path / "repo", {"AGENTS.md": "Use `repo_manifest`.\n", "eval.yaml": TREE[MANIFEST]})
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "eval.yaml").write_text(TREE[MANIFEST], encoding="utf-8")
    (root / "out").symlink_to("../elsewhere", target_is_directory=True)
    sha = _commit(root)
    data = _scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", f"{root}/out/../eval.yaml"))
    assert _status(data, "repo_manifest") == "ok"


def test_a_pinned_manifest_file_that_is_a_link_in_the_commit_is_skipped_through_its_target(tmp_path, capsys):
    root = _write(tmp_path / "repo", {"AGENTS.md": "Use `repo_manifest`.\n", "config/eval.yaml": TREE[MANIFEST]})
    (root / "config/link.yaml").symlink_to("eval.yaml")
    sha = _commit(root)
    data = _scan(capsys, f"{root}@{sha}", manifest=("--manifest-file", str(root / "config/link.yaml"), "--manifest", "config/link.yaml"))
    assert _status(data, "repo_manifest") == "unresolved_identifier"
