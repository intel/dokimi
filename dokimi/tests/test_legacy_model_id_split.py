# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""legacy-model-id reads a retired ID spelled with a typographic dash, wrapped after a hyphen, or split by backticks (#1298)."""

from __future__ import annotations

import pytest

from tests.test_content_checks import _messages, _skill

_RETIRED = "claude-3-opus-20240229"


@pytest.mark.parametrize("dash", ["\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212", "\ufe63", "\uff0d"])
def test_typographic_dash_in_a_retired_model_id_is_flagged(tmp_path, dash):
    """#1298: a retired ID spelled with a look-alike hyphen is a legacy-model-id, in SKILL.md and a bundled file."""
    spelled = _RETIRED.replace("-", dash)
    _skill(tmp_path, "h", body=f"# h\nCall {spelled} now.\n", files={"references/n.md": f"\n{spelled}\n"})
    messages = _messages(tmp_path, "legacy-model-id")
    assert sorted(m.split(":")[0] for m in messages) == ["SKILL.md line 6", "references/n.md line 2"]


def test_spaced_dash_in_prose_is_not_a_retired_model_id(tmp_path):
    """#1298: a dash with spaces round it does not join the words of an ID."""
    _skill(tmp_path, "s", body="# s\nclaude \u2014 3 \u2014 opus \u2014 20240229\n")
    assert _messages(tmp_path, "legacy-model-id") == []


def test_dash_fold_keeps_length():
    """#1298: the dash table maps one character to one, so offsets stay valid."""
    from dokimi.external.lookalikes import fold

    text = "a\u2010b\u2011c\u2212d\uff0de\ufe63f"
    assert fold(text, nfkc="") == "a-b-c-d-e-f"


@pytest.mark.parametrize("body, line", [
    ("# w\nCall claude-3-opus-\n20240229 now.\n", 6),
    ("# w\nCall claude-3-\nopus-20240229 now.\n", 6),
    ("# w\n> Call claude-3-opus-  \n>   20240229 now.\n", 6),
    ("# w\n\nCall claude-3-opus-\r\n    20240229 now.\n", 7),
])
def test_retired_model_id_wrapped_after_a_hyphen_is_flagged(tmp_path, body, line):
    """#1298: a line break after a hyphen inside an ID is read as no break; the hit is on the line the ID starts."""
    _skill(tmp_path, "w", body=body)
    [message] = _messages(tmp_path, "legacy-model-id")
    assert f"SKILL.md line {line}:" in message
    assert f"'{_RETIRED}'" in message


def test_retired_model_id_wrapped_in_a_bundled_file_is_flagged(tmp_path):
    """#1298: the wrap is read in a bundled .md too."""
    _skill(tmp_path, "wb", files={"notes.md": "Use claude-3-\nopus-20240229 here.\n"})
    [message] = _messages(tmp_path, "legacy-model-id")
    assert message.startswith("notes.md line 1:")


@pytest.mark.parametrize("body", [
    "# n\n`claude-3-opus-`\nnotes about x\n",
    "# n\n`claude-3-opus-`\n\n`20240229`\n",
    "# n\nclaude-3-opus-\n\n20240229\n",
    "# n\nclaude-3-opus\n20240229\n",
])
def test_hyphen_ending_line_without_a_continuation_is_not_a_retired_id(tmp_path, body):
    """#1298: a blank line, or a line that does not complete an ID, is never joined."""
    _skill(tmp_path, "n", body=body)
    assert _messages(tmp_path, "legacy-model-id") == []


@pytest.mark.parametrize("body", [
    "# t\nCall `claude-3-opus-``20240229` now.\n",
    "# t\nCall `claude-3-opus``-20240229` now.\n",
    "# t\nCall `claude-3``-opus``-20240229` now.\n",
])
def test_retired_model_id_split_by_backticks_is_flagged(tmp_path, body):
    """#1298: backticks closed and reopened inside an ID are read as no break."""
    _skill(tmp_path, "t", body=body)
    [message] = _messages(tmp_path, "legacy-model-id")
    assert "SKILL.md line 6:" in message


def test_retired_model_id_split_by_backticks_in_a_bundled_file_is_flagged(tmp_path):
    """#1298: the split is read in a bundled .md too."""
    _skill(tmp_path, "tb", files={"notes.md": "Use `claude-3-opus``-20240229` here.\n"})
    [message] = _messages(tmp_path, "legacy-model-id")
    assert message.startswith("notes.md line 1:")


def test_backticks_between_two_words_are_not_a_retired_id(tmp_path):
    """#1298: backticks beside a space or round a listed ID change nothing."""
    _skill(tmp_path, "b", body="# b\n`claude-3-opus` `20240229` and `claude-3-opus-20240229`\n")
    [message] = _messages(tmp_path, "legacy-model-id")
    assert "line 6:" in message


def test_retired_model_id_in_code_spans_across_a_line_break_is_flagged():
    """#1298: closed and reopened code spans on two lines are one ID, reported on the line it starts."""
    from dokimi.external.content_checks import _legacy_hits

    [(_, message)] = _legacy_hits("SKILL.md", "`claude-3-opus-`\n`20240229`")
    assert "SKILL.md line 1:" in message


