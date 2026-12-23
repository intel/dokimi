# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1863: an identifier the tracked non-doc files spell only in a comment is ``ok_comment``, and an ``[[ignore]]`` entry
that declares it counts a hit.

Each test checks the ``ok_comment`` bullet of §8 in ``docs/repo-evaluation-contract.md``.
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from dokimi.artifacts import SCHEMA_VERSIONS
from dokimi.repos.l0.comments import split
from dokimi.repos.l0.own_files import corpus_words
from repo_eval_fixture import cli_parser
from tests.growth_timing import GROWTH_LIMIT, growth

MANIFEST = ".github/dokimi/repo.yaml"
BASE = {
    MANIFEST: "schema: repo_manifest.v1\nid: comment-repro\nsource: {url: https://github.com/example/comment-repro}\n"
              'guidance:\n  globs: ["**/AGENTS.md"]\n',
    "src/real_module.py": "x = 1\n",
    "AGENTS.md": "- The sibling package `sibling_pkg` shares this layout\n",
}
CI = "name: ci\non: push\n# sibling_pkg follows the same convention\njobs: {}\n"
FAIL = 'identifiers = "fail"\n'
ENTRY = '\n[[ignore]]\nkind = "identifier"\npattern = "sibling_pkg"\nreason = "sibling package"\n'


def _scan(capsys, root: Path, files: dict[str, str], *flags: str) -> tuple[int, Any]:
    for rel, text in {**BASE, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(root), "--manifest", MANIFEST, "--fail-on", "fail", *flags])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    out = capsys.readouterr().out
    return code, json.loads(out) if "--json" in flags else out


