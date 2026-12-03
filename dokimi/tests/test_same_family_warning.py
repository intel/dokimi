# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A judge of the answering model's vendor family is warned about on stderr, never refused."""

from dokimi.utils import warn_judge_independence


def test_claude_judging_claude_warns_about_one_family(capsys):
    same = warn_judge_independence(
        "local",
        "claude-sonnet-5-5",
        "local",
        "claude-haiku-5-5",
        context="judge",
        roles=("answer", "judge"),
    )
    err = capsys.readouterr().err
    assert same is False
    assert "Evaluator independence warning" in err
    assert "anthropic" in err
    assert "family" in err


def test_two_unknown_vendors_get_no_extractor_warning():
    from dokimi.novelty import provenance

    assert provenance.extractor_vendor_warning("mymodel-a", "mymodel-b") is None
