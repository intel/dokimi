# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Code spans of the shapes #1747, #2075 and #2092 add to the identifier claims, end to end through ``repo scan``.

#1747: a SCREAMING_CASE name or a capital-first word after leading underscores (``_FFT_PRIVATE``, ``_Fft``).
#2075: an acronym with one word after it (``MKLMemory``), the issue's reproduction.
#2092: a name with ``*`` wildcards (``time_*``), the issue's reproduction (contract §8, identifier claims).
#2138: an acronym that holds a digit (``UTF8String``), the issue's reproduction.
#2139: a lowercase-first word with a capital after leading underscores (``_fooBar``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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


def test_a_private_lowercase_first_mixed_name_is_ok_and_fails_once_renamed(tmp_path, capsys):
    names = ["_fooBar", "__getItem", "_fooBAR"]
    files = {"AGENTS.md": "# AGENTS.md\n\n" + "".join(f"- `{n}` is a helper.\n" for n in names),
             ".github/dokimi/scan.toml": 'identifiers = "fail"\n',
             "pkg/a.py": "".join(f"def {n}():\n    pass\n" for n in names)}
    exit_code, claims = _run(tmp_path, files, "--fail-on", "fail", capsys=capsys)
    assert (exit_code, _statuses(claims)) == (0, dict.fromkeys(names, "ok"))
    renamed = {**files, "pkg/a.py": files["pkg/a.py"].replace("def ", "def my")}
    exit_code, claims = _run(tmp_path, renamed, "--fail-on", "fail", capsys=capsys)
    assert (exit_code, _statuses(claims)) == (1, dict.fromkeys(names, "fail"))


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


def test_an_acronym_class_with_a_digit_is_ok_and_fails_once_renamed(tmp_path, capsys):
    names = ["UTF8String", "HTTP2Server", "X509Name", "D3DDevice"]
    files = {"AGENTS.md": "# AGENTS.md\n\n" + "".join(f"- `{n}` is a class.\n" for n in names),
             ".github/dokimi/scan.toml": 'identifiers = "fail"\n',
             "pkg/a.py": "".join(f"class {n}:\n    pass\n" for n in names)}
    exit_code, claims = _run(tmp_path, files, "--fail-on", "fail", capsys=capsys)
    assert (exit_code, _statuses(claims)) == (0, dict.fromkeys(names, "ok"))
    renamed = {**files, "pkg/a.py": files["pkg/a.py"].replace("class ", "class My")}
    exit_code, claims = _run(tmp_path, renamed, "--fail-on", "fail", capsys=capsys)
    assert (exit_code, _statuses(claims)) == (1, dict.fromkeys(names, "fail"))


def test_an_encoding_or_platform_name_with_a_digit_keeps_its_reading(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- `UTF8`, `SHA256`, `X86`, `UTF8s`, `CPUs`, `URLs`, `MP3s` and `H2O`.\n"
    files = {"AGENTS.md": agents, ".github/dokimi/scan.toml": 'identifiers = "fail"\n', "pkg/a.py": "x = 1\n"}
    exit_code, claims = _run(tmp_path, files, "--fail-on", "fail", capsys=capsys)
    assert (exit_code, _statuses(claims)) == (0, {"UTF8": "unresolved", "SHA256": "unresolved"})  # ALL_CAPS


BENCH = "class TimeFFT:\n    def setup(self):\n        pass\n\n    def {name}(self):\n        pass\n"
FAIL = {".github/dokimi/scan.toml": 'identifiers = "fail"\n'}


def test_a_wildcard_name_is_ok_while_a_word_matches_and_fails_the_baseline_once_none_does(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- Each `time_*` method of `benchmarks/bench.py` warms up in `setup`.\n"
    files = {**FAIL, "AGENTS.md": agents, "benchmarks/bench.py": BENCH.format(name="time_fft")}
    base = tmp_path / "before.json"
    root = tmp_path / "repo"
    exit_code, claims = _run(root, files, "--out", str(base), capsys=capsys)
    assert [(c["line"], c["claim"], c["status"], c["why"]) for c in claims] == [
        (3, "time_*", "ok", "`time_*` matches `time_fft` in tracked non-doc files")]
    assert exit_code == 0
    renamed = {**files, "benchmarks/bench.py": BENCH.format(name="track_fft")}
    exit_code, claims = _run(root, renamed, "--fail-on", "fail", "--baseline", str(base), capsys=capsys)
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("time_*", "fail", "`time_*` not found in tracked non-doc files (no word matches it)")]
    assert exit_code == 1


def test_a_wildcard_name_names_the_first_match_in_sorted_order_and_needs_a_character_for_the_star(tmp_path, capsys):
    files = {**FAIL, "AGENTS.md": "# AGENTS.md\n\n- `time_*` and `*_impl`.\n",
             "pkg/a.py": "time_zeta = time_beta = 1\n_impl = 2\n"}
    claims = _run(tmp_path, files, capsys=capsys)[1]
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("time_*", "ok", "`time_*` matches `time_beta` in tracked non-doc files"),
        ("*_impl", "fail", "`*_impl` not found in tracked non-doc files (no word matches it)")]