@pytest.mark.parametrize("text", ["gpt-\n4²", "gpt-``4²", "gpt‐\n4²"])
def test_joined_id_before_a_superscript_is_flagged(text):
    """#1298: a footnote mark after a joined ID does not hide it (the superscript stays a superscript)."""
    from dokimi.external.content_checks import _legacy_hits

    [(_, message)] = _legacy_hits("SKILL.md", text)
    assert "'gpt-4'" in message


@pytest.mark.parametrize("text", ["`claude-3-opus`\n`-20240229`", "claude-3-opus\n-20240229"])
def test_retired_model_id_broken_before_a_hyphen_is_flagged(text):
    """#1298: a line break right before a hyphen inside an ID (code spans or plain) is read as no break."""
    from dokimi.external.content_checks import _legacy_hits

    [(_, message)] = _legacy_hits("SKILL.md", text)
    assert "SKILL.md line 1:" in message


def test_line_before_a_list_item_is_not_joined_to_it():
    """#1298: `- item` after a line that ends in an ID word is not a hyphen inside an ID."""
    from dokimi.external.content_checks import _legacy_hits

    assert _legacy_hits("SKILL.md", "claude-3-opus\n- 20240229\n") == []


@pytest.mark.parametrize("text", ["gpt-\n4.１", "gpt-``4.１", "claude-3-\nopus-20240229‐notes", "gpt\u20104.``1"])
def test_joined_match_inside_a_longer_token_is_not_flagged(text):
    """#1298: a joined ID is checked against the letters-folded text: gpt-4.1 is not gpt-4, and a dash then letters goes on."""
    from dokimi.external.content_checks import _legacy_hits

    assert _legacy_hits("SKILL.md", text) == []


def test_joined_id_followed_by_another_id_one_character_later_reports_both():
    """#1298: a joined match ends where the ID ends, so an ID that starts right after it is still found."""
    from dokimi.external.content_checks import _legacy_hits

    hits = _legacy_hits("SKILL.md", "claude-3-opus-\n20240229,gpt-4")
    assert [m.split("'")[1] for _, m in hits] == [_RETIRED, "gpt-4"]


def test_horizontal_bar_is_not_a_hyphen():
    """#1298: the dash table stops at U+2014; U+2015 is a quotation dash and stays."""
    from dokimi.external.lookalikes import fold

    assert fold("a—b―c", nfkc="") == "a-b―c"


def test_package_names_with_a_typographic_dash_stay_two_installs(tmp_path):
    """#1298: `foo-bar` and `foo–bar` are two packages; the fold must not report them as one."""
    from dokimi.external.command_checks import _unpinned_in_readings

    text = "```bash\npip install foo-bar\npip install foo–bar\n```\n"
    assert _unpinned_in_readings(text, True) == ["pip foo-bar", "pip foo–bar"]


def _unpinned_messages(body):
    from dokimi.external.command_checks import skill_md_findings

    return [m for code, m in skill_md_findings(body) if code == "install-unpinned"]


def test_dash_package_name_is_restored_on_the_operand_not_an_option_value():
    """#1298: a URL option value that holds `foo\u2013bar` does not take the dash of the operand `foo-bar`."""
    [message] = _unpinned_messages(
        "```bash\npip install --index-url https://foo\u2013bar/simple foo-bar\npip install foo\u2013bar\n```\n")
    assert "pip foo-bar" in message and "pip foo\u2013bar" in message


def test_dash_package_name_before_pnpm_dlx_is_restored():
    """#1298: a `--package` selection before `dlx` keeps its dash, so two spellings are two packages."""
    [message] = _unpinned_messages("```bash\npnpm --package=foo-bar dlx node\npnpm --package=foo\u2013bar dlx node\n```\n")
    assert "pnpm foo-bar" in message and "pnpm foo\u2013bar" in message


def test_dash_package_name_is_not_taken_from_a_bare_option_value():
    """#1298: `--target foo–bar` is a directory, so the operand `foo-bar` keeps its spelling and both installs are one."""
    [message] = _unpinned_messages("```bash\npip install --target foo–bar foo-bar\npip install foo-bar\n```\n")
    assert "foo–bar" not in message and "pip foo-bar" in message


@pytest.mark.parametrize("text", ["gpt‐4``.1", "gpt-4``.1"])
def test_id_cut_short_by_a_backtick_split_is_not_flagged(text):
    """#1298: `gpt-4` then a backtick split and `.1` reads gpt-4.1, so the piece `gpt-4` is not a retired ID."""
    from dokimi.external.content_checks import _legacy_hits

    assert _legacy_hits("SKILL.md", text) == []


