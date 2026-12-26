# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2137 (folded into #2136): a dotted name whose last segment holds a ``*`` wildcard is looked up in the module it names.

Each test checks the ``*`` wildcard paragraph of §8 in ``docs/repo-evaluation-contract.md``.
"""

from __future__ import annotations

import pytest

from tests.identifier_scan import scan_claims

NAME = "pkg.bench.time_*"
UTIL = {"other/util.py": "time_budget = 1\n", "pkg/__init__.py": ""}
WHOLE = "`time_*` matches `time_budget` in other/util.py"
MISSED = "`time_*` not found in tracked non-doc files of {} (no word matches it); outside it, " + WHOLE
NUMPY = {"pyproject.toml": '[project]\nname = "mine"\ndependencies = ["numpy>=1"]\n'}


def _claims(tmp_path, capsys, files: dict[str, str], name: str = NAME) -> tuple[int, list[tuple[str, str, str]]]:
    return scan_claims(tmp_path, capsys, {"AGENTS.md": f"- Each `{name}` runs.\n", **files})


@pytest.mark.parametrize(("files", "name", "why"), [
    ({"pkg/bench.py": "def time_z(): pass\ndef time_fft(): pass\n"}, NAME, "`time_*` matches `time_fft` in pkg/bench.py"),
    ({"pkg/bench.py": "def time_fft(): pass\n"}, NAME + "()", "`time_*` matches `time_fft` in pkg/bench.py"),
    ({"pkg/a.py": "x = 1\n", "pkg/b.py": "time_fft = 1\n"}, "pkg.time_*", "`time_*` matches `time_fft` in pkg/b.py"),
    ({"pkg/bench.py": "class Suite:\n    def time_fft(self): pass\n"}, "pkg.bench.Suite.time_*", WHOLE),
    ({"pkg/bench.py": "def __getattr__(name): pass\n"}, NAME, WHOLE),
    ({"src/ext.c": "int _ext;\n", "setup.py": 'Extension("pkg._ext", ["src/ext.c"])\n'}, "pkg._ext.time_*", WHOLE),
    ({"pkg/a.py": "time_fft = 1\n", "pkg/time_data.json": "{}\n", "oth/time_x.py": "x = 1\n"}, "pkg.time_*", "`time_*` matches `time_fft` in pkg/a.py"),
    ({"pkg/a.py": "my_time = 1\n", "pkg/sub/a_time.py": "x = 1\n"}, "pkg.*_time", "`*_time` matches `my_time` in pkg/a.py"),
    ({"pkg/sub/a.py": "time_fft = 1\n"}, "pkg.sub.time_*", "`time_*` matches `time_fft` in pkg/sub/a.py"),
], ids=["module", "call", "package", "attribute-of-a-class", "open-scope", "extension", "data-file-of-the-name", "module-of-a-subdirectory",
        "directory-with-no-init"])
def test_a_match_in_the_module_or_where_a_plain_name_is_looked_up_is_ok(tmp_path, capsys, files, name, why):
    assert _claims(tmp_path, capsys, {**UTIL, **files}, name) == (0, [(name.removesuffix("()"), "ok", why)])


@pytest.mark.parametrize(("files", "name", "why"), [
    ({"pkg/bench.py": "x = 1\n"}, NAME, MISSED.format("pkg/bench.py")),
    ({"pkg/bench.py": "x = 1\n"}, "pkg.time_*", MISSED.format("the package pkg/")),
    ({"pkg/bench.py": "x = 1\n"}, "pkg.bench.gone_*", "`gone_*` not found in tracked non-doc files (no word matches it)"),
    ({}, NAME, "pkg/bench.py or pkg/bench/__init__.py not in the tree"),
    ({"pkg/a_x.py": "x = 1\n"}, "pkg.gone.a_*", "pkg/gone.py or pkg/gone/__init__.py not in the tree"),
    ({"logging.py": "x = 1\n"}, "logging.time_*", MISSED.format("logging.py")),
    ({"pkg/bench.py": "x = 1\n"}, "pkg.bench.Suite.time_*", "`Suite` not found in tracked non-doc files of pkg/bench.py"),
], ids=["module", "package", "no-word", "no-module", "no-module-beside-a-match", "root-module-of-a-standard-name", "no-attribute"])
def test_no_match_in_the_module_fails_as_a_plain_attribute_does(tmp_path, capsys, files, name, why):
    assert _claims(tmp_path, capsys, {**UTIL, **files}, name) == (1, [(name, "fail", why)])


def test_a_pattern_after_a_missing_module_part_has_the_status_of_a_plain_name_there(tmp_path, capsys):
    files = {**UTIL, "AGENTS.md": "- Each `pkg.gone.time_*` and `pkg.gone.time_fft` runs.\n", "other/util.py": "time_fft = 1\n"}
    code, claims = _claims(tmp_path / "nowhere", capsys, files)
    assert (code, [(c, s) for c, s, _ in claims]) == (1, [("pkg.gone.time_*", "fail"), ("pkg.gone.time_fft", "fail")])
    _, claims = _claims(tmp_path / "outside", capsys, {**files, "vendor/x.py": "gone = 1\n"})
    status = {c: s for c, s, _ in claims}
    assert status["pkg.gone.time_*"] == status["pkg.gone.time_fft"]


@pytest.mark.parametrize(("name", "code", "status"), [(NAME, 1, "fail"), ("app.time_*", 0, "unresolved_identifier")])
def test_the_default_identifiers_setting_reads_it_as_a_plain_dotted_name(tmp_path, capsys, name, code, status):
    files = {**UTIL, ".github/dokimi/scan.toml": "", "pkg/bench.py": "x = 1\n", "app.py": "x = 1\n"}
    got, claims = _claims(tmp_path, capsys, files, name)
    assert (got, [s for _, s, _ in claims]) == (code, [status])


def test_an_upper_case_pattern_no_file_matches_is_unresolved(tmp_path, capsys):
    code, claims = _claims(tmp_path, capsys, {**UTIL, "pkg/bench.py": "x = 1\n"}, "pkg.bench.MKL_*")
    assert (code, [s for _, s, _ in claims]) == (0, ["unresolved"])


@pytest.mark.parametrize("name", ["pkg.*", "pkg.bench.*", "tests.test_*", "tests.unit_*", "pkg.time_*.x", "pk*.time_*", "pkg..time_*", "scripts.run_*",
                                  "conf.*", "*.py", "test_*.py", "requirements*.txt", "github.head_*"])
def test_a_glob_of_files_or_modules_and_a_star_with_no_name_give_no_identifier_claim(tmp_path, capsys, name):
    files = {**UTIL, "pkg/bench.py": "x = 1\n", "tests/__init__.py": "", "tests/test_a.py": "def test_x(): pass\n",
             "tests/unit_b/c.py": "unit_x = 1\n", "scripts/run_a.py": "x = 1\n", "conf.py": "x = 1\n", "requirements-dev.txt": "numpy\n"}
    assert _claims(tmp_path, capsys, files, name) == (0, [])


def test_a_declared_dependency_is_unresolved_and_a_typo_of_a_package_fails(tmp_path, capsys):
    files = {**UTIL, **NUMPY, "pkg/bench.py": "x = 1\n"}
    code, claims = _claims(tmp_path / "a", capsys, files, "numpy.random.*_normal")
    assert (code, [s for _, s, _ in claims]) == (0, ["unresolved"]) and "numpy is a dependency declared in pyproject.toml" in claims[0][2]
    code, claims = _claims(tmp_path / "b", capsys, files, "pgk.bench.time_*")
    assert (code, [s for _, s, _ in claims]) == (1, ["fail"]) and "did you mean `pkg`?" in claims[0][2]


def test_a_package_reached_through_a_link_is_looked_up_in_the_whole_tree(tmp_path, capsys):
    (tmp_path / "real").mkdir()
    (tmp_path / "pkg").symlink_to("real", target_is_directory=True)
    files = {"other/util.py": "time_budget = 1\n", "real/__init__.py": "x = 1\n"}
    assert _claims(tmp_path, capsys, files, "pkg.time_*") == (0, [("pkg.time_*", "ok", WHOLE)])


@pytest.mark.parametrize(("files", "name", "status", "end"), [
    ({"pkg/mod.py": "time_fft = 1\n"}, "mod.time_*", "ok", "in pkg/mod.py"),
    ({"pkg/mod.py": "x = 1\n"}, "mod.time_*", "fail", WHOLE),
    ({"pkg/logging.py": "time_fft = 1\n"}, "logging.time_*", "ok", "in pkg/logging.py"),
    ({"pkg/logging.py": "x = 1\n"}, "logging.time_*", "unresolved", "; `logging` may be the standard library module"),
    ({"pkg/numpy.py": "x = 1\n", **NUMPY}, "numpy.time_*", "unresolved", "; `numpy` may be the declared dependency numpy"),
    ({"pkg/mod.py": "x = 1\n", "lib/mod.py": "time_z = 1\n"}, "mod.time_*", "unresolved", "; `mod` may be lib/mod.py, which has it"),
    ({"pkg/mod.py": "x = 1\n", "lib/mod/__init__.py": "time_z = 1\n"}, "mod.time_*", "unresolved", "; `mod` may be lib/mod, which has it"),
    ({"pkg/mod.py": "x = 1\n", "lib/mod.py": "x = 1\n"}, "mod.time_*", "fail", WHOLE),
    ({"pkg/mod.py": "x = 1\n", "lib/mod/a.py": "time_z = 1\n"}, "mod.time_*", "fail", WHOLE),
], ids=["match", "no-match", "standard-name-with-a-match", "standard-library", "dependency", "module-elsewhere", "package-elsewhere", "elsewhere-without-it",
        "directory-elsewhere"])
def test_a_name_relative_to_a_nested_guidance_file(tmp_path, capsys, files, name, status, end):
    code, claims = scan_claims(tmp_path, capsys, {**UTIL, "pkg/AGENTS.md": f"- Each `{name}` runs.\n", **files})
    assert (code, [(c, s) for c, s, _ in claims]) == (int(status == "fail"), [(name, status)])
    assert claims[0][2].endswith(end)


def test_a_glob_of_modules_in_a_nested_guidance_file_gives_no_claim(tmp_path, capsys):
    files = {"pkg/AGENTS.md": "- Each `sub.test_*` runs.\n", "pkg/sub/__init__.py": "", "pkg/sub/test_a.py": "x = 1\n"}
    assert scan_claims(tmp_path, capsys, {**UTIL, **files}) == (0, [])


def test_a_path_on_the_line_does_not_change_where_a_dotted_pattern_is_looked_up(tmp_path, capsys):
    files = {**UTIL, "AGENTS.md": f"Each `{NAME}` and `other/util.py`.\n", "pkg/bench.py": "time_fft = 1\n"}
    assert scan_claims(tmp_path, capsys, files)[1] == [(NAME, "ok", "`time_*` matches `time_fft` in pkg/bench.py")]