def test_a_qualified_wildcard_name_is_judged_by_its_last_segment_and_keeps_its_text(tmp_path, capsys):
    files = {**FAIL, "AGENTS.md": "# AGENTS.md\n\n- `ns::Foo*` and `ns::Baz*`.\n",
             "src/a.cpp": "ns::FooBar x;\n"}
    claims = _run(tmp_path, files, capsys=capsys)[1]
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("ns::Foo*", "ok", "`ns::Foo*` matches `FooBar` in tracked non-doc files"),
        ("ns::Baz*", "fail", "`ns::Baz*` not found in tracked non-doc files (no word matches it)")]


def test_a_wildcard_in_the_namespace_looks_the_plain_last_segment_up_whole(tmp_path, capsys):
    files = {**FAIL, "AGENTS.md": "# AGENTS.md\n\n- `ns*::Foo` and `ns*::Gone`.\n",
             "src/a.cpp": "Foo x;\nFooBar y;\n"}
    claims = _run(tmp_path, files, capsys=capsys)[1]
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("ns*::Foo", "ok", "`ns*::Foo` matches `Foo` in tracked non-doc files"),
        ("ns*::Gone", "fail", "`ns*::Gone` not found in tracked non-doc files (no word matches it)")]


@pytest.mark.parametrize(("settings", "test_status"), [(FAIL, "fail"), ({}, "unresolved_identifier")],
                         ids=["identifiers-fail", "default"])
def test_a_wildcard_name_no_word_matches_is_demoted_as_a_plain_name_is(tmp_path, capsys, settings, test_status):
    files = {**settings, "AGENTS.md": "# AGENTS.md\n\n- `test_*` functions and the `NPY_*` macros.\n",
             "pkg/a.py": "x = 1\n"}
    assert _statuses(_run(tmp_path, files, capsys=capsys)[1]) == {"test_*": test_status, "NPY_*": "unresolved"}


def test_a_c_pointer_parameter_after_its_prototype_gives_no_identifier_claim(tmp_path, capsys):
    agents = ("# AGENTS.md\n\n```c\nDPCTLService_InitLogger(const char *app_name, const char *log_dir);\n```\n\n"
              "- `*app_name` - the name of the executable file\n- `*log_dir` - a directory path for writing log files\n")
    files = {**FAIL, "AGENTS.md": agents, "src/log.c": "void f(const char *FLAGS_log_dir);\n"}
    assert _run(tmp_path, files, "--fail-on", "fail", capsys=capsys) == (0, [])


def test_a_c_pointer_type_with_a_trailing_star_is_ok_while_the_type_is_in_the_tree(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- It returns a `my_struct_t*`, and a `gone_t*` too.\n"
    files = {**FAIL, "AGENTS.md": agents, "src/a.c": "typedef struct { int x; } my_struct_t;\n"}
    code, claims = _run(tmp_path, files, "--fail-on", "fail", capsys=capsys)
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("my_struct_t*", "ok", "`my_struct_t*` reads as a pointer to `my_struct_t`, found in tracked non-doc files"),
        ("gone_t*", "fail", "`gone_t*` not found in tracked non-doc files (no word matches it)")]
    assert code == 1


def test_a_product_of_two_names_gives_no_identifier_claim(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- It allocates `batch_size*num_gpus` buffers of `MAX_SIZE*2` bytes.\n"
    files = {**FAIL, "AGENTS.md": agents, "src/a.c": "int batch_size, num_gpus;\n"}
    assert _run(tmp_path, files, "--fail-on", "fail", capsys=capsys) == (0, [])


def test_a_wildcard_that_matches_the_stem_of_a_tracked_file_is_ok_stem(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- Run the `bench_*` scripts, not the `plot_*` ones.\n"
    files = {**FAIL, "AGENTS.md": agents, "bench/bench_zfftnd.py": "x = 1\n", "bench/bench_fftnd.py": "y = 1\n"}
    claims = _run(tmp_path, files, "--fail-on", "fail", capsys=capsys)[1]
    assert [(c["claim"], c["status"], c["why"]) for c in claims] == [
        ("bench_*", "ok_stem", "`bench_*` matches bench/bench_fftnd.py (no extension)"),
        ("plot_*", "fail", "`plot_*` not found in tracked non-doc files (no word matches it)")]


def test_a_star_with_no_name_around_it_or_in_a_path_gives_no_identifier_claim(tmp_path, capsys):
    agents = "# AGENTS.md\n\n- `*`, `**`, `* x`, `a*`, `time_**x`, `std::*` and `tests/test_*.py`.\n"
    files = {**FAIL, "AGENTS.md": agents, "pkg/a.py": "x = 1\n"}
    assert _run(tmp_path, files, capsys=capsys)[1] == []
