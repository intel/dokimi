# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1601: ``gitignored = "ignore"`` in ``.dokimi/scan.toml`` settles every claim a tracked ``.gitignore`` ignores.

Each test cites the line of ``docs/repo-evaluation-contract.md`` it checks: the ``.gitignore`` paragraph of the path
claims, and the ``.dokimi/scan.toml`` entry that holds ``gitignored``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from dokimi.cli import build_parser
from dokimi.commands.repo_scan import scan_subjects
from dokimi.repos.l0.config import apply_config, parse_config
from dokimi.report.summary import render, summarize

TREE = {
    ".gitignore": ".asv/\ndoc/generated/\n",
    "pkg/.gitignore": "*.cxx\n",
    "pkg/keep.py": "x = 1\n",
    "scripts/build.sh": "echo hi\n",
    "doc/index.md": "# Docs\n",
    "AGENTS.md": "### Notes\n\n- Build with `scripts/build.sh`.\n- Benchmark results go to `.asv/`.\n"
                 "- The API pages are written to `doc/generated/`.\n- Generated sources are `pkg/*.cxx`.\n"
                 "- The old script is `scripts/old.sh`.\n- The binary is `out/bin.so`.\n",
}
SETTLED = [".asv/", "doc/generated/", "pkg/*.cxx"]


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, scan_toml: str | None, *flags: str) -> tuple[int, dict[str, Any]]:
    if scan_toml is not None:
        _write(root, {".dokimi/scan.toml": scan_toml})
    args = build_parser().parse_args(["repo", "scan", str(root), *flags, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)


def _by_claim(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["claim"]: c for c in data["claims"]}


def test_gitignored_ignore_settles_every_gitignored_claim_and_counts_it_as_ignored(tmp_path, capsys):
    # contract: the `.dokimi/scan.toml` entry, "`gitignored = "ignore"` makes each such claim `unresolved_ignored`"
    _, doc = _scan(capsys, _write(tmp_path, TREE), 'gitignored = "ignore"\n')
    data, claims = doc["data"], _by_claim(doc["data"])
    assert [claims[c]["status"] for c in SETTLED] == ["unresolved_ignored"] * 3
    assert claims[".asv/"]["why"].startswith(
        'ignored by .dokimi/scan.toml (`gitignored = "ignore"`): .gitignore:1 (`.asv/`)')
    assert data["counts"]["unresolved"] == 4 and data["counts"]["ignored"] == 3  # `out/bin.so` is still open
    assert data["by_file"]["AGENTS.md"]["ignored"] == data["by_kind"]["path"]["ignored"] == 3
    assert doc["summary"]["claims"]["ignored"] == 3
    assert data["incomplete"] is False


def test_scan_config_lists_the_setting_with_its_hit_count(tmp_path, capsys):
    # contract: "The `scan_config` block lists `gitignored` and `gitignored_hits`"
    _, doc = _scan(capsys, _write(tmp_path, TREE), 'gitignored = "ignore"\n')
    assert doc["data"]["scan_config"]["gitignored"] == "ignore"
    assert doc["data"]["scan_config"]["gitignored_hits"] == 3


@pytest.mark.parametrize("toml", [None, 'gitignored = "unresolved"\n'])
def test_the_default_keeps_a_gitignored_claim_unresolved(tmp_path, capsys, toml):
    # contract: "`gitignored = "unresolved"` (the default) leaves a claim a tracked `.gitignore` ignores `unresolved`"
    _, doc = _scan(capsys, _write(tmp_path, TREE), toml)
    claims = _by_claim(doc["data"])
    assert [claims[c]["status"] for c in SETTLED] == ["unresolved"] * 3
    assert "ignored" not in doc["data"]["counts"]
    assert doc["data"]["scan_config"]["gitignored_hits"] == 0
    assert claims[".asv/"]["gitignore"] == ".gitignore:1 (`.asv/`)"
    assert "gitignore" not in claims["scripts/build.sh"]


def test_a_fail_claim_and_a_claim_no_rule_matches_are_not_touched(tmp_path, capsys):
    # contract: "A `fail` claim and an `unresolved` claim no `.gitignore` rule matches ... are not touched"
    _, doc = _scan(capsys, _write(tmp_path, TREE), 'gitignored = "ignore"\n')
    claims = _by_claim(doc["data"])
    assert claims["scripts/old.sh"]["status"] == "fail"
    assert claims["out/bin.so"]["status"] == "unresolved"
    assert "gitignore" not in claims["out/bin.so"]


def test_a_brace_claim_under_a_gitignored_directory_is_settled(tmp_path, capsys):
    # contract: "`gitignored = "ignore"` makes each such claim `unresolved_ignored`", a brace claim too
    files = {".gitignore": "out/\n", "AGENTS.md": "The binaries are `out/{a,b}.bin`.\n"}
    _, doc = _scan(capsys, _write(tmp_path, files), 'gitignored = "ignore"\n')
    claim = _by_claim(doc["data"])["out/{a,b}.bin"]
    assert claim["status"] == "unresolved_ignored"
    assert claim["gitignore"] == ".gitignore:1 (`out/`)"
    assert doc["data"]["scan_config"]["gitignored_hits"] == 1


def test_an_anchored_rule_keeps_a_misspelled_path_its_own_status(tmp_path, capsys):
    # contract: "an anchored rule such as `doc/reference/generated/` does not match a misspelled path"
    files = {**TREE, "AGENTS.md": "Pages go to `doc/generated/` and `doc/genrated/`.\n"}
    _, doc = _scan(capsys, _write(tmp_path, files), 'gitignored = "ignore"\n')
    claims = _by_claim(doc["data"])
    assert claims["doc/generated/"]["status"] == "unresolved_ignored"
    assert claims["doc/genrated/"]["status"] == "fail"


@pytest.mark.parametrize("value", ['"bogus"', "true"])
def test_another_value_is_a_config_error_that_drops_the_settings(tmp_path, capsys, value):
    # contract: "Any other value is an error, as for `identifiers`" (and a file with an error discards every setting)
    code, doc = _scan(capsys, _write(tmp_path, TREE), f'identifiers = "fail"\ngitignored = {value}\n', "--fail-on", "fail")
    data = doc["data"]
    assert data["incomplete"] is True and any("gitignored must be one of unresolved, ignore" in e
                                              for e in data["scan_config"]["errors"])
    assert _by_claim(data)[".asv/"]["status"] == "unresolved"
    assert data["scan_config"]["identifiers"] == "unresolved" and code == 1


def test_gitignore_typo_stays_an_unknown_key():
    # contract: "a file with any error (bad TOML, an unknown key ...)"
    assert "unknown key(s) gitignore" in parse_config('gitignore = "ignore"\n').errors[0]
    assert parse_config('gitignored = "ignore"\n').errors == ()


def test_only_a_framework_claim_still_unresolved_is_settled():
    # contract: "a claim a `.gitignore` rule made `unresolved` carries the rule" and only the scan's own claims are settled
    claims = [{"source": source, "status": status, "kind": "path", "claim": f"{source}-{status}", "gitignore": ".gitignore:1 (`x/`)"}
              for source, status in [("framework", "unresolved"), ("repository", "unresolved"),
                                     ("framework", "unresolved_identifier")]]
    block = apply_config(claims, parse_config('gitignored = "ignore"\n'))
    assert [c["status"] for c in claims] == ["unresolved_ignored", "unresolved", "unresolved_identifier"]
    assert block["gitignored_hits"] == 1


def test_a_claim_keeps_the_first_200_characters_of_its_context_and_the_rule_only_when_set():
    from dokimi.repos.l0.core import Claim

    assert len(Claim("a.md", 1, "path", "x", "ok", "why", "c" * 300).to_dict()["ctx"]) == 200
    assert "gitignore" not in Claim("a.md", 1, "path", "x", "ok", "why").to_dict()


def test_an_ignore_entry_that_also_matches_is_applied_first_and_counts_for_one_rule_only(tmp_path, capsys):
    # contract: "An `[[ignore]]` entry that also matches a claim is applied first, and a claim counts for that rule only"
    toml = 'gitignored = "ignore"\n[[ignore]]\npattern = ".asv/"\nreason = "benchmark results"\n'
    _, doc = _scan(capsys, _write(tmp_path, TREE), toml)
    block, claims = doc["data"]["scan_config"], _by_claim(doc["data"])
    assert block["ignore"][0]["hits"] == 1 and block["gitignored_hits"] == 2
    assert "`.asv/`: benchmark results" in claims[".asv/"]["why"]
    assert doc["data"]["counts"]["ignored"] == 3


def test_an_ignored_claim_is_no_finding_and_no_annotation_or_sarif_result(tmp_path, capsys):
    # contract: "`unresolved_ignored`" is never a finding (the `.dokimi/scan.toml` entry)
    def findings(toml: str | None, root: Path) -> tuple[list[str], str, list[Any]]:
        _, doc = _scan(capsys, _write(root, TREE), toml)
        names = [f["message"] for s in scan_subjects(doc["data"]) for f in s["findings"]]
        (root / "out").mkdir()
        (root / "out" / "scan.json").write_text(json.dumps(doc), encoding="utf-8")
        report = summarize([str(root / "out")])
        return names, render(report, "annotations"), json.loads(render(report, "sarif"))["runs"][0]["results"]

    names, annotations, results = findings('gitignored = "ignore"\n', tmp_path / "on")
    assert not [n for n in names if any(c in n for c in SETTLED)]
    assert not [line for line in annotations.splitlines() if any(c in line for c in SETTLED)]
    assert not [r for r in results if any(c in json.dumps(r) for c in SETTLED)]
    assert any("out/bin.so" in n for n in names)
    base, _, _ = findings(None, tmp_path / "off")
    assert [n for n in base if any(c in n for c in SETTLED)]


class _Counted(dict):
    reads = 0

    def items(self):
        type(self).reads += len(self)
        return super().items()

    def __iter__(self):
        type(self).reads += len(self)
        return super().__iter__()


def test_adding_a_claim_does_not_read_every_earlier_gitignored_reason(tmp_path):
    # AGENTS.md: no growth without a rationale; 400 distinct ignored paths must not cost 400 reads of the cache each
    from dokimi.repos.l0.core import Scan
    from dokimi.repos.source import WorkTree

    scan = Scan(WorkTree(_write(tmp_path, {".gitignore": "out/\n"})), frozenset())
    scan._cache["gitignored"] = _Counted()
    reasons = [scan._missing([f"out/result{i}.bin"], False, f"`out/result{i}.bin` is not in the tree") for i in range(400)]
    for i, (status, why) in enumerate(reasons):
        scan.add("AGENTS.md", i, "path", f"out/result{i}.bin", status, why + " (a note)")
    assert {c.gitignore for c in scan.claims} == {".gitignore:1 (`out/`)"}
    assert _Counted.reads < 400


def test_rule_of_finds_the_recorded_reason_by_its_longest_tail_and_names_no_rule_for_an_unrecorded_one():
    from dokimi.repos.l0.gitignore import IGNORES_IT, rule_of

    seen = {"`out/a.bin` is not in the tree;" + IGNORES_IT: ".gitignore:1 (`out/`)"}
    exact = "`out/a.bin` is not in the tree;" + IGNORES_IT
    assert rule_of(seen, exact + " (a note)") == ".gitignore:1 (`out/`)"
    assert rule_of(seen, "out/a.bin: " + exact) == ".gitignore:1 (`out/`)"
    assert rule_of(seen, "out/b.bin: tried: " + exact) == ".gitignore:1 (`out/`)"
    assert rule_of(seen, "out/b.bin: `x` is not in the tree;" + IGNORES_IT) == ""
    assert rule_of(seen, "`out/a.bin` is not in the tree") == ""


def test_adding_many_brace_claims_does_not_read_every_earlier_gitignored_reason(tmp_path):
    # `braces.combine` puts the alternative before the reason, so the exact lookup misses: it must still not walk the cache
    from dokimi.repos.l0.braces import combine
    from dokimi.repos.l0.core import Scan
    from dokimi.repos.source import WorkTree

    scan = Scan(WorkTree(_write(tmp_path, {".gitignore": "out/\n"})), frozenset())
    scan._cache["gitignored"] = _Counted()
    _Counted.reads = 0
    for i in range(400):
        verdicts = [(f"out/{c}{i}.bin", *scan._missing([f"out/{c}{i}.bin"], False, f"`out/{c}{i}.bin` is not in the tree")) for c in "ab"]
        status, why = combine(verdicts)
        scan.add("AGENTS.md", i, "path", f"out/{{a,b}}{i}.bin", status, why)
    assert {c.gitignore for c in scan.claims} == {".gitignore:1 (`out/`)"}
    assert _Counted.reads < 400


BASE_TREE = {
    ".gitignore": "build/\n*.cxx\n",
    "pkg/core/mod.pyx": "",
    "AGENTS.md": "- Cython writes `pkg/core/mod.cxx` and `pkg/legacy/old.cxx`.\n- CMake builds in `build/`, the docs in `docs/build/`.\n",
}


def _claims(capsys, tmp_path, files, toml):
    _, doc = _scan(capsys, _write(tmp_path, files), toml)
    return _by_claim(doc["data"]), doc["data"]


def test_an_unanchored_rule_settles_only_a_path_whose_directory_the_tree_has(tmp_path, capsys):
    # contract: an unanchored rule explains a missing path only when the directory above the segment it matched exists
    claims, data = _claims(capsys, tmp_path, BASE_TREE, 'gitignored = "ignore"\n')
    assert [claims[c]["status"] for c in ("pkg/core/mod.cxx", "build/")] == ["unresolved_ignored"] * 2
    for gone in ("pkg/legacy/old.cxx", "docs/build/"):
        assert claims[gone]["status"] == "unresolved" and claims[gone]["why"] == f"tried {gone.rstrip('/')}"
        assert "gitignore" not in claims[gone]
    assert data["scan_config"]["gitignored_hits"] == 2
    assert data["counts"]["unresolved"] == 4 and data["counts"]["ignored"] == 2


def test_a_dropped_rule_no_longer_calls_the_path_likely_generated(tmp_path, capsys):
    # contract: a path under a directory the tree lacks carries no rule and keeps the reason it has without one
    claims, _ = _claims(capsys, tmp_path, BASE_TREE, None)
    assert "likely generated" in claims["pkg/core/mod.cxx"]["why"] and "likely generated" in claims["build/"]["why"]
    for gone in ("pkg/legacy/old.cxx", "docs/build/"):
        assert claims[gone]["status"] == "unresolved" and "likely generated" not in claims[gone]["why"]


def test_a_path_inside_a_generated_directory_keeps_the_rule(tmp_path, capsys):
    # contract: `build/lib.linux-x86_64/` is matched at `build`, under the root
    files = {**BASE_TREE, "AGENTS.md": "The wheel is built in `build/lib.linux-x86_64/` and `build/lib/x86/mod.so`.\n"}
    claims, _ = _claims(capsys, tmp_path, files, 'gitignored = "ignore"\n')
    assert [claims[c]["status"] for c in ("build/lib.linux-x86_64/", "build/lib/x86/mod.so")] == ["unresolved_ignored"] * 2


def test_an_anchored_rule_still_matches_below_a_missing_parent(tmp_path, capsys):
    # contract: "an anchored rule such as `doc/reference/generated/` ... still matches below a missing parent"
    files = {".gitignore": "out/gen/\n", "pkg/a.py": "", "AGENTS.md": "Output goes to `out/gen/` and `out/gen/x.bin`.\n"}
    claims, _ = _claims(capsys, tmp_path, files, 'gitignored = "ignore"\n')
    assert [claims[c]["status"] for c in ("out/gen/", "out/gen/x.bin")] == ["unresolved_ignored"] * 2


def test_a_glob_is_judged_at_its_literal_directory_prefix(tmp_path, capsys):
    # contract: "A glob is judged at its literal directory prefix (`dpctl/**/*.cxx` at `dpctl/`)"
    files = {**BASE_TREE, "AGENTS.md": "Outputs: `pkg/**/*.cxx`, `pkg/core/*.cxx`, `pkg/legacy/*.cxx`, `legacy/*.cxx`.\n"}
    claims, _ = _claims(capsys, tmp_path, files, 'gitignored = "ignore"\n')
    assert [claims[c]["status"] for c in ("pkg/**/*.cxx", "pkg/core/*.cxx")] == ["unresolved_ignored"] * 2
    for gone in ("pkg/legacy/*.cxx", "legacy/*.cxx"):
        assert claims[gone]["status"] != "unresolved_ignored" and "gitignore" not in claims[gone]


def test_a_glob_does_not_borrow_its_directory_from_another_base(tmp_path, capsys):
    # contract: a glob is judged at its literal directory prefix, at the base whose rule ignores it
    files = {"guide/.gitignore": "*.cxx\n", "pkg/a.py": "", "guide/AGENTS.md": "Outputs: `pkg/**/*.cxx`.\n"}
    claims, _ = _claims(capsys, tmp_path, files, 'gitignored = "ignore"\n')
    assert claims["pkg/**/*.cxx"]["status"] == "unresolved" and "gitignore" not in claims["pkg/**/*.cxx"]
    kept = {**files, "guide/pkg/b.py": ""}
    claims, _ = _claims(capsys, tmp_path / "kept", kept, 'gitignored = "ignore"\n')
    assert claims["pkg/**/*.cxx"]["status"] == "unresolved_ignored"


def test_a_glob_below_an_ignored_directory_and_one_at_the_root_keep_the_rule(tmp_path, capsys):
    # contract: a rule matched at a directory the tree has explains the glob below it; so does a root glob
    files = {".gitignore": "build/\n*.cxx\n", "src/a.py": "", "AGENTS.md": "Built: `build/lib/*.bin`, `*/gen/*.cxx`.\n"}
    claims, _ = _claims(capsys, tmp_path, files, 'gitignored = "ignore"\n')
    assert [claims[c]["status"] for c in ("build/lib/*.bin", "*/gen/*.cxx")] == ["unresolved_ignored"] * 2


def test_a_directory_whose_probed_files_are_ignored_counts_as_the_matched_segment(tmp_path, capsys):
    # contract: a directory every probed file of which is ignored is the segment the rule matched
    files = {".gitignore": "*\n!*/\n", "src/a.py": "", "AGENTS.md": "Output goes to `gen/` and `docs/gen/`.\n"}
    claims, _ = _claims(capsys, tmp_path, files, 'gitignored = "ignore"\n')
    assert claims["gen/"]["status"] == "unresolved_ignored"
    assert claims["docs/gen/"]["status"] != "unresolved_ignored" and "gitignore" not in claims["docs/gen/"]
