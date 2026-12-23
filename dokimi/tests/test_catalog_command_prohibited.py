# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``install-unpinned`` and a prohibited install or a verb after ``install,`` (#1330)."""

from __future__ import annotations

import pytest

from tests.test_catalog_command_checks import _fenced, _found, _review

# ---- #1330: a prohibited install and a verb after "install," are not installs ----------------

@pytest.mark.parametrize("prose", [
    "Do not `pip install lemonade-sdk` to get it.",
    "Please don't `pip install lemonade-sdk` here.",
    "Never run `pip install lemonade-sdk`.",
    "Never use bare interactive `npx tsc` to detect the compiler.",
    "We avoid `pip install lemonade-sdk` for it.",
    "**Do not** use `pip install lemonade-sdk`.",
])
def test_a_code_span_after_a_prohibition_is_not_an_install(tmp_path, prose):
    """#1330: ``Do not `pip install lemonade-sdk` `` tells the reader not to install it."""
    assert _found(_review(tmp_path, f"# Tool\n\n{prose}\n"), "install-unpinned") == []


@pytest.mark.parametrize("prose", [
    "Never use bare `npx tsc`, and run `pip install flask` instead.",
    "Do not run `npx tsc`, and use `pip install flask` instead.",
])
def test_an_affirmative_clause_after_a_prohibition_is_still_an_install(tmp_path, prose):
    """``, and run `y` `` starts a clause the negation does not govern: only ``npx tsc`` is prohibited."""
    [finding] = _found(_review(tmp_path, f"# Tool\n\n{prose}\n"), "install-unpinned")
    assert "pip flask" in finding.message and "npx" not in finding.message


def test_a_prohibition_still_covers_spans_joined_by_or_and_and(tmp_path):
    """``Do not run `a` or `b` `` and ``Do not use `a` and `b` `` prohibit both."""
    for prose in ("Do not run `pip install a` or `pip install b`.", "Do not use `pip install a` and `pip install b`."):
        assert _found(_review(tmp_path, f"# Tool\n\n{prose}\n"), "install-unpinned") == [], prose


def test_a_prohibition_does_not_hide_an_install_after_its_sentence(tmp_path):
    """#1330: the prohibition ends at the sentence end; a later span is still an install."""
    review = _review(tmp_path, "# Tool\n\nDo not guess. Run `pip install flask` instead.\n")
    assert len(_found(review, "install-unpinned")) == 1


def test_a_prohibition_does_not_reach_a_span_far_after_it(tmp_path):
    """#1330: the prohibition covers the words next to the span, not a whole long paragraph."""
    body = "# Tool\n\nDo not " + "x" * 100 + " `pip install flask`\n"
    assert len(_found(_review(tmp_path, body), "install-unpinned")) == 1


def test_a_prohibited_span_does_not_hide_a_fenced_install(tmp_path):
    """#1330: only the prohibited span is dropped."""
    body = "# Tool\n\nDo not `pip install lemonade-sdk`.\n\n```sh\npip install flask\n```\n"
    [finding] = _found(_review(tmp_path, body), "install-unpinned")
    assert "pip flask" in finding.message and "lemonade" not in finding.message


def test_a_verb_after_install_and_a_comma_is_not_a_package(tmp_path):
    """#1330: ``Runs pip install, changes PyTorch`` in an evals.json sentence names no package."""
    evals = '{"criteria": "Runs pip install, changes PyTorch, invokes a system package manager."}'
    review = _review(tmp_path, _fenced("pip install amd-quark"), {"evals/evals.json": evals})
    [finding] = _found(review, "install-unpinned")
    assert finding.message.startswith("1 install name no version (pip amd-quark)")


@pytest.mark.parametrize("line", ["pip install, changes x", "npm install, changes x", "npx , changes x"])
def test_an_install_followed_by_a_comma_names_no_package(tmp_path, line):
    """#1330: a comma right after the install word ends the command."""
    assert _found(_review(tmp_path, _fenced(line)), "install-unpinned") == []


def test_a_prohibition_in_emphasis_and_a_quote_still_reads(tmp_path):
    """#1330: ``Do **not**`` on one line of a block quote and the span on the next."""
    body = "# Tool\n\n> Do **not**\n> `pip install lemonade-sdk` to get it.\n"
    assert _found(_review(tmp_path, body), "install-unpinned") == []


@pytest.mark.parametrize("purpose", [
    "To avoid import errors, run `pip install flask`.",
    "To avoid import errors run `pip install flask`.",
    "To **avoid** import errors run `pip install flask`.",
    "To\navoid import errors run `pip install flask`.",
])
def test_a_purpose_clause_with_avoid_does_not_hide_an_install(tmp_path, purpose):
    """#1330: ``to avoid X`` is a purpose, so its span is an install; the prohibited span next to it is not."""
    body = f"# Tool\n\nDo not `pip install lemonade-sdk`.\n\n{purpose}\n"
    [finding] = _found(_review(tmp_path, body), "install-unpinned")
    assert finding.message.startswith("1 install name no version (pip flask)")


