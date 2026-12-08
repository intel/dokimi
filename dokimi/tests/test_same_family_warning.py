# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A judge of the answering model's vendor family is warned about on stderr, never refused."""

from dokimi.model_names import vendor_of, warn_judge_independence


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


def test_family_warnings_require_a_recognized_model_name(capsys):
    from dokimi.novelty.provenance import extractor_vendor_warning

    assert not warn_judge_independence("local", "magnum-opus-7b", "anthropic", "claude-sonnet-5-5")
    assert capsys.readouterr().err == ""
    assert extractor_vendor_warning("magnum-opus-7b", "claude-sonnet-5-5") is None

    assert not warn_judge_independence("mistral", "mistral-large", "mistral", "mistral-small")
    assert "mistral family" in capsys.readouterr().err
    warning = extractor_vendor_warning("mistral-large", "mistral-small")
    assert warning and "mistral models" in warning


def test_vendor_markers_match_whole_names_and_skip_routed_aliases():
    from dokimi.novelty.provenance import extractor_vendor_warning

    assert vendor_of("o3") == "openai"
    assert vendor_of("local/haiku") == "unknown"
    assert extractor_vendor_warning("gpt-6.1-sol", "claude-sonnet-5-5") is None