def _claims(doc: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [(c["claim"], c["status"], c["why"]) for c in doc["data"]["claims"] if c["kind"] == "identifier"]


def _notices(doc: dict[str, Any], code: str) -> list[str]:
    return [f["message"] for s in doc["subjects"] for f in s["findings"] if f["code"] == code]


def test_a_name_only_a_workflow_comment_spells_is_ok_comment_with_its_place(tmp_path, capsys):
    code, doc = _scan(capsys, tmp_path, {".github/workflows/ci.yml": CI, ".dokimi/scan.toml": FAIL}, "--json")
    assert _claims(doc) == [("sibling_pkg", "ok_comment",
                             "`sibling_pkg` found only in a comment, .github/workflows/ci.yml:3")]
    assert (doc["data"]["counts"]["ok"], doc["data"]["counts"].get("comment"), code) == (1, 1, 0)


def test_an_ignore_entry_for_a_name_only_a_comment_spells_is_in_use_with_the_comment_and_without(tmp_path, capsys):
    code, doc = _scan(capsys, tmp_path, {".github/workflows/ci.yml": CI, ".dokimi/scan.toml": FAIL + ENTRY}, "--json")
    assert _claims(doc) == [("sibling_pkg", "unresolved_ignored",
                             "ignored by .dokimi/scan.toml (`sibling_pkg`: sibling package); was: `sibling_pkg` found "
                             "only in a comment, .github/workflows/ci.yml:3")]
    ignore = doc["data"]["scan_config"]["ignore"][0]
    assert (ignore["hits"], ignore["redundant"], _notices(doc, "unused_ignore"), code) == (1, False, [], 0)
    # the comment goes: the same entry still settles the claim
    ci = CI.replace("# sibling_pkg follows the same convention\n", "")
    code, doc = _scan(capsys, tmp_path, {".github/workflows/ci.yml": ci, ".dokimi/scan.toml": FAIL + ENTRY}, "--json")
    assert [s for _, s, _ in _claims(doc)] == ["unresolved_ignored"]
    assert (doc["data"]["scan_config"]["ignore"][0]["hits"], code) == (1, 0)


def test_an_entry_does_not_touch_a_name_the_code_has(tmp_path, capsys):
    code, doc = _scan(capsys, tmp_path, {"src/real_module.py": "import sibling_pkg\n",
                                         ".dokimi/scan.toml": FAIL + ENTRY}, "--json")
    assert [s for _, s, _ in _claims(doc)] == ["ok"]
    assert _notices(doc, "unused_ignore") != [] and code == 0


@pytest.mark.parametrize(("path", "text", "status"), [
    ("src/a.c", "#define sibling_pkg 1\n", "ok"),
    ("src/a.c", "#include <sibling_pkg.h>\n", "ok"),
    ("src/a.inl", "#include <sibling_pkg.h>\n", "ok"),
    ("src/a.cpp", "int x;\n  // sibling_pkg\n", "ok_comment"),
    ("src/a.cpp", "int x; /* see\n   sibling_pkg */ int y;\n", "ok_comment"),
    ("src/a.cpp", "int x; /* unclosed\n sibling_pkg\n", "ok_comment"),
    ("src/a.cpp", "/* a */ int sibling_pkg; /* b */\n", "ok"),
    ("src/a.cpp", "int x; // sibling_pkg\n", "ok"),
    ("src/a.cpp", "int x; // /*\nint sibling_pkg;\n", "ok"),
    ("src/a.cpp", "int x; /* a */ // /*\nint sibling_pkg;\n", "ok"),
    ("src/a.java", "// sibling_pkg\n", "ok_comment"),
    ("conf.yml", "  # sibling_pkg\nkey: 1\n", "ok_comment"),
    ("CMakeLists.txt", "# sibling_pkg\n", "ok_comment"),
    ("run.sh", "cp build/* out\nsibling_pkg --run\n", "ok"),
    ("run.sh", "x=1  # sibling_pkg\n", "ok"),
    ("run.sh", "// sibling_pkg\n", "ok"),
], ids=["define", "include", "include-inl", "line", "block", "unclosed-block", "between-blocks", "trailing-slashes", "trailing-block-marker",
        "block-then-trailing-block-marker", "java",
        "yaml", "cmake", "shell-glob", "trailing-hash", "slashes-in-shell"])
def test_a_comment_is_read_by_the_file_suffix(tmp_path, capsys, path, text, status):
    _, doc = _scan(capsys, tmp_path, {path: text, ".dokimi/scan.toml": FAIL}, "--json")
    assert [s for _, s, _ in _claims(doc)] == [status]


def test_the_place_is_the_line_of_the_comment_that_holds_the_name(tmp_path, capsys):
    _, doc = _scan(capsys, tmp_path, {"src/a.hpp": "int x;\n/*\n * notes\n * sibling_pkg\n */\n",
                                      "src/b.hpp": "// sibling_pkg\n"}, "--json")
    assert [w for _, _, w in _claims(doc)] == ["`sibling_pkg` found only in a comment, src/a.hpp:4"]


def test_the_console_line_counts_the_names_only_a_comment_spells(tmp_path, capsys):
    agents = BASE["AGENTS.md"] + "- `real_name` is the code's own\n"
    _, out = _scan(capsys, tmp_path, {".github/workflows/ci.yml": CI, "AGENTS.md": agents,
                                      "src/real_module.py": "real_name = 1\n"})
    assert "  claims: 2 (ok 2 (1 only in a comment), unresolved 0, fail 0)" in out.splitlines()


@pytest.mark.parametrize("suffix", [".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".cu", ".cuh", ".ipp",
                                    ".tpp", ".inl", ".cl", ".java", ".js", ".ts", ".go", ".rs", ".kt", ".swift", ".css",
                                    ".CPP"])
def test_a_c_family_file_has_slash_comments_and_no_hash_comments(suffix):
    text = "int a;\n#define B 1\n  // c\nint d; /* e\nf */ int g;\n"
    assert split("src/x" + suffix, text) == ("int a;\n#define B 1\n \nint d;   int g;\n", [(3, "  // c"), (4, "/* e"),
                                                                                       (5, "f */")])


def test_a_trailing_slash_comment_keeps_its_block_marker_out_of_the_blanking():
    assert split("a.cpp", "int x; // /*\nint y; /* c */\n") == ("int x; // /*\nint y;  \n", [(2, "/* c */")])


@pytest.mark.parametrize("text", ['const char *s = "/*";\nint x; /* sibling_pkg */\n',
                                  'const char *s = "a\\\n/*";\nint x; /* sibling_pkg */\n',
                                  "char q = '\"'; /* sibling_pkg */\n",
                                  "int n = 1'000 + '\"'; /* sibling_pkg */\n",
                                  "int n = 0xFF'FF; char q = '\"'; /* sibling_pkg */\n"],
                         ids=["block-marker-in-string", "string-continued-over-a-newline", "quote-in-char-literal",
                              "digit-separator-then-quote-in-char-literal", "hex-digit-separator"])
def test_a_block_marker_in_a_string_opens_no_block(text):
    assert split("a.cpp", text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


@pytest.mark.parametrize("text", ['auto s = R"("/*")";\nint x; /* sibling_pkg */\n',
                                  'auto s = R"x(a)"/*b)x";\nint x; /* sibling_pkg */\n',
                                  'auto s = u8R"(\n/*\n)";\nint x; /* sibling_pkg */\n'],
                         ids=["raw-string", "raw-string-delimited", "raw-string-prefixed-over-lines"])
def test_a_block_marker_in_a_raw_string_opens_no_block(text):
    assert split("a.cpp", text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


@pytest.mark.parametrize("text", ['pub const E: &str = r#"quote " includes /* as data"#;\nlet x = 1; /* sibling_pkg */\n',
                                  'let s = r"/*";\nlet x = 1; /* sibling_pkg */\n',
                                  'let s = br##"a "# /* b"##;\nlet x = 1; /* sibling_pkg */\n'],
                         ids=["raw-string-with-a-quote", "raw-string", "raw-string-two-hashes"])
def test_a_block_marker_in_a_rust_raw_string_opens_no_block(text):
    assert split("lib.rs", text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


def test_an_unclosed_nested_rust_block_comment_runs_to_the_end():
    text = "let x = 1;\n/* a /* b */ mod m;"
    assert split("lib.rs", text) == ("let x = 1;\n ", [(2, "/* a /* b */ mod m;")])


@pytest.mark.parametrize("suffix", [".kt", ".swift"])
class TestNestedBlockComment:
    """Kotlin and Swift block comments nest, as Rust's do (#2198)."""

    def test_a_comment_nested_once_ends_at_the_marker_that_balances_the_first(self, suffix):
        assert split("a" + suffix, "x\n/* a /* b */ only_here */ y\n") == ("x\n  y\n", [(2, "/* a /* b */ only_here */")])

    def test_a_comment_nested_twice_over_lines(self, suffix):
        text = "x\n/* a /* b\n/* c */ d */ e\n*/ y\n"
        assert split("a" + suffix, text) == ("x\n  y\n", [(2, "/* a /* b"), (3, "/* c */ d */ e"), (4, "*/")])

    def test_an_unclosed_nested_comment_runs_to_the_end(self, suffix):
        assert split("a" + suffix, "x\n/* a /* b */ mod m;") == ("x\n ", [(2, "/* a /* b */ mod m;")])

    def test_a_comment_that_does_not_nest_ends_at_its_marker(self, suffix):
        assert split("a" + suffix, "x\n/* a */ y /* b */ z\n") == ("x\n  y   z\n", [(2, "/* a */"), (2, "/* b */")])

    def test_a_name_only_a_nested_comment_spells_is_in_a_comment(self, suffix):
        words = corpus_words([("a" + suffix, "/* a /* b */ only_here */ x\n")])
        assert ("only_here" in words.every, "only_here" in words.in_comment) == (True, True)


def test_a_c_block_comment_ends_at_the_first_closing_marker():
    text = "int x;\n/* a /* b */ int y;"
    assert split("lib.c", text) == ("int x;\n  int y;", [(2, "/* a /* b */")])


def test_a_rust_module_after_a_raw_string_with_a_block_marker_is_declared():
    text = 'pub const E: &str = r#"quote " includes /* as data"#;\npub mod config { pub fn load() {} }\n'
    assert corpus_words([("lib.rs", text)]).namespaces == {"config"}


def test_a_missing_member_of_a_rust_module_after_a_raw_string_with_a_block_marker_fails(tmp_path, capsys):
    lib = 'pub const E: &str = r#"quote " includes /* as data"#;\npub mod config { pub fn load() {} }\n'
    code, doc = _scan(capsys, tmp_path, {"AGENTS.md": "- Call `config::lodd`\n", "src/lib.rs": lib, ".dokimi/scan.toml": FAIL}, "--json")
    assert [(c, s) for c, s, _ in _claims(doc) if c == "config::lodd"] == [("config::lodd", "fail")]
    assert code == 1


@pytest.mark.parametrize("text", ["let s = r##\"a\"#b/*\"##;\nlet x = 1; /* sibling_pkg */\n",
                                  "let s = r#\"a\n/*\nb\"#;\nlet x = 1; /* sibling_pkg */\n"],
                         ids=["raw-string-closed-by-its-own-hash-count", "raw-string-over-lines"])
def test_a_rust_raw_string_ends_at_its_quote_and_as_many_hashes_as_it_opened_with(text):
    assert split("lib.rs", text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


def test_an_unclosed_rust_raw_string_runs_to_the_end_without_a_comment():
    text = 'let s = r#"a /* b\nlet x = 1; /* sibling_pkg */\n'
    assert split("lib.rs", text) == (text, [])


@pytest.mark.parametrize(("text", "name"), [("fn f<'a>(x: &'a str) { }\nmod m_one { }\n", "m_one"),
                                            ("impl<'a> S<'a> { }\nmod m_two { }\n", "m_two"),
                                            ("struct S<'a>(&'a str); mod m_three { }\n", "m_three")],
                         ids=["fn", "impl", "struct"])
def test_a_rust_lifetime_hides_no_declaration(text, name):
    assert name in corpus_words([("lib.rs", text)]).namespaces


@pytest.mark.parametrize("text", ["fn f<'a>('\"') /* sibling_pkg */\n", "let c = '\\u{22}'; let d = '\"'; let l: &'a u8; /* sibling_pkg */\n"],
                         ids=["quote-char-after-a-lifetime", "escaped-and-quote-chars"])
def test_a_rust_lifetime_does_not_open_a_character_literal_that_swallows_a_quote(text):
    assert split("lib.rs", text) == (text.replace("/* sibling_pkg */", " "), [(1, "/* sibling_pkg */")])


@pytest.mark.parametrize("text", ["var g = `src/*.go`\nfunc f() {} /* sibling_pkg */\n",
                                  "var g = `a // /*\nb`\nfunc f() {} /* sibling_pkg */\n",
                                  "var g = `a\n// b\n/* c\n`\nfunc f() {} /* sibling_pkg */\n",
                                  "var g = `a\\`\nfunc f() {} /* sibling_pkg */\n"],
                         ids=["glob", "slashes-inside", "over-lines", "backslash-is-no-escape"])
def test_a_block_marker_in_a_go_raw_string_opens_no_block(text):
    assert split("a.go", text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


def test_an_unclosed_go_raw_string_runs_to_the_end_without_a_comment():
    text = "var g = `a /* b\nfunc f() {} /* sibling_pkg */\n"
    assert split("a.go", text) == (text, [])


def test_a_go_function_after_a_raw_string_with_a_block_marker_is_code():
    words = corpus_words([("a.go", "var g = `src/*.go`\nfunc foo_word() {}\n")])
    assert "foo_word" in words.every and "foo_word" not in words.in_comment


@pytest.mark.parametrize(("path", "text"), [
    ("A.java", 's = """\n  a /* b\n  """;\nint x; /* sibling_pkg */\n'),
    ("A.java", 's = """\n  a \\""" b \\"""\n  /* c\n  """;\nint x; /* sibling_pkg */\n'),
    ("a.kt", 's = """\na "q" /* b\n"""\nval x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = """\na /* b\n"""\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = #"a /* b"#\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = ##"a "# /* b"##\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = #"""\na /* b\n"""#\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = ##"""\na """# /* b\n"""##\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = #"open /*\nlet x = 1 /* sibling_pkg */\n'),
    ("a.kt", 's = """a""""""\nval x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = #"a \\#"# /* b */ c"#\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = ##"a \\##"## /* b */ c"##\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 's = #"""\na \\#"""# /* b */ c\n"""#\nlet x = 1 /* sibling_pkg */\n'),
], ids=["java-text-block", "java-escaped-quotes", "kotlin-raw-string", "swift-multiline", "swift-hashed", "swift-two-hashes",
        "swift-hashed-multiline", "swift-hashed-multiline-two-hashes", "swift-hashed-unclosed-ends-at-its-line",
        "kotlin-six-quotes-close-at-the-last-three", "swift-hashed-escaped-quote",
        "swift-two-hashes-escaped-quote", "swift-hashed-multiline-escaped-quotes"])
def test_a_block_marker_in_a_multi_line_string_of_java_kotlin_or_swift_opens_no_block(path, text):
    assert split(path, text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


@pytest.mark.parametrize(("path", "text"), [
    ("a.kt", 'val s = "${"/*"}"\nval x = 1 /* sibling_pkg */\n'),
    ("a.kt", 'val s = "${map["/*"]} ${f({ g({"/*"}) })} $a"\nval x = 1 /* sibling_pkg */\n'),
    ("a.swift", 'let s = "\\("/*")"\nlet x = 1 /* sibling_pkg */\n'),
    ("a.swift", 'let s = "\\(f(g("/*"))) \\"/*"\nlet x = 1 /* sibling_pkg */\n'),
], ids=["kotlin-template", "kotlin-template-with-braces", "swift-interpolation", "swift-interpolation-with-parens"])
def test_a_string_in_a_kotlin_template_or_a_swift_interpolation_does_not_end_the_outer_string(path, text):
    assert split(path, text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


@pytest.mark.parametrize(("suffix", "shape"), [(".kt", lambda k: '"${{"a" ' * k), (".swift", lambda k: '"\\(("a" ' * k)],
                         ids=["kotlin-templates", "swift-interpolations"])
def test_the_comment_split_is_linear_on_templates_never_closed(suffix, shape):
    ratio, _ = growth(lambda k: partial(split, "a" + suffix, shape(k)), 375)
    assert ratio < GROWTH_LIMIT


def test_the_comment_split_is_linear_on_swift_interpolations_in_a_string_never_closed():
    ratio, _ = growth(lambda k: partial(split, "a.swift", 'let s = "' + "\\(a)" * k + "\n"), 1)
    assert ratio < GROWTH_LIMIT


@pytest.mark.parametrize(("suffix", "shape"), [(".go", lambda k: "`a" * k), (".rs", lambda k: ' r#"a' * k),
                                               (".swift", lambda k: '#"a' * k), (".swift", lambda k: '#"""' * k),
                                               (".java", lambda k: '"""\\' * k), (".kt", lambda k: '"""a' * k)],
                         ids=["go-backticks", "rust-raw-openings", "swift-hashed-openings", "swift-hashed-multiline-openings",
                              "java-blocks-with-backslashes", "kotlin-blocks"])
def test_the_comment_split_is_linear_on_raw_and_multi_line_strings_never_closed(suffix, shape):
    ratio, _ = growth(lambda k: partial(split, "a" + suffix, shape(k)), 375)
    assert ratio < GROWTH_LIMIT


@pytest.mark.parametrize("text", ["const g = './dist/*.js';\nlet x; /* sibling_pkg */\n",
                                  "const g = `src/**/*.ts ${a}`;\nlet x; /* sibling_pkg */\n",
                                  "const g = `a\n/*\nb`;\nlet x; /* sibling_pkg */\n",
                                  "const g = 'don\\'t /*';\nlet x; /* sibling_pkg */\n",
                                  "const g = `a\\` /*`;\nlet x; /* sibling_pkg */\n",
                                  "const s = `outer ${`./dist/*.js`}`;\nlet x; /* sibling_pkg */\n",
                                  "const s = `o ${f({a: `/*`})} ${`/*`}`;\nlet x; /* sibling_pkg */\n",
                                  'const re = /"/; /* sibling_pkg */\n',
                                  "if (/'[/*]/.test(s)) { go(); } /* sibling_pkg */\n",
                                  'return /"/g; /* sibling_pkg */\n'],
                         ids=["single-quoted-glob", "template-glob", "template-over-lines", "escaped-quote", "escaped-backtick",
                              "nested-template", "template-in-a-call-in-a-template", "regex-with-a-quote",
                              "regex-with-a-class", "regex-after-return"])
@pytest.mark.parametrize("suffix", [".js", ".ts"])
def test_a_block_marker_in_a_script_string_or_template_opens_no_block(suffix, text):
    assert split("a" + suffix, text) == (text.replace("/* sibling_pkg */", " "), [(text.count("\n"), "/* sibling_pkg */")])


def test_a_division_is_no_regex_so_a_quote_after_it_still_opens_a_string():
    text = "let a = b / 2; let s = '/*';\nlet x; /* sibling_pkg */\n"
    assert split("a.js", text) == (text.replace("/* sibling_pkg */", " "), [(2, "/* sibling_pkg */")])


def test_an_unclosed_script_quote_ends_at_its_line_and_a_trailing_comment_hides_its_apostrophe():
    text = "let a = 'open\nlet x; /* sibling_pkg */ // it's\n"
    assert split("a.js", text) == ("let a = 'open\nlet x;   // it's\n", [(2, "/* sibling_pkg */")])


def test_a_long_single_quoted_literal_of_a_c_file_is_no_string():
    assert split("a.c", "x = 'abcdefghijkl /* sibling_pkg */\n")[1] == [(1, "/* sibling_pkg */")]


def test_the_comment_split_is_linear_on_a_string_of_backslashes_never_closed():
    ratio, found = growth(lambda k: partial(split, "a.cpp", '"\\' + "!\\" * k), 375)
    assert found[1] == []
    assert ratio < GROWTH_LIMIT


@pytest.mark.parametrize("shape", [lambda k: "`\\" + "!\\" * k, lambda k: "'\\" + "!\\" * k, lambda k: "`a" * k, lambda k: "'a" * k,
                          lambda k: "`${" * k, lambda k: "x = /a" * k],
                         ids=["template-backslashes", "quote-backslashes", "templates-never-closed", "quotes-never-closed",
                              "interpolations-never-closed", "regexes-never-closed"])
def test_the_script_comment_split_is_linear_on_literals_never_closed(shape):
    ratio, _ = growth(lambda k: partial(split, "a.js", shape(k)), 375)
    assert ratio < GROWTH_LIMIT


def test_a_namespace_is_read_from_the_code_of_a_file_and_not_from_a_comment():
    words = corpus_words([("a.hpp", "namespace toy {}\n// namespace gone {\n"), ("a.py", "namespace other {\n")])
    assert words.namespaces == {"toy"}


def test_a_scan_report_in_the_tree_gives_no_word_and_no_namespace():
    report = json.dumps({"schema_version": SCHEMA_VERSIONS["repo_readiness"], "claim": "report_only_word"})
    words = corpus_words([("report.json", report), ("a.cpp", "int a;\n")])
    assert "report_only_word" not in words.every and "a" in words.every


@pytest.mark.parametrize("path", ["ci.yml", "x.py", "run.sh", "CMakeLists.txt", "meson.build", "Makefile", "a.toml"])
def test_any_other_file_has_hash_comments(path):
    assert split(path, "a = 1\n\n  # b /* c\nd // e\n") == ("a = 1\n\n \nd // e\n", [(3, "  # b /* c")])