@pytest.mark.parametrize("body, first, second", [
    ("npm install foo-bar@latest\nnpm install foo–bar@latest\n", "npm foo-bar", "npm foo–bar"),
    ("pip install foo-bar[x]\npip install foo–bar[x]\n", "pip foo-bar", "pip foo–bar"),
    ("pip install --no-cache-dir foo–bar foo-bar\n", "pip foo–bar", "pip foo-bar"),
    ("pip install foo-bar\npip install Foo–Bar\n", "pip foo-bar", "pip foo–bar"),
])
def test_dash_package_names_stay_apart_with_a_suffix_a_boolean_flag_or_capitals(body, first, second):
    """#1298: a tag, extras, a flag that takes no value and capitals do not make two spellings one package."""
    from dokimi.external.command_checks import _unpinned_in_readings

    assert _unpinned_in_readings(body, False) == [first, second]


def test_quoted_word_ending_in_a_comma_does_not_end_the_install():
    """#1298 review: `'./local,'` is a quoted path whose comma is its own, so `flask` after it is still read."""
    from dokimi.external.command_checks import _unpinned_in_readings

    assert _unpinned_in_readings("pip install './local,' flask\n", False) == ["pip flask"]


@pytest.mark.parametrize("tail", ["\"\"", "''"])
def test_empty_quotes_after_a_quoted_comma_keep_it_quoted(tail):
    """#1298 review: `'./local,'""` is one operand whose comma is quoted; the empty quotes do not unquote it."""
    from dokimi.external.command_checks import _unpinned_in_readings as u

    assert u("pip install './local,'" + tail + " flask\n", False) == ["pip flask"]
    assert u("pip install ./local\\,\"\" flask\n", False) == ["pip flask"]


def test_escaped_comma_in_a_path_operand_does_not_end_the_install():
    """#1298 review: `./local\\,` is a path whose comma is escaped, so `flask` after it is still read."""
    from dokimi.external.command_checks import _unpinned_in_readings

    assert _unpinned_in_readings("pip install ./local\\, flask\n", False) == ["pip flask"]


def test_comma_quoted_in_part_of_a_shell_word_is_its_own():
    """#1298 review: `./local','` is one shell word whose comma is quoted, so `flask` after it is still read."""
    from dokimi.external.command_checks import _unpinned_in_readings

    assert _unpinned_in_readings("pip install ./local\',\' flask\n", False) == ["pip flask"]


def test_backslash_before_a_letter_in_double_quotes_is_kept():
    """#1298 review: `"C:\\work,"` keeps its backslash, as the shell lexer does, so its quoted comma is its own."""
    from dokimi.external.command_checks import _unpinned_in_readings

    assert _unpinned_in_readings('pip install "C:\\work," flask\n', False) == ["pip flask"]


def test_comma_quoting_is_read_per_occurrence():
    """#1298 review: a quoted `'./local,'` does not make a later unquoted `./local,` a path: that comma ends the sentence."""
    from dokimi.external.command_checks import _unpinned_in_readings

    assert _unpinned_in_readings("pip install './local,' ./local, then run tests\n", False) == []


def test_start_of_a_longer_token_joined_by_backticks_is_not_flagged():
    """#1298 review: `prefix``gpt‐4` is one token, so the gpt-4 inside it is not a retired ID."""
    from dokimi.external.content_checks import _legacy_hits

    assert _legacy_hits("SKILL.md", "prefix``gpt\u20104\n") == []


@pytest.mark.parametrize("manager", ["npm", "pip"])
def test_dash_name_is_restored_from_the_unpinned_operand(manager):
    """#1298 review: `foo-bar@1`/`foo-bar==1` is pinned, so the unpinned `foo–bar` keeps its own spelling."""
    from dokimi.external.command_checks import _unpinned_in_readings

    pin = "@1" if manager == "npm" else "==1"
    text = f"```bash\n{manager} install foo-bar{pin} foo\u2013bar\n{manager} install foo-bar\n```\n"
    assert _unpinned_in_readings(text, True) == [f"{manager} foo\u2013bar", f"{manager} foo-bar"]


@pytest.mark.parametrize("body", [
    "# d\nuse gpt-4\n-v flag\n",
    "# d\nuse gpt-4\n-o out\n",
    "# d\nmodel: gpt-4\n-1 is the default\n",
])
def test_retired_model_id_before_a_line_starting_with_a_dash_is_flagged(tmp_path, body):
    """#1298: a line break before ``-x`` joins only where the joined text lists an ID; ``gpt-4`` then stays."""
    _skill(tmp_path, "dl", body=body)
    [message] = _messages(tmp_path, "legacy-model-id")
    assert "'gpt-4'" in message


def test_retired_model_id_continued_on_a_dash_line_is_one_id(tmp_path):
    """#1298: ``gpt-4\n-turbo`` reads as gpt-4-turbo, not gpt-4."""
    _skill(tmp_path, "dt", body="# d\nuse gpt-4\n-turbo now\n")
    [message] = _messages(tmp_path, "legacy-model-id")
    assert "'gpt-4-turbo'" in message


def test_backtick_join_before_a_dash_is_one_token_not_a_retired_id():
    """#1298: ``gpt-4`` + closed and reopened backticks + ``-notes`` is one token; only a line break gets the dash exception."""
    from dokimi.external.content_checks import _legacy_hits

    assert _legacy_hits("SKILL.md", "`gpt-4``-notes`") == []