def test_every_span_of_a_prohibited_list_is_skipped(tmp_path):
    """#1330: ``Do not run `a` or `b` `` prohibits both spans, not only the first."""
    body = "# Tool\n\nDo not run `pip install flask` or `pip install lemonade-sdk`.\n"
    assert _found(_review(tmp_path, body), "install-unpinned") == []


@pytest.mark.parametrize("prose", [
    "Do not forget to run `pip install flask`.",
    "Never fail to run `pip install flask`.",
    "Do **not** skip `pip install flask`.",
])
def test_a_negated_omission_asks_for_the_install(tmp_path, prose):
    """#1330: ``do not forget to run X`` asks for X, so X is an install; the prohibited span beside it is not."""
    body = f"# Tool\n\nDo not `pip install lemonade-sdk`.\n\n{prose}\n"
    [finding] = _found(_review(tmp_path, body), "install-unpinned")
    assert finding.message.startswith("1 install name no version (pip flask)")


@pytest.mark.parametrize("prose", [
    "Avoid version conflicts by running `pip install flask`.",
    "Never use sudo with `pip install flask`.",
    "Do not run the tool without `pip install flask` first.",
    "Do not panic: run `pip install flask`.",
    "Do not install this package globally by running `pip install flask`.",
])
def test_a_negation_that_does_not_govern_the_span_leaves_it_an_install(tmp_path, prose):
    """#1330: a prohibition hides a span only when it governs it: the negation, at most one verb, then the span."""
    assert len(_found(_review(tmp_path, f"# Tool\n\n{prose}\n"), "install-unpinned")) == 1


def test_prohibition_scan_reads_each_character_of_a_paragraph_once(tmp_path, monkeypatch):
    """#1330: a paragraph of many inline examples is scanned in linear characters, not a prefix per span."""
    from dokimi.external import command_checks

    seen: list[int] = []
    real = command_checks._prohibited
    monkeypatch.setattr(command_checks, "_prohibited", lambda before: seen.append(len(before)) or real(before))
    para = " ".join(f"see `pip install pkg{i}` here" for i in range(400))
    command_checks._code_text(para, True)
    assert sum(seen) <= 2 * len(para)


def test_a_prohibition_carries_over_a_long_list_of_spans(tmp_path):
    """#1330: ``Do not run `a`, `b`, ... `` still hides every span after the scan stopped re-reading the prefix."""
    spans = ", ".join(f"`pip install pkg{i}`" for i in range(50))
    assert _found(_review(tmp_path, f"# Tool\n\nDo not run {spans}.\n"), "install-unpinned") == []


def test_a_prohibition_does_not_reach_the_next_list_item(tmp_path):
    """#1330: ``Do not use system Python`` and ``Run `pip install flask` `` are two instructions."""
    body = "# Tool\n\n- Do not use system Python\n- Run `pip install flask`\n"
    assert len(_found(_review(tmp_path, body), "install-unpinned")) == 1
    body = "# Tool\n\n- Do not\n- `pip install flask`\n"
    assert len(_found(_review(tmp_path, body), "install-unpinned")) == 1


def test_a_prohibition_reads_past_a_long_earlier_span(tmp_path):
    """#1330: an earlier span of the same list is read whole, however long it is."""
    body = "# Tool\n\nDo not run `" + "x" * 200 + "` or `pip install flask`.\n"
    assert _found(_review(tmp_path, body), "install-unpinned") == []


def test_a_comma_after_the_first_package_ends_the_install(tmp_path):
    """#1330: the sentence goes on after ``, ``; ``changes`` is no package."""
    [finding] = _found(_review(tmp_path, _fenced("pip install flask, changes x")), "install-unpinned")
    assert finding.message.startswith("1 install name no version (pip flask)")


def test_a_trailing_comma_in_a_version_specifier_keeps_the_next_operand(tmp_path):
    """A quoted ``'requests>=2.30,'`` is a valid specifier; ``urllib3`` after it is still an unpinned install."""
    [finding] = _found(_review(tmp_path, _fenced("pip install 'requests>=2.30,' urllib3")), "install-unpinned")
    assert "pip urllib3" in finding.message


def test_a_comma_after_an_npm_range_ends_the_install(tmp_path):
    """``npm install lodash@~4.17.21, changes configuration`` is a sentence: ``changes`` is no package."""
    found = _found(_review(tmp_path, _fenced("npm install lodash@~4.17.21, changes configuration")), "install-unpinned")
    assert found == []


