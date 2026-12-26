# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2133: the member of an ``a::b`` name is looked up in the body of the type the tree declares, not in the whole tree.

Each test checks the C++ qualified name bullet of §8 in ``docs/repo-evaluation-contract.md``.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

import pytest

from dokimi.repos.l0.comments import unquoted
from dokimi.repos.l0.cxx_members import _build, _Reader
from dokimi.repos.l0.own_files import corpus_words
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.identifier_scan import scan_claims

OTHER = "struct Other { void draw(); };\n"
AGENTS = "- Call `Widget::draw`.\n"


def _one(tmp_path, capsys, files: dict[str, str], name: str = "Widget::draw") -> tuple[int, str, str]:
    code, claims = scan_claims(tmp_path, capsys, {"AGENTS.md": f"- Call `{name}`.\n", **files})
    assert [c for c, _, _ in claims] == [name]
    return code, claims[0][1], claims[0][2]


def test_a_member_only_another_type_has_fails_and_names_the_type_and_the_files_that_have_the_word(tmp_path, capsys):
    """The issue's tree, where one file holds both types."""
    files = {"a.cpp": "struct Widget {};\n" + OTHER, "b.py": "draw = 1\n", "c.py": "draw = 1\n", "d.py": "draw = 1\n"}
    assert _one(tmp_path, capsys, files) == (
        1, "fail", "`draw` not found in tracked non-doc files of the type `Widget` (a.cpp); it is in a.cpp, b.py, c.py, outside the type")


def test_the_default_identifiers_setting_demotes_it_as_any_missing_name(tmp_path, capsys):
    files = {".github/dokimi/scan.toml": "", "a.cpp": "struct Widget {};\n" + OTHER}
    assert _one(tmp_path, capsys, files)[:2] == (0, "unresolved_identifier")


