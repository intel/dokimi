# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2106: an ``a::b`` name whose last segment the tree lacks is ``unresolved`` when no tracked C or C++ file declares
``a`` a namespace, and keeps today's check when one does.

Each test checks the ``a::b`` sentence of §8 in ``docs/repo-evaluation-contract.md``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from dokimi.repos.l0.namespaces import declared
from repo_eval_fixture import cli_parser
from tests.growth_timing import GROWTH_LIMIT, growth

MANIFEST = ".github/dokimi/repo.yaml"
BASE = {
    MANIFEST: "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n"
              "  instructions: all\n",
    "src/toy.hpp": "namespace toy {\nvoid keep_alive();\n}\n",
}
FAIL = 'identifiers = "fail"\n'
AGENTS = ("# AGENTS.md\n\n- Keep the arguments alive with `toy::keep_alive`, not with a `sycl::handler::host_task`.\n"
          "- `std::launder` is not needed in this code.\n- A typo in a name of this tree, `toy::keep_alvie`, should fail.\n")
NOTE = "; `{}` is no namespace or type the tracked C/C++ files declare, so it is likely a name of another library"


def _scan(capsys, root: Path, files: dict[str, str]) -> tuple[int, dict[str, Any]]:
    for rel, text in {**BASE, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--fail-on", "fail", "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _claims(data: dict[str, Any]) -> list[tuple[int, str, str, str]]:
    return [(c["line"], c["claim"], c["status"], c["why"]) for c in data["claims"] if c["kind"] == "identifier"]


def test_a_name_of_another_library_is_unresolved_and_a_typo_in_the_tree_fails(tmp_path, capsys):
    code, data = _scan(capsys, tmp_path, {".github/dokimi/scan.toml": FAIL, "AGENTS.md": AGENTS})
    assert _claims(data) == [
        (3, "toy::keep_alive", "ok", "`keep_alive` found in tracked non-doc files"),
        (3, "sycl::handler::host_task", "unresolved", "`host_task` not found in tracked non-doc files" + NOTE.format("sycl")),
        (4, "std::launder", "unresolved", "`launder` not found in tracked non-doc files" + NOTE.format("std")),
        (5, "toy::keep_alvie", "fail", "`keep_alvie` not found in tracked non-doc files")]
    assert code == 1  # the typo alone


def test_the_default_identifiers_setting_gives_the_same_unresolved(tmp_path, capsys):
    code, data = _scan(capsys, tmp_path, {"AGENTS.md": AGENTS})
    assert [s for _, _, s, _ in _claims(data)] == ["ok", "unresolved", "unresolved", "unresolved_identifier"]
    assert data["scan_config"]["identifiers_demoted"] == 1 and code == 0


def test_a_name_of_another_library_whose_last_segment_the_tree_has_stays_ok(tmp_path, capsys):
    _, data = _scan(capsys, tmp_path, {".github/dokimi/scan.toml": FAIL, "AGENTS.md": "- Use `std::keep_alive`.\n"})
    assert [s for _, _, s, _ in _claims(data)] == ["ok"]


def test_a_plain_name_the_tree_lacks_fails(tmp_path, capsys):
    code, data = _scan(capsys, tmp_path, {".github/dokimi/scan.toml": FAIL, "AGENTS.md": "- Call `keep_alvie_now`.\n"})
    assert [(s, w) for _, _, s, w in _claims(data)] == [("fail", "`keep_alvie_now` not found in tracked non-doc files")]
    assert code == 1


def test_an_ignore_entry_settles_a_name_of_another_library(tmp_path, capsys):
    toml = FAIL + '[[ignore]]\nkind = "identifier"\npattern = "sycl::*"\nreason = "SYCL"\n'
    code, data = _scan(capsys, tmp_path, {".github/dokimi/scan.toml": toml, "AGENTS.md": "- Not a `sycl::host_task`.\n"})
    assert [(s, w.startswith("ignored by .github/dokimi/scan.toml (`sycl::*`: SYCL)")) for _, _, s, w in _claims(data)] \
        == [("unresolved_ignored", True)]
    assert data["scan_config"]["ignore"][0]["hits"] == 1 and code == 0


@pytest.mark.parametrize(("path", "decl", "status"), [
    ("src/a.cpp", "inline namespace sycl {\n}\n", "fail"),
    ("src/a.hpp", "namespace sycl::handler {\n}\n", "fail"),
    ("src/a.h", "namespace sycl = cl::sycl;\n", "fail"),
    ("src/a.inl", "namespace\nsycl\n{\n}\n", "fail"),
    ("src/a.cpp", "using namespace sycl;\n", "unresolved"),
    ("src/a.cpp", "// namespace sycl {\n", "unresolved"),
    ("src/a.py", "namespace sycl {\n", "unresolved"),
    ("src/a.cpp", 'const char *e = "namespace sycl {";\n', "unresolved"),
    ("src/a.cpp", 'const char *e = R"(namespace sycl {)";\n', "unresolved"),
    ("src/a.cpp", 'const char *e = R"x(\nnamespace sycl {\n)x";\n', "unresolved"),
    ("src/a.cpp", "char q = '\"'; const char *e = \"namespace sycl {\";\n", "unresolved"),
    ("src/a.cpp", 'const char *e = "a\\"b"; namespace sycl {\n}\n', "fail"),
    ("src/a.cpp", 'const char *e = R"(a)"; namespace sycl {\n}\n', "fail"),
    ("src/a.cpp", 'const char *s = "/*";\nnamespace sycl {}\n', "fail"),
    ("src/a.cpp", 'const char *e = "text\\\nnamespace sycl {";\n', "unresolved"),
    ("src/a.cpp", "int value; // namespace sycl {\n", "unresolved"),
    ("src/a.cpp", 'const char *u = "//"; namespace sycl {\n}\n', "fail"),
    ("src/a.cpp", "auto n = 1'000 + '\"'; namespace sycl {}\n", "fail"),
    ("src/a.cpp", "auto n = 0xFF'FF; char q = '\"'; namespace sycl {}\n", "fail"),
    ("src/a.cpp", "char q = '\"'; /* namespace sycl { */\n", "unresolved"),
    ("src/a.hpp", 'auto s = R"("/*")";\nnamespace sycl {}\n', "fail"),
    ("src/a.hpp", 'auto s = R"x(a)"/*b)x";\nnamespace sycl {}\n', "fail"),
    ("src/a.hpp", 'auto s = u8R"(\n/*\n)";\nnamespace sycl {}\n', "fail"),
    ("src/a.hpp", "namespace [[deprecated]] sycl {}\n", "fail"),
    ("src/a.hpp", "namespace sycl _GLIBCXX_VISIBILITY(default) {}\n", "fail"),
    ("src/a.hpp", 'namespace sycl __attribute__((visibility("default"))) {}\n', "fail"),
    ("src/a.hpp", "namespace sycl __attribute__ ((deprecated)) = other;\n", "fail"),
    ("src/a.hpp", "namespace sycl a b;\n", "unresolved"),
    ("src/a.hpp", "class sycl { void run(); };\n", "fail"),
    ("src/a.hpp", "struct sycl;\n", "fail"),
    ("src/a.hpp", "union sycl : base {};\n", "fail"),
    ("src/a.hpp", "enum sycl { A };\n", "fail"),
    ("src/a.hpp", "enum class sycl : int { A };\n", "fail"),
    ("src/a.hpp", "class DLL_API sycl final {};\n", "fail"),
    ("src/a.hpp", "class [[nodiscard]] sycl {};\n", "fail"),
    ("src/a.hpp", "template <class sycl> void f();\nstruct sycl st;\n", "unresolved"),
    ("src/a.hpp", "class other::sycl {};\n", "unresolved"),
    ("src/a.rs", "pub mod sycl;\n", "fail"),
    ("src/a.rs", "struct sycl(u8);\n", "fail"),
    ("src/a.rs", "// mod sycl;\n", "unresolved"),
    ("src/a.rs", "pub mod r#sycl {}\n", "fail"),
    ("src/a.rs", 'const S: &str = r#"example " mod sycl; "#;\n', "unresolved"),
    ("src/a.rs", 'const S: &[u8] = br##"a "# mod sycl; "##;\n', "unresolved"),
    ("src/a.rs", 'const S: &str = r"mod sycl;";\n', "unresolved"),
    ("src/a.rs", 'const S: &str = r#"a"#; mod sycl;\n', "fail"),
    ("src/a.rs", "/* outer /* inner */ mod sycl; */\n", "unresolved"),
    ("src/a.rs", "/* a /* b /* c */ */ mod sycl; */\n", "unresolved"),
    ("src/a.rs", "/* outer /* inner */ */ mod sycl;\n", "fail"),
    ("src/a.hpp", "/* outer /* inner */ namespace sycl {}\n", "fail"),
    ("src/a.hpp", "namespace sycl M((( x ))) {}\n", "fail"),
    ("src/a.hpp", "namespace sycl M(((( x )))) {}\n", "unresolved"),
], ids=["inline", "nested", "alias", "inl-split-lines", "using", "in-a-comment", "not-cxx", "string", "raw-string",
        "raw-string-delimited", "char-quote-then-string", "declaration-after-escaped-quote", "declaration-after-raw-string",
        "declaration-after-block-marker-in-string", "string-continued-over-a-newline", "trailing-slash-comment",
        "declaration-after-slashes-in-string", "declaration-after-digit-separator", "declaration-after-hex-separator",
        "block-comment-after-quote-in-char-literal", "declaration-after-raw-string-block-marker",
        "declaration-after-delimited-raw-string-block-marker", "declaration-after-prefixed-raw-string",
        "attribute-before-name", "macro-with-argument", "gnu-attribute", "attribute-before-alias", "words-after-name-no-brace",
        "class", "struct", "union", "enum", "enum-class", "export-macro", "attribute-on-class", "template-parameter-is-no-scope",
        "qualified-class-definition", "rust-module", "rust-struct", "rust-comment",
        "rust-raw-identifier", "rust-raw-string-with-a-quote", "rust-raw-byte-string-with-hashes", "rust-raw-string-no-hash",
        "rust-declaration-after-raw-string", "rust-nested-comment", "rust-nested-comment-three-deep",
        "rust-declaration-after-nested-comment", "c-block-comments-do-not-nest", "macro-arguments-three-deep", "macro-arguments-four-deep"])
def test_what_declares_a_namespace_of_the_tree(tmp_path, capsys, path, decl, status):
    _, data = _scan(capsys, tmp_path, {".github/dokimi/scan.toml": FAIL, path: decl,
                                       "AGENTS.md": "- Not a `sycl::host_task`.\n"})
    assert [s for _, _, s, _ in _claims(data)] == [status]


@pytest.mark.parametrize("decl", [
    "struct alignas(16) Widget { static void run(); };\n",
    "struct alignas(alignof(int)) [[nodiscard]] Widget;\n",
    "class WIDGET final { public: static void run(); };\n",
    "class DLL_API Widget final { public: static void run(); };\n",
], ids=["alignas", "alignas-nested-parens-and-attribute", "uppercase-name-then-final", "export-macro-then-final"])
def test_a_typo_in_a_member_of_a_type_the_tree_declares_fails(tmp_path, capsys, decl):
    name = "WIDGET" if "WIDGET" in decl else "Widget"
    code, data = _scan(capsys, tmp_path, {".github/dokimi/scan.toml": FAIL, "src/w.hpp": decl,
                                          "AGENTS.md": f"- Call `{name}::rnu`.\n"})
    assert [s for _, _, s, _ in _claims(data)] == ["fail"] and code == 1


@pytest.mark.parametrize("shape", [
    lambda k: "namespace " + "a::" * k + "a",  # a long nested name with no `{`
    lambda k: "namespace a " * k,
    lambda k: 'R"(' * k,  # raw strings that never close
    lambda k: '"a\\' * k,  # quotes that never close
    lambda k: '"\\' + "!\\" * k,  # a backslash before every other unit of an unclosed string
    lambda k: "namespace [[a " * k,  # attributes that never close
    lambda k: "namespace a x(" * k,  # macro arguments that never close
    lambda k: "namespace a x((((" * k,
    lambda k: "namespace a " + "x " * k,  # words with no `{`
    lambda k: "class " * k,
    lambda k: "struct " + "alignas(((" * k,  # alignas specifiers that never close
], ids=["nested-no-brace", "repeated", "unclosed-raw", "unclosed-quote", "unclosed-backslashes", "unclosed-attribute",
        "unclosed-macro-arguments", "unclosed-nested-arguments", "words-no-brace", "class-keywords", "unclosed-alignas"])
def test_the_namespace_read_is_linear(shape: Callable[[int], str]) -> None:
    ratio, found = growth(lambda k: partial(declared, "a.hpp", shape(k)), 375)
    assert found == []
    assert ratio < GROWTH_LIMIT