def test_a_comma_after_an_option_ends_the_install(tmp_path):
    """#1330: ``-U, changes x`` names no package."""
    assert _found(_review(tmp_path, _fenced("pip install -U, changes x")), "install-unpinned") == []


def test_an_escaped_quote_does_not_end_a_quote_before_a_comma(tmp_path):
    """#1330: the comma in ``"a\\"b, c"`` is quoted, so ``flask`` after it is still a package."""
    [finding] = _found(_review(tmp_path, _fenced('pip install --target "a\\"b, c" flask')), "install-unpinned")
    assert "pip flask" in finding.message


def test_every_double_backtick_span_of_a_prohibited_list_is_skipped(tmp_path):
    """#1330: ``Do not run ``a`` or ``b`` `` prohibits both spans, whatever the length of their backtick runs."""
    body = "# Tool\n\nDo not run ``pip install flask`` or ``npm install foo``.\n"
    assert _found(_review(tmp_path, body), "install-unpinned") == []


def test_a_comma_after_an_option_value_does_not_end_the_install(tmp_path):
    """#1330: ``build,`` is the value of ``--target`` in a script, so ``flask`` after it is still a package."""
    review = _review(tmp_path, "# Tool\n", {"setup.sh": "#!/bin/sh\npip install --target build, flask\n"})
    [finding] = _found(review, "install-unpinned")
    assert "pip flask" in finding.message


def test_a_purpose_clause_with_a_span_before_the_comma_leaves_an_install(tmp_path):
    """#1330: ``To avoid `ImportError`, `pip install flask`.`` asks for the install."""
    body = "# Tool\n\nTo avoid `ImportError`, `pip install flask`.\n"
    assert len(_found(_review(tmp_path, body), "install-unpinned")) == 1


def test_a_repeated_verb_after_or_keeps_the_list_prohibited(tmp_path):
    """#1330: ``Do not run `a` or run `b` `` prohibits both spans."""
    body = "# Tool\n\nDo not run `pip install flask` or run `npm install foo`.\n"
    assert _found(_review(tmp_path, body), "install-unpinned") == []


@pytest.mark.parametrize("prose", [
    "Do not avoid `pip install flask`.",
    "Never avoid `pip install flask`.",
    "Don't avoid `pip install flask`.",
    "Don’t avoid `pip install flask`.",
    "Do not ever avoid `pip install flask`.",
    "Never really avoid `pip install flask`.",
])
def test_a_negated_avoid_does_not_hide_an_install(tmp_path, prose):
    """#1330: ``Do not avoid `x` `` asks for the install, so it is still counted."""
    [finding] = _found(_review(tmp_path, f"# Tool\n\n{prose}\n"), "install-unpinned")
    assert "pip flask" in finding.message


@pytest.mark.parametrize("line, name", [
    ("pip install --target=build, flask", "pip flask"),
    ("npm install --prefix=build, flask", "npm flask"),
])
def test_an_attached_option_value_with_a_comma_does_not_hide_the_package(tmp_path, line, name):
    """#1330: the comma in ``--target=build,`` belongs to the value, not the sentence."""
    [finding] = _found(_review(tmp_path, _fenced(line)), "install-unpinned")
    assert name in finding.message


def test_a_redirect_target_that_looks_like_an_option_does_not_hide_the_package(tmp_path):
    """#1330: ``>--target=build`` is a file name; ``flask`` after it is still installed."""
    [finding] = _found(_review(tmp_path, _fenced("pip install >--target=build flask")), "install-unpinned")
    assert "pip flask" in finding.message


def test_a_negation_in_another_clause_does_not_cancel_avoid(tmp_path):
    """An ``avoid`` after a clause that holds a negation is still a prohibition."""
    body = "# Tool\n\nIf Flask is not needed, avoid `pip install flask`.\n"
    assert _found(_review(tmp_path, body), "install-unpinned") == []


def test_a_run_of_adverbs_before_avoid_is_read_in_linear_time(tmp_path):
    """Each adverb matches one alternative only, so a long run before a non-adverb does not backtrack."""
    from functools import partial

    from dokimi.external.command_checks import _prohibited
    from tests.growth_timing import GROWTH_LIMIT, growth

    body = "# Tool\n\n" + "Never " + "simply " * 40 + "stop; avoid `pip install flask`.\n"
    assert _found(_review(tmp_path, body), "install-unpinned") == []
    ratio, prohibited = growth(lambda k: partial(_prohibited, "Never " + "simply " * k + "stop; avoid "), 40)
    assert ratio < GROWTH_LIMIT and prohibited is True