@pytest.mark.parametrize(("files", "where"), [
    ({"src/w.hpp": "class Widget {\n public:\n  void draw();\n};\n"}, "src/w.hpp"),
    ({"w.hpp": "class Widget;\n", "w.cpp": "void Widget::draw() {}\n"}, "w.cpp"),
    ({"w.hpp": "template <class T> class Widget {};\n", "w.cpp": "template <class T> void Widget<T>::draw() {}\n"}, "w.cpp"),
    ({"w.hpp": "template <class T, int N> class Widget {};\n", "w.cpp": "void Widget<A<int>, (N > 4)>::template draw<int>() {}\n"}, "w.cpp"),
    ({"w.hpp": "class Widget {};\n", "bind.pyx": "f = Widget::draw\n"}, "bind.pyx"),
    ({"w.hpp": "struct Widget { struct Inner { void draw(); }; };\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget { struct Widget { int a; }; void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget {};\n", "w_gpu.hpp": "struct Widget { void draw(); };\n"}, "w_gpu.hpp"),
    ({"w.hpp": "template <class T> struct Widget {};\ntemplate <> struct Widget<int> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "struct Outer { struct Widget; };\nstruct Outer::Widget { void draw(); };\n"}, "w.hpp"),
    ({"w.h": "typedef struct Widget { int draw; } widget_t;\n"}, "w.h"),
    ({"w.h": "union Widget { int draw; };\n"}, "w.h"),
    ({"w.hpp": "class DLL_API Widget final : public Base<struct Tag> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "class Widget\n#ifdef HAS_BASE\n  : public Base\n#endif\n{ void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "enum class Widget : int { move, draw };\n"}, "w.hpp"),
    ({"w.h": "enum Widget {draw};\n"}, "w.h"),
    ({"w.hpp": "template <bool B> struct Widget {};\ntemplate <> struct Widget<(2 > 1)> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "template <> struct Widget<(sizeof(int) > 1) && (Tag{} == Tag{})> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "template <> struct Widget<Tag{}> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "template <> struct Widget<int{1}, ns::Tag {2}> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "template <> struct Widget<Tag{{1}, {}}> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "template <> struct Widget<decltype(f(g(x))) {}> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget : Base<decltype(Tag{})> { void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget { MEMBERS(int) };\n", "w.cpp": "void Widget<Tag{}>::draw() {}\n"}, "w.cpp"),
    ({"w.hpp": "struct Widget {\n#define END }\n void draw();\n};\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget {\n  #  define END \\\n }\n void draw();\n};\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget {\r\n#define END \\\r\n }\r\n void draw();\r\n};\r\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget {\n#error missing }\n void draw();\n};\n"}, "w.hpp"),
    ({"w.hpp": "class Widget\n#if defined(A) && \\\n    defined(B)\n  : public Base\n#endif\n{ void draw(); };\n"}, "w.hpp"),
    ({"w.hpp": "struct Widget { MEMBERS(int) };\n", "w.cpp": "#define CALL(w) \\\n  (w).Widget::draw()\n"}, "w.cpp"),
], ids=["body", "out-of-class", "out-of-class-template", "nested-template-arguments", "spelled-in-another-language", "nested-type",
        "same-name-nested", "second-declaration", "specialisation", "defined-by-its-outer-type", "c-struct-with-a-typedef", "union",
        "export-macro-final-and-base", "conditional-base", "enumerator", "first-word-of-the-body", "comparison-in-arguments",
        "braces-in-parentheses", "braced-argument", "braced-arguments", "nested-braces", "braces-after-parentheses", "braces-in-the-base-clause", "out-of-class-braced-argument",
        "brace-in-a-macro", "brace-in-a-continued-macro", "crlf-continued-macro", "brace-in-an-error-line", "continued-conditional",
        "spelled-in-a-macro"])
def test_a_member_of_the_type_is_ok_and_names_its_file(tmp_path, capsys, files, where):
    assert _one(tmp_path, capsys, {"a_other.cpp": OTHER, **files}) == (0, "ok", f"`draw` in {where}")


@pytest.mark.parametrize(("body", "doubt"), [
    ("class Widget : public Base {};\n", "its base clause in w.hpp may bring it in"),
    ("template <> struct Widget<int> : Base {};\n", "its base clause in w.hpp may bring it in"),
    ("class Widget;\n", "w.hpp only declares the type forward"),
    ("enum class Widget : int;\n", "w.hpp only declares the type forward"),
    ("template <> struct Widget<(2 > 1)>;\n", "w.hpp only declares the type forward"),
    ('struct Widget {\n#include "members.inc"\n};\n', "its body in w.hpp holds an #include or a macro that may declare it"),
    ("struct Widget { MEMBERS(int) };\n", "its body in w.hpp holds an #include or a macro that may declare it"),
    ("struct Widget {\n  WIDGET_BODY\n};\n", "its body in w.hpp holds an #include or a macro that may declare it"),
    ("struct Widget { void f() {\n#if A\n }\n#else\n }\n#endif\n};\n", "the braces of w.hpp do not balance, so its body may be longer"),
], ids=["base-clause", "specialisation-with-a-base", "forward-only", "opaque-enum", "forward-with-a-comparison", "include", "macro-call", "macro-line", "conditional-braces"])
def test_a_member_the_tree_cannot_place_is_unresolved_and_says_why(tmp_path, capsys, body, doubt):
    files = {"base.hpp": "struct Base { void draw(); };\n", "w.hpp": body}
    assert _one(tmp_path, capsys, files) == (0, "unresolved", f"`draw` is in no body of the type `Widget`; {doubt}")


@pytest.mark.parametrize("directive", ["include_next", "import"])
@pytest.mark.parametrize("name", ["Widget::draw", "Widget::dr*"])
def test_each_directive_that_pulls_a_file_into_a_body_leaves_the_member_unresolved(tmp_path, capsys, directive, name):
    files = {"a_other.cpp": OTHER, "w.hpp": f'struct Widget {{\n  # {directive} "members.inc"\n}};\n'}
    code, status, why = _one(tmp_path, capsys, files, name)
    assert (code, status) == (0, "unresolved")
    assert why.endswith("its body in w.hpp holds an #include or a macro that may declare it")


@pytest.mark.parametrize("body", [
    "enum class RGB { RGB() };\n",
    "struct RGB { enum E { RGB() }; };\n",
    "struct RGB { RGB(); enum class E : int { move, RGB() }; };\n",
    "struct RGB { int a;\n  typedef enum { RGB() } e; };\n",
    "struct RGB { int a;enum{ RGB() } e; };\n",
], ids=["enum", "nested-enum", "after-a-constructor", "anonymous-enum", "enum-right-after-a-semicolon"])
@pytest.mark.parametrize("name", ["RGB::draw", "RGB::dr*"])
def test_a_macro_named_as_its_type_may_declare_an_enumerator(tmp_path, capsys, body, name):
    code, status, why = _one(tmp_path, capsys, {"w.hpp": "#define RGB() draw\n" + body}, name)
    assert (code, status) == (0, "unresolved")
    assert why.endswith("its body in w.hpp holds an #include or a macro that may declare it")


@pytest.mark.parametrize("body", [
    "struct RGB { enum E { move }; RGB(int r); };\n",
    "struct RGB { enum E f() { return RGB(0).e; } };\n",
    "struct RGB { int a; enum E e; RGB() { a = 0; } };\n",
    "struct RGB { struct Builder { operator RGB() const; }; };\n",
    "struct RGB { enum E e; struct Builder { operator RGB() const; }; };\n",
], ids=["after-a-nested-enum", "after-a-function-returning-an-enum", "after-an-enum-variable", "in-a-nested-type",
        "in-a-nested-type-after-an-enum-variable"])
def test_a_constructor_beside_an_enum_is_no_macro(tmp_path, capsys, body):
    assert _one(tmp_path, capsys, {"a_other.cpp": OTHER, "w.hpp": body}, "RGB::draw")[:2] == (1, "fail")


@pytest.mark.parametrize("body", [
    "enum class Widget {\n  A1,\n  LAST_ONE\n};\n",
    "enum class Widget : int { move };\n",
    "struct Widget { void f(); // draw\n};\n",
    'struct Widget { const char *s = "draw"; };\n',
    "struct Widget { /* draw */ };\n",
    "struct Widget {};\nstruct Widget *make() { draw(); }\n",
    "struct Widget {};\nvoid f(struct Widget *) { draw(); }\n",
    "struct Widget {};\ntemplate <class Widget> void f() { draw(); }\n",
    "struct Widget {};\nauto w = Widget(draw);\n",
    "struct Widget {};\nbool a = Widget < 1;\nbool b = 2 > ::draw;\n",
    "struct Widget {};\n#define END )\n",
    "struct Widget {};\nstruct Widget (*make(void)) { draw(); }\n",
    "struct Widget {};\n#define BEGIN struct Widget {\nvoid draw();\n",
    "struct Widget {};\n#define IN_WIDGET Widget::\ndraw();\n",
    "struct Widget {};\nvoid (Widget::*draw)() = nullptr;\n",
    "template <class T> struct Widget {};\nint Widget<int>::* draw;\n",
    "struct Widget {};\n#define PTR(T) void (Widget::*draw)(T)\n",
], ids=["enumerator-alone-on-its-line", "enum-with-an-underlying-type", "trailing-comment", "string", "block-comment", "function-that-returns-it",
        "function-that-takes-it", "template-parameter", "argument-of-its-constructor", "comparison", "unmatched-parenthesis",
        "function-that-returns-it-in-parentheses", "type-body-only-in-a-macro", "scope-that-ends-a-macro",
        "pointer-to-member", "pointer-to-data-member", "pointer-to-member-in-a-macro"])
def test_what_is_no_member_of_the_body_fails(tmp_path, capsys, body):
    assert _one(tmp_path, capsys, {"a_other.cpp": OTHER, "w.hpp": body})[:2] == (1, "fail")


@pytest.mark.parametrize(("path", "text"), [
    ("labels.rs", 'const LABEL: &str = "Widget::draw";\n'),
    ("labels.rs", 'const HELP: &str = "say \\"hi\\"\n  Widget::draw";\n'),
    ("labels.rs", 'const RAW: &str = r#"\n"Widget::draw"\n"#;\n'),
    ("a.rs", "let a = 1; // Widget::draw\n"),
    ("a.py", "x = 'Widget::draw'\n"),
    ("a.py", 'def f():\n    """\n    Widget::draw\n    """\n'),
    ("a.py", "x = '''\nWidget::draw\n'''\n"),
    ("conf.yaml", 'name: "Widget::draw"\n'),
    ("a.ts", "const x = `\nWidget::draw`;\n"),
    ("a.js", "const x = 'Widget::draw';\n"),
    ("a.go", "var x = `\nWidget::draw`\n"),
    ("A.java", 'String x = """\n  Widget::draw""";\n'),
    ("run.sh", 'echo "usage:\n  Widget::draw"\n'),
    ("run.sh", "echo 'usage:\n  Widget::draw'\n"),
    ("CMakeLists.txt", 'message("usage:\n  Widget::draw")\n'),
    ("run.sh", 'echo ${#x} "Widget::draw"\n'),
    ("run.sh", 'echo "\nWidget::draw\n'),
    ("conf.yaml", 'a: [b#c, "Widget::draw"]\n'),
    ("run.zsh", 'echo "\nWidget::draw\n'),
], ids=["rust", "rust-over-lines", "rust-raw", "trailing-slashes", "python", "docstring", "single-quoted-docstring", "yaml",
        "template-literal", "javascript", "go-raw", "java-text-block", "shell-over-lines", "shell-single-over-lines", "cmake-over-lines", "after-a-hash-inside-a-word", "shell-unclosed",
        "yaml-after-a-hash-inside-a-word", "zsh"])
@pytest.mark.parametrize(("name", "why"), [
    ("Widget::draw", "`draw` not found in tracked non-doc files of the type `Widget` (w.hpp); it is in {0}, outside the type"),
    ("Widget::dr*", "`Widget::dr*` not found in tracked non-doc files of the type `Widget` (w.hpp); `draw` is in {0}, outside the type"),
], ids=["plain", "wildcard"])
def test_a_string_of_another_language_spells_no_member(tmp_path, capsys, path, text, name, why):
    assert _one(tmp_path, capsys, {"w.hpp": "struct Widget {};\n", path: text}, name) == (1, "fail", why.format(path))


@pytest.mark.parametrize(("path", "text"), [
    ("a.rs", "fn f<'a>(x: &'a str) { Widget::draw(\"x\") }\n"),
    ("a.py", "x = 1  # don't\nf = Widget::draw\n"),
    ("run.sh", "echo \\\" ${#x} Widget::draw \\\"\n"),
    ("run.sh", "x=1 # don't\npytest Widget::draw\n"),
    ("conf.yaml", "a: don't\nb: Widget::draw\n"),
    ("a.go", "var x, y = 'a', Widget::draw\n"),
    ("a.py", 'x = 1  # """\nf = Widget::draw\n'),
    ("a.py", "x = 1  # see Widget::draw\n"),
], ids=["rust-lifetimes", "apostrophe-in-a-trailing-comment", "escaped-quotes", "apostrophe-in-a-shell-comment", "unclosed-on-the-line-before",
        "character-literal", "triple-quote-in-a-trailing-comment", "in-a-trailing-hash-comment"])
def test_a_member_spelled_outside_the_strings_is_ok(tmp_path, capsys, path, text):
    assert _one(tmp_path, capsys, {"w.hpp": "struct Widget {};\n", path: text}) == (0, "ok", f"`draw` in {path}")


@pytest.mark.parametrize("path", ["a.py", "run.sh", "a.rs", "a.ts", "a.go"])
@pytest.mark.parametrize("unit", ['"', "'", "`", "\\", '"\\', '"""', " #", '\\"', "r#\""])
def test_blanking_the_strings_is_linear(path: str, unit: str) -> None:
    ratio, _ = growth(lambda k: partial(unquoted, path, unit * k), 1500)
    assert ratio < GROWTH_LIMIT


def test_each_member_claim_of_one_type_is_judged_by_the_type(tmp_path, capsys):
    files = {"AGENTS.md": "- `Widget::draw` and `Widget::size`.\n", "w.hpp": "struct Widget { void draw(); };\n", "o.cpp": "int size;\n"}
    code, claims = scan_claims(tmp_path, capsys, files)
    assert (code, [(c, s) for c, s, _ in claims]) == (1, [("Widget::draw", "ok"), ("Widget::size", "fail")])


def test_a_word_with_a_leading_digit_after_the_type_is_no_member(tmp_path, capsys):
    """Only an identifier is the ``m`` of ``S::m``."""
    files = {"w.hpp": "struct Widget {};\n", "run.sh": "pytest Widget::3d_mode\n"}
    assert _one(tmp_path, capsys, files, "Widget::*d_mode")[:2] == (1, "fail")


def test_a_closing_brace_ends_the_body_though_a_declaration_before_it_never_ended(tmp_path, capsys):
    files = {"w.hpp": "struct Widget { struct Tag : Base };\n" + OTHER}
    assert _one(tmp_path, capsys, files)[:2] == (1, "fail")


def test_a_reason_names_at_most_three_files(tmp_path, capsys):
    held = {f"{n}.h": "struct Widget { int draw; };\n" for n in "abcd"}
    assert _one(tmp_path / "ok", capsys, held)[2] == "`draw` in a.h, b.h, c.h"
    bare = {f"{n}.h": "struct Widget {};\n" for n in "abcd"}
    assert "of the type `Widget` (a.h, b.h, c.h); it is in o.cpp," in _one(tmp_path / "no", capsys, {**bare, "o.cpp": OTHER})[2]


def test_the_constructor_call_of_an_upper_case_type_is_no_macro(tmp_path, capsys):
    files = {"a_other.cpp": OTHER, "w.hpp": "struct RGB { RGB(int r); };\n"}
    assert _one(tmp_path, capsys, files, "RGB::draw")[:2] == (1, "fail")


@pytest.mark.parametrize(("files", "name"), [
    ({"ns.hpp": "namespace ns {\n}\n"}, "ns::draw"),
    ({"w.hpp": "struct Widget {};\n", "ns.hpp": "namespace a::Widget {\n}\n"}, "Widget::draw"),
    ({"w.hpp": "struct Widget {};\n", "lib.rs": "pub struct Widget;\n"}, "Widget::draw"),
    ({"w.hpp": "using Widget = lib::Widget;\ntypedef lib::Widget Widget;\n"}, "Widget::draw"),
    ({"w.hpp": 'const char *s = "struct Widget {};"; // struct Widget {};\n/* struct Widget {}; */\nint Widget;\n'}, "Widget::draw"),
    ({"w.hpp": "struct queue {};\n"}, "sycl::queue::draw"),
    ({"w.py": "class Widget: pass\n"}, "Widget::draw"),
    ({"w.h": "struct A b, Widget;\n"}, "Widget::draw"),
    ({"w.h": "struct ns::Point Widget;\n"}, "Widget::draw"),
], ids=["namespace", "type-and-namespace", "type-and-rust-scope", "alias", "string-and-comments", "type-of-another-library", "python-class",
        "second-variable", "variable-of-a-scoped-type"])
def test_a_scope_that_is_no_type_of_the_tree_alone_keeps_the_check_of_the_whole_tree(tmp_path, capsys, files, name):
    assert _one(tmp_path, capsys, {"a_other.cpp": OTHER, **files}, name) == (0, "ok", "`draw` found in tracked non-doc files")


def test_a_type_in_a_namespace_of_the_tree_is_read_by_the_segment_before_the_member(tmp_path, capsys):
    files = {"a.cpp": "namespace ns {\nstruct Widget {};\n}\n" + OTHER}
    assert _one(tmp_path, capsys, files, "ns::Widget::draw")[:2] == (1, "fail")


def test_an_implicit_constructor_is_ok_and_a_destructor_or_an_operator_gives_no_claim(tmp_path, capsys):
    agents = "- `Widget::Widget`, `Handle::Handle`, `Widget::~Widget` and `Widget::operator=`.\n"
    assert scan_claims(tmp_path, capsys, {"AGENTS.md": agents, "w.hpp": "struct Widget {};\nclass Handle;\n"}) == (
        0, [("Widget::Widget", "ok", "`Widget` in w.hpp"), ("Handle::Handle", "ok", "`Handle` in w.hpp")])


def test_a_word_only_a_comment_has_stays_ok_comment_and_one_no_file_has_fails_though_the_type_has_a_base(tmp_path, capsys):
    files = {"AGENTS.md": "- `Widget::draw` and `Widget::rezise`.\n", "w.hpp": "/* draw */\nstruct Widget : Base { void resize(); };\n"}
    code, claims = scan_claims(tmp_path, capsys, files)
    assert (code, [s for _, s, _ in claims]) == (1, ["ok_comment", "fail"])


@pytest.mark.parametrize(("body", "code", "status", "why"), [
    ("struct Widget {};\n", 1, "fail", "`Widget::dr*` not found in tracked non-doc files of the type `Widget` (w.hpp); `draw` is in a_other.cpp, outside the type"),
    ("struct Widget { int drop; };\n", 0, "ok", "`Widget::dr*` matches `drop` in w.hpp"),
    ("struct Widget : Base {};\n", 0, "unresolved", "`Widget::dr*` is in no body of the type `Widget`; its base clause in w.hpp may bring it in"),
    ("struct Widget { struct dr; };\n", 0, "ok", "`Widget::dr*` reads as a pointer to `dr` in w.hpp"),
    ("struct Widget {};\nvoid (Widget::*draw)() = nullptr;\n", 1, "fail",
     "`Widget::dr*` not found in tracked non-doc files of the type `Widget` (w.hpp); `draw` is in a_other.cpp, w.hpp, outside the type"),
], ids=["none", "match", "base-clause", "pointer", "pointer-to-member"])
def test_a_wildcard_member_is_matched_in_the_type(tmp_path, capsys, body, code, status, why):
    assert _one(tmp_path, capsys, {"a_other.cpp": OTHER, "w.hpp": body}, "Widget::dr*") == (code, status, why)


@pytest.mark.parametrize(("body", "code", "status", "why"), [
    ("struct Widget {};\n" + OTHER, 1, "fail",
     "`Widget::dr*` not found in tracked non-doc files of the type `Widget` (w.hpp); `draw` is in w.hpp, outside the type"),
    ("struct Widget : Base {};\n" + OTHER, 0, "unresolved",
     "`Widget::dr*` is in no body of the type `Widget`; its base clause in w.hpp may bring it in"),
    ("struct Widget {};\n", 1, "fail", "`Widget::dr*` not found in tracked non-doc files of the type `Widget` (w.hpp) (no word matches it)"),
    ("struct Widget {};\n// draw\n", 0, "ok", "`Widget::dr*` matches `draw` in a comment, w.hpp:2"),
    ("namespace Widget {}\n", 0, "ok_stem", "`Widget::dr*` matches draw_helper.py (no extension)"),
], ids=["member-elsewhere", "base-clause", "no-word", "only-a-comment", "namespace"])
def test_the_name_of_a_file_settles_no_member_pattern_judged_in_its_type(tmp_path, capsys, body, code, status, why):
    """#2092's stem rule stays for a namespace; a word only a comment has stays ``ok``, as the type is not asked about it."""
    got = _one(tmp_path, capsys, {"w.hpp": body, "draw_helper.py": "x = 1\n"}, "Widget::dr*")
    assert got == (code, status, why)


def test_a_member_that_moves_to_a_base_class_fails_the_baseline_and_one_inherited_all_along_does_not(tmp_path, capsys):
    before = {"AGENTS.md": AGENTS, "w.hpp": "struct Base {};\nstruct Widget : Base { void draw(); };\n"}
    moved = {**before, "w.hpp": "struct Base { void draw(); };\nstruct Widget : Base {};\n"}
    first, second = str(tmp_path / "first.json"), str(tmp_path / "second.json")
    assert scan_claims(tmp_path / "r", capsys, before, "--out", first)[1][0][1] == "ok"
    code, claims = scan_claims(tmp_path / "r", capsys, moved, "--baseline", first)
    assert (code, claims[0][1]) == (1, "fail_regressed")
    assert scan_claims(tmp_path / "r", capsys, moved, "--out", second)[0] == 0
    code, claims = scan_claims(tmp_path / "r", capsys, moved, "--baseline", second)
    assert (code, claims[0][1]) == (0, "unresolved")


def test_the_index_lists_the_files_whose_code_holds_a_word_in_the_order_read():
    words = corpus_words([("b.py", "one = two = two\n"), ("a.py", "two = 1\n# one\n# note\n"), ("c.py", "two = 3\n")])
    assert {w: list(words.holders[w]) for w in ("one", "two")} == {"one": ["b.py"], "two": ["b.py", "a.py", "c.py"]}
    assert "note" not in words.holders and words.in_comment == {"note": ("a.py", 3)}


@pytest.mark.parametrize("shape", [
    lambda k: "struct a { " * k,  # bodies that never close, one name
    lambda k: "".join(f"struct a{i} {{ " for i in range(k)) + "}" * k,  # deeply nested types
    lambda k: "struct a { int b; };\n" * k,  # many declarations of one name
    lambda k: "struct a : b<struct c> { };\n" * k,
    lambda k: "struct a : " + "b, " * k,  # a base clause that never ends
    lambda k: "struct a" + "<" * k,
    lambda k: "a<(" * k + "::b",
    lambda k: "}" * k,
    lambda k: "<a{" * k,
    lambda k: "<a{{}" * k,
    lambda k: "<a(" * k,
    lambda k: "<" + " " * k + "a" * k + "{" + "," * k,
    lambda k: "struct a<(" * k,
    lambda k: "#define a \\\n" * k,  # one directive that runs over every line
    lambda k: "#define a {\n" * k,
    lambda k: " " * k + "\n" * k,
], ids=["never-closed", "nested", "repeated", "base-clauses", "unclosed-base", "unclosed-angles", "unclosed-arguments", "closing-only",
        "unclosed-braced-argument", "unclosed-nested-braces", "unclosed-call-before-braces", "long-braced-argument", "unclosed-parentheses",
        "continued-directive", "repeated-directives", "blank-lines"])
def test_the_body_read_is_linear(shape: Callable[[int], str]) -> None:
    ratio, _ = growth(lambda k: partial(lambda text: _Reader(text).read(), shape(k)), 375)
    assert ratio < GROWTH_LIMIT


@pytest.mark.parametrize("body", [
    lambda k: "struct Widget { " * k,
    lambda k: "struct Widget { void f(); };\n" * k,
    lambda k: "struct Widget {\nAB" + " " * k + "x; };\n",
    lambda k: "struct Widget { " + "AB" * k + " };\n",
    lambda k: "struct Widget { " + "enum " * k + "{" * k,
    lambda k: "struct Widget { " + "enum E { a }; " * k + "};\n",
], ids=["never-closed", "repeated", "blanks-after-a-capital", "long-capitals", "unclosed-enums", "nested-enums"])
def test_the_verdict_on_a_type_is_linear(body: Callable[[int], str]) -> None:
    ratio, _ = growth(lambda k: partial(_build, "Widget", [("w.hpp", _Reader(body(k)).read())]), 375)
    assert ratio < GROWTH_LIMIT
