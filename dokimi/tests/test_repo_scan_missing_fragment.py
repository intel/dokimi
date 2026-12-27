# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2225: a missing file of the configured changelog fragment directory is ``unresolved``, not ``fail``, with or without a baseline.

Contract: repo-evaluation-contract.md, "`--baseline FILE` reads an earlier report", the changelog fragment sentences ("A claim that
would be `fail` because the directory exists and the file does not, and that names a fragment").
Modules: ``dokimi.repos.l0.fragments``, ``dokimi.repos.l0.claim``, ``dokimi.repos.l0.config`` and ``dokimi.repos.l0.core``, named so that
``scripts/mutate_changed.py`` runs this file for them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.scan_toml_helpers import scan, write_tree

TOWNCRIER = {"pyproject.toml": '[tool.towncrier]\ndirectory = "changelog.d"\ntemplate = "changelog.d/template.jinja"\n'}
NOTE = "a changelog fragment of changelog.d/ ({}), which a release deletes"
BY_TOWNCRIER = NOTE.format("pyproject.toml [tool.towncrier] directory")
KEPT = {"changelog.d/.gitkeep": ""}
FRAGMENTS = {"changelog.d/1.fixed.md": "Fixed.\n", "changelog.d/2.fixed.md": "Fixed.\n", "changelog.d/3.py": ""}


def _claims(capsys, root: Path, *flags: str) -> tuple[int, list[tuple[str, str, str]]]:
    """The exit code of a gated scan, and ``(claim, status, why)`` of each claim."""
    code, doc = scan(capsys, root, None, "--fail-on", "fail", *flags)
    return code, [(c["claim"], c["status"], c["why"]) for c in doc["data"]["claims"]]


def _release(capsys, tmp_path: Path, guide: str, files: dict[str, str], after: dict[str, str | None]) -> list[tuple[int, list[tuple[str, str, str]]]]:
    """The scans of the tree with ``guide`` as its ``AGENTS.md``: before, then without and with that report as the baseline once ``after`` is applied."""
    root, base = write_tree(tmp_path / "r", {"AGENTS.md": guide, **files}), str(tmp_path / "base.json")
    before = _claims(capsys, root, "--out", base)
    for rel, text in after.items():
        if text is None:
            (root / rel).unlink()
        else:
            write_tree(root, {rel: text})
    return [before, _claims(capsys, root), _claims(capsys, root, "--baseline", base)]


def test_the_release_that_deletes_a_fragment_named_from_the_root_passes_with_and_without_a_baseline(tmp_path, capsys):
    name = "changelog.d/123.fixed.md"
    before, alone, compared = _release(capsys, tmp_path, f"# AGENTS.md\n\n- A fragment looks like `{name}`.\n",
                                       {**TOWNCRIER, "changelog.d/README.md": "# Fragments\n", name: "Fixed a crash.\n"}, {name: None})
    gone = f"changelog.d/ exists but {name} does not; {BY_TOWNCRIER}"
    assert before == (0, [(name, "ok", name)])
    assert alone == (0, [(name, "unresolved", gone)])
    assert compared == (0, [(name, "unresolved", f"resolved at the baseline ({name}); {gone}")])


@pytest.mark.parametrize("guide", [
    "See `changelog.d/*.fixed.md`.", "See `changelog.d/{1,2}.fixed.md`.", "See `changelog.d/{README.md,1.fixed.md}`.",
    "- `changelog.d/`\n  - `1.fixed.md`", "- `changelog.d/`\n  - `*.fixed.md`", "Run `python changelog.d/3.py`.",
], ids=["glob", "brace", "brace-after-a-file-that-stays", "name-in-an-item", "glob-in-an-item", "command"])
def test_each_form_that_names_a_fragment_is_unresolved_with_the_note_once(tmp_path, capsys, guide):
    before, *after = _release(capsys, tmp_path, guide + "\n", {**TOWNCRIER, "changelog.d/README.md": "", **FRAGMENTS}, dict.fromkeys(FRAGMENTS))
    assert before[0] == 0 and {s for _, s, _ in before[1]} == {"ok"}
    for code, claims in after:
        assert (code, claims[-1][1], claims[-1][2].count(BY_TOWNCRIER)) == (0, "unresolved", 1)


def test_a_brace_of_fragments_whose_directory_goes_with_them_passes_the_baseline(tmp_path, capsys):
    """The scan reads no fragment without the directory, so only the file the brace reached at the baseline tells (#2112)."""
    *_, (code, claims) = _release(capsys, tmp_path, "See `changelog.d/{1,2}.fixed.md`.\n", {**TOWNCRIER, **FRAGMENTS}, dict.fromkeys(FRAGMENTS))
    assert (code, claims[0][1]) == (0, "unresolved")
    assert claims[0][2].startswith(f"resolved at the baseline (changelog.d/1.fixed.md), {BY_TOWNCRIER}; ")


@pytest.mark.parametrize(("config", "source"), [
    ({"pyproject.toml": '[tool.scriv]\nfragment_directory = "changelog.d"\n'}, "pyproject.toml [tool.scriv] fragment_directory"),
    ({"towncrier.toml": '[tool.towncrier]\ndirectory = "changelog.d"\n'}, "towncrier.toml [tool.towncrier] directory"),
], ids=["scriv", "towncrier-toml"])
def test_the_note_names_the_config_that_declares_the_directory(tmp_path, capsys, config, source):
    root = write_tree(tmp_path, {"AGENTS.md": "See `changelog.d/1.fixed.md`.\n", **KEPT, **config})
    assert _claims(capsys, root) == (0, [("changelog.d/1.fixed.md", "unresolved",
                                          f"changelog.d/ exists but changelog.d/1.fixed.md does not; {NOTE.format(source)}")])


@pytest.mark.parametrize(("guide", "config"), [
    ("`changelog.d/README.rst`", TOWNCRIER), ("`changelog.d/readme*`", TOWNCRIER), ("`changelog.d/README.*`", TOWNCRIER),
    ("`changelog.d/template.jinja`", TOWNCRIER), ("`changelog.d/template*`", TOWNCRIER), ("`changelog.d/*.jinja`", TOWNCRIER),
    ("`changelog.d/123/`", TOWNCRIER), ("`changelog.d/12*/`", TOWNCRIER), ("`docs/1.fixed.md`", TOWNCRIER), ("`docs/*.fixed.md`", TOWNCRIER),
    ("`changelog.d/{1.fixed.md,README.rst}`", TOWNCRIER), ("`changelog.d/1.fixed.md`", {}), ("`changelog.d/*.fixed.md`", {}),
    ("[one](changelog.d/1.fixed.md)", TOWNCRIER), ("`changelog.d/1.fixed.md`", {"pyproject.toml": TOWNCRIER["pyproject.toml"].replace("template.jinja", "1.fixed.md")}),
], ids=["readme", "readme-glob", "readme-any-suffix", "template", "template-glob", "template-suffix", "directory", "directory-glob",
        "other-directory", "other-directory-glob", "brace-with-a-readme", "no-config", "no-config-glob", "link", "template-named-as-a-fragment"])
def test_what_names_no_fragment_still_fails(tmp_path, capsys, guide, config):
    code, claims = _claims(capsys, write_tree(tmp_path, {"AGENTS.md": f"See {guide}.\n", "docs/a.txt": "", **KEPT, **config}))
    assert (code, [s for _, s, _ in claims]) == (1, ["fail"]) and "a release deletes" not in claims[0][2]


def test_a_readme_glob_in_a_list_item_still_fails(tmp_path, capsys):
    code, claims = _claims(capsys, write_tree(tmp_path, {"AGENTS.md": "- `changelog.d/`\n  - `README*.md`\n", **KEPT, **TOWNCRIER}))
    assert (code, [(c, s) for c, s, _ in claims]) == (1, [("changelog.d/", "ok"), ("README*.md", "fail")])


@pytest.mark.parametrize(("name", "template"), [
    ("*.md", "changelog.d/template.md"), ("*.rst", "changelog.d/template.rst"), ("*.txt", "changelog.d/template.txt"),
    ("README-*.md", "changelog.d/template.md"), ("*.jinja", "docs/template.jinja"),
])
def test_a_glob_that_also_matches_a_fragment_s_name_is_unresolved(tmp_path, capsys, name, template):
    """``*.md`` matches the template ``template.md`` too, ``README-*.md`` names no README (``README`` or ``README.*``), and a template in
    another directory is not what ``changelog.d/*.jinja`` names."""
    config = {"pyproject.toml": TOWNCRIER["pyproject.toml"].replace("changelog.d/template.jinja", template)}
    code, claims = _claims(capsys, write_tree(tmp_path, {"AGENTS.md": f"See `changelog.d/{name}`.\n", **KEPT, **config}))
    assert (code, claims[0][1]) == (0, "unresolved") and claims[0][2].endswith("; " + BY_TOWNCRIER)


def test_a_gitignore_rule_that_explains_the_miss_comes_first(tmp_path, capsys):
    root = write_tree(tmp_path, {"AGENTS.md": "See `changelog.d/1.draft.md`.\n", ".gitignore": "*.draft.md\n", **KEPT, **TOWNCRIER})
    [(_, status, why)] = _claims(capsys, root)[1]
    assert status == "unresolved" and ".gitignore:1 (`*.draft.md`) ignores it" in why and "a release deletes" not in why


def test_a_brace_names_the_alternative_that_is_no_fragment(tmp_path, capsys):
    root = write_tree(tmp_path, {"AGENTS.md": "See `{changelog.d,gen}/1.fixed.md`.\n", **KEPT, **TOWNCRIER})
    assert _claims(capsys, root)[1][0][1:] == ("unresolved", "gen/1.fixed.md: tried gen/1.fixed.md")


def test_a_fragment_below_the_root_is_not_read_as_a_configured_branch(tmp_path, capsys):
    """``changelog.d`` is no directory at the root here, so only the fragment reading keeps the branch pattern from naming it."""
    hook = ("repos:\n  - repo: x\n    hooks:\n      - id: no-commit-to-branch\n        args: [--pattern, 'changelog.d/.*']\n")
    root = write_tree(tmp_path, {"sub/AGENTS.md": "See `changelog.d/1.fixed`.\n", "sub/changelog.d/.gitkeep": "", ".pre-commit-config.yaml": hook,
                                 "pyproject.toml": '[tool.towncrier]\ndirectory = "sub/changelog.d"\n'})
    [(_, status, why)] = _claims(capsys, root)[1]
    assert status == "unresolved" and why.startswith("sub/changelog.d/ exists but sub/changelog.d/1.fixed does not; a changelog fragment of ")


@pytest.mark.parametrize("name", ["changelog.d/1.fixed.md", "changelog.d/*.fixed.md"], ids=["path", "glob"])
def test_the_nearest_directory_of_the_name_decides(tmp_path, capsys, name):
    """``sub/changelog.d/`` comes first for ``sub/AGENTS.md`` and is no fragment directory, though the root's ``changelog.d/`` is."""
    root = write_tree(tmp_path, {**TOWNCRIER, **KEPT, "AGENTS.md": "No claim.\n", "sub/AGENTS.md": f"See `{name}`.\n", "sub/changelog.d/keep.c": ""})
    code, [(_, status, why)] = _claims(capsys, root)
    assert (code, status) == (1, "fail") and why.startswith("sub/changelog.d/ exists but ")


# ---------- which occurrence of the baseline a missing fragment keeps ----------
ITEM = "- `changelog.d/`\n  - `{0}`\n"
SOURCE = "- In `src/`, read `{0}`.\n"
BOTH = {**TOWNCRIER, **KEPT, "src/keep.c": "", "changelog.d/1.run.md": "", "src/1.run.md": ""}


@pytest.mark.parametrize("name", ["1.run.md", "*.run.md"], ids=["name", "glob"])
def test_a_second_mention_that_meant_another_file_still_regresses(tmp_path, capsys, name):
    gone = {"changelog.d/1.run.md": None, "src/1.run.md": None}
    *_, (code, claims) = _release(capsys, tmp_path, (ITEM + SOURCE).format(name), BOTH, gone)
    assert (code, [s for c, s, _ in claims if c == name]) == (1, ["unresolved", "fail_regressed"])


@pytest.mark.parametrize("name", ["1.run.md", "*.run.md"], ids=["name", "glob"])
def test_a_new_mention_does_not_regress_on_the_occurrence_the_fragment_kept(tmp_path, capsys, name):
    files = {k: v for k, v in BOTH.items() if k != "src/1.run.md"}
    after = {"changelog.d/1.run.md": None, "AGENTS.md": (ITEM + SOURCE).format(name)}
    *_, (code, claims) = _release(capsys, tmp_path, ITEM.format(name), files, after)
    assert (code, [s for c, s, _ in claims if c == name]) == (0, ["unresolved", "unresolved"])


def test_a_fragment_missing_at_the_baseline_too_keeps_no_occurrence_of_another_file(tmp_path, capsys):
    files = {k: v for k, v in BOTH.items() if k != "changelog.d/1.run.md"}
    before, _, (code, claims) = _release(capsys, tmp_path, (ITEM + SOURCE).format("1.run.md"), files, {"src/1.run.md": None})
    assert [s for c, s, _ in before[1] if c == "1.run.md"] == ["unresolved", "ok_basename"]
    assert (code, [s for c, s, _ in claims if c == "1.run.md"]) == (1, ["unresolved", "fail_regressed"])


def test_a_fragment_that_failed_at_the_baseline_leaves_the_regression_to_the_mention_that_resolved(tmp_path, capsys):
    """The baseline predates the config, so the item's own place was a ``fail`` there and only the other mention resolved."""
    files = {**KEPT, "src/keep.c": "", "src/1.run.md": ""}
    before, _, (code, claims) = _release(capsys, tmp_path, (ITEM + SOURCE).format("1.run.md"), files, {"src/1.run.md": None, **TOWNCRIER})
    assert [s for c, s, _ in before[1] if c == "1.run.md"] == ["fail", "ok_basename"]
    assert (code, [s for c, s, _ in claims if c == "1.run.md"]) == (1, ["unresolved", "fail_regressed"])


@pytest.mark.parametrize("name", ["changelog.d/1.fixed.md", "changelog.d/*.fixed.md"], ids=["path", "glob"])
def test_a_claim_the_baseline_resolved_to_a_file_of_another_directory_still_regresses(tmp_path, capsys, name):
    """``sub/AGENTS.md`` meant ``sub/changelog.d/``, which goes; only the root ``changelog.d/`` is the fragment directory."""
    files = {**TOWNCRIER, **KEPT, "sub/AGENTS.md": f"See `{name}`.\n", "sub/changelog.d/1.fixed.md": ""}
    *_, (code, claims) = _release(capsys, tmp_path, "No claim.\n", files, {"sub/changelog.d/1.fixed.md": None})
    assert (code, [(c, s) for c, s, _ in claims]) == (1, [(name, "fail_regressed")])
    # that report as the next baseline, the tree unchanged: the regression is known, not fixed, and keeps its target
    base = str(tmp_path / "base.json")
    for held in (str(tmp_path / "held.json"), str(tmp_path / "again.json")):
        code, doc = scan(capsys, tmp_path / "r", None, "--fail-on", "fail", "--baseline", base, "--out", held)
        base = held
    block, [claim] = doc["data"]["baseline"], doc["data"]["claims"]
    assert (code, claim["status"], block["known"], block["new"], block["fixed"]) == (0, "fail_regressed", 1, 0, 0)
    assert claim.get("match", claim.get("matches")) in ("sub/changelog.d/1.fixed.md", ["sub/changelog.d/1.fixed.md"])


def test_a_mention_the_baseline_resolved_to_a_fragment_stays_exempt_beside_a_held_regression(tmp_path, capsys):
    """The held regression is the second mention's place only, so the release still exempts the first."""
    root, base = write_tree(tmp_path / "r", {"AGENTS.md": (ITEM + SOURCE).format("1.run.md"), **BOTH}), str(tmp_path / "base.json")
    held = str(tmp_path / "held.json")
    _claims(capsys, root, "--out", base)
    (root / "src/1.run.md").unlink()
    _claims(capsys, root, "--baseline", base, "--out", held)
    (root / "changelog.d/1.run.md").unlink()
    code, claims = _claims(capsys, root, "--baseline", held)
    assert (code, [s for c, s, _ in claims if c == "1.run.md"]) == (0, ["unresolved", "fail_regressed"])
