# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--cli-preset claude``: three different role models, a Codex judge when Codex is signed in,
and the validity warnings that remain. A fake runner stands for the CLIs: no model is called."""

from __future__ import annotations

import pytest

from dokimi import cli
from dokimi.novelty import cli_preset, cost
from dokimi.process import FakeRunner, reply
from dokimi.files import InputError


def _codex(signed_in: bool | None):
    """A runner for ``codex --version`` / ``codex login status``; ``None`` is a missing binary."""
    def handle(call):
        if signed_in is None:
            raise FileNotFoundError("codex")
        if call.argv[-1] == "--version":
            return reply("codex-cli 0.99.0\n")
        if signed_in:
            return reply("Logged in using ChatGPT\n")
        return reply("Not logged in\n", returncode=1)
    return FakeRunner(handle)


def _args(*extra: str):
    return cli.parse_args(["skill", "novelty", "analyze", "--artifact", "skill:x", *extra])


def _home(tmp_path, text: str | None):
    if text is not None:
        (tmp_path / "config.toml").write_text(text, encoding="utf-8")
    return {"CODEX_HOME": str(tmp_path)}


def test_a_signed_in_codex_judges_with_its_own_configured_model_and_no_vendor_warning_remains(tmp_path):
    fake = _codex(True)
    preset = cli_preset.resolve("claude", fake, _home(tmp_path, 'model = "gpt-test-1"\n'))
    assert (preset.answerer, preset.extractor, preset.judge) == (
        ("claude-cli", "haiku"), ("claude-cli", "opus"), ("codex-cli", "gpt-test-1"))
    assert preset.cross_vendor_judge and preset.remaining == ()
    # only the version and the sign-in status were asked: no model call
    assert [c.argv[1:] for c in fake.calls] == [("--version",), ("login", "status")]


@pytest.mark.parametrize("config", [None, "", "model = \"  \"\n", "model = 3\n", "not toml ["])
def test_a_signed_in_codex_with_no_configured_model_keeps_the_claude_judge_and_says_why(tmp_path, config):
    preset = cli_preset.resolve("claude", _codex(True), _home(tmp_path, config))
    assert preset.judge == ("claude-cli", "sonnet") and not preset.cross_vendor_judge
    assert "config.toml sets no `model`" in preset.remaining[-1]


def test_the_config_is_read_from_the_home_directory_without_codex_home(tmp_path, monkeypatch):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('model = " gpt-x "\n', encoding="utf-8")
    monkeypatch.setattr(cli_preset.Path, "home", lambda: tmp_path)
    assert cli_preset.codex_default_model({}) == "gpt-x"


@pytest.mark.parametrize("signed_in", [False, None])
def test_without_codex_the_three_roles_are_three_claude_models_and_the_warnings_say_why(signed_in, tmp_path):
    preset = cli_preset.resolve("claude", _codex(signed_in), _home(tmp_path, 'model = "gpt-test-1"\n'))
    roles = (preset.answerer, preset.extractor, preset.judge)
    assert roles == (("claude-cli", "haiku"), ("claude-cli", "opus"), ("claude-cli", "sonnet"))
    assert len({m for _, m in roles}) == 3 and not preset.cross_vendor_judge
    text = "\n".join(preset.remaining)
    assert "extractor (opus) and the judge (sonnet) are one vendor" in text
    assert "answerer (haiku) and the judge (sonnet) are one vendor" in text
    assert "codex login" in text and "one model" not in text


def test_apply_sets_the_roles_cost_reads_and_prints_the_remaining_warnings(monkeypatch, capsys):
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: False)
    args = _args("--cli-preset", "claude")
    cli_preset.apply(args)
    models = cost.role_models(args)
    assert models == {"extractor": ("opus", "claude-cli"), "answerer": ("haiku", "claude-cli"),
                      "judge": ("sonnet", "claude-cli")}
    err = capsys.readouterr().err
    assert "answerer claude-cli/haiku, extractor claude-cli/opus, judge claude-cli/sonnet" in err
    assert "Validity warnings that remain:" in err and "one vendor" in err


def test_apply_with_codex_reports_none_remaining(monkeypatch, capsys):  # judge from Codex config
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: True)
    monkeypatch.setattr(cli_preset, "codex_config", lambda env=None: ("gpt-test-1", ""))
    args = _args("--cli-preset", "claude")
    cli_preset.apply(args)
    assert cost.role_models(args)["judge"] == ("gpt-test-1", "codex-cli")
    assert "Validity warnings that remain: none" in capsys.readouterr().err


@pytest.mark.parametrize("flags, named", [
    (("--model", "claude-cli/opus"), "--model"),
    (("--judge-model", "sonnet"), "--judge-model"),
    (("--judge-provider", "claude-cli"), "--judge-provider"),
    (("--extract-model", "claude-cli/opus"), "--extract-model"),
])
def test_a_role_flag_beside_the_preset_is_refused(monkeypatch, flags, named):
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: pytest.fail("checked a CLI"))
    with pytest.raises(InputError, match=f"leave out .*{named}"):
        cli_preset.apply(_args("--cli-preset", "claude", *flags))


def test_without_the_flag_nothing_changes(monkeypatch):
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: pytest.fail("checked a CLI"))
    args = _args()
    assert cli_preset.apply(args) is None and args.judge_model is None


def test_probe_takes_the_flag():
    args = cli.parse_args(["skill", "novelty", "probe", "--artifact", "skill:x", "--atoms", "a.json",
                           "--cli-preset", "claude"])
    assert args.cli_preset == "claude"


def test_catalog_novelty_refuses_the_preset_before_it_reads_the_roles(monkeypatch, tmp_path):
    from dokimi.commands import catalog_novelty

    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: False)
    args = cli.parse_args(["catalog", "novelty", str(tmp_path), "--out-dir", str(tmp_path / "out"), "--cli-preset", "claude",
                           "--max-usd", "10"])
    with pytest.raises(InputError, match="not available on catalog novelty"):
        catalog_novelty.cmd_catalog_novelty(args)


def test_apply_returns_the_frozen_preset_it_set(monkeypatch):
    import dataclasses

    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: False)
    preset = cli_preset.apply(_args("--cli-preset", "claude"))
    assert preset is not None and preset.judge == ("claude-cli", "sonnet")
    with pytest.raises(dataclasses.FrozenInstanceError):
        preset.judge = ("claude-cli", "opus")  # type: ignore[misc]


def test_the_refusal_names_model_first():
    with pytest.raises(InputError, match="leave out --model, --judge-model"):
        cli_preset.apply(_args("--cli-preset", "claude", "--judge-model", "sonnet", "--model", "claude-cli/opus"))


@pytest.mark.parametrize("sub, extra", [("analyze", ()), ("probe", ("--atoms", "a.json"))])
def test_analyze_and_probe_apply_the_preset_before_anything_else(monkeypatch, sub, extra):
    from dokimi.commands import novelty

    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: pytest.fail("checked a CLI"))
    args = cli.parse_args(["skill", "novelty", sub, "--artifact", "skill:missing", *extra,
                           "--cli-preset", "claude", "--judge-model", "opus"])
    with pytest.raises(InputError, match="leave out --judge-model"):
        getattr(novelty, f"cmd_novelty_{sub}")(args)


def test_without_an_env_argument_codex_home_comes_from_the_process_environment(tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text('model = "gpt-env"\n', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert cli_preset.codex_default_model() == "gpt-env"


def test_a_blank_configured_model_is_no_model(tmp_path):
    assert cli_preset.codex_default_model(_home(tmp_path, 'model = "   "\n')) is None


def test_an_explicit_model_equal_to_the_default_is_still_refused(monkeypatch):
    from dokimi.defaults import DEFAULT_ANSWER_MODEL, DEFAULT_ANSWER_PROVIDER

    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: pytest.fail("checked a CLI"))
    args = _args("--cli-preset", "claude", "--model", f"{DEFAULT_ANSWER_PROVIDER}/{DEFAULT_ANSWER_MODEL}")
    assert args.model_named
    with pytest.raises(InputError, match="leave out --model"):
        cli_preset.apply(args)


def test_judge2_needs_its_own_provider_beside_the_preset(monkeypatch):
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: False)
    with pytest.raises(InputError, match="--judge2-provider"):
        cli_preset.apply(_args("--cli-preset", "claude", "--judge2", "opus"))
    args = _args("--cli-preset", "claude", "--judge2", "opus", "--judge2-provider", "claude-cli")
    assert cli_preset.apply(args) is not None


@pytest.mark.parametrize("config, reason", [
    ('model = "gpt-oss:20b"\nmodel_provider = "ollama"\n', "model_provider = 'ollama'"),
    ('profile = "x"\n[profiles.x]\nmodel = "gpt-5"\n', "no `model`"),
    ('model = "gpt-5"\nprofile = "x"\n', "selects a `profile`"),
])
def test_a_codex_model_that_needs_settings_exec_drops_is_not_used(tmp_path, config, reason):
    preset = cli_preset.resolve("claude", _codex(True), _home(tmp_path, config))
    assert preset.judge == ("claude-cli", "sonnet")
    assert reason in preset.remaining[-1]


def test_an_openai_model_provider_keeps_the_codex_model(tmp_path):
    preset = cli_preset.resolve("claude", _codex(True),
                                _home(tmp_path, 'model = "gpt-5"\nmodel_provider = "openai"\n'))
    assert preset.judge == ("codex-cli", "gpt-5")


def test_probe_warnings_name_the_model_that_wrote_the_saved_atoms(monkeypatch, capsys):
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: True)
    monkeypatch.setattr(cli_preset, "codex_config", lambda env=None: ("gpt-test-1", ""))
    preset = cli_preset.apply(_args("--cli-preset", "claude"), report=False)
    assert capsys.readouterr().err == ""
    cli_preset.print_report(preset, key_saved=True, key_extractor="opus")
    err = capsys.readouterr().err
    assert "extractor opus" in err and "none" in err
    cli_preset.print_report(preset, key_saved=True, key_extractor="gpt-test-1")
    err = capsys.readouterr().err
    assert "the extractor and the judge are one model (gpt-test-1)" in err and "none" not in err
    cli_preset.print_report(preset, key_saved=True, key_extractor=None)
    assert "name no extractor" in capsys.readouterr().err


@pytest.mark.parametrize("key_extractor", ["haiku", "claude-haiku-4-5"])
def test_probe_warns_when_the_answerer_wrote_the_saved_atoms(monkeypatch, capsys, key_extractor):
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: True)
    monkeypatch.setattr(cli_preset, "codex_config", lambda env=None: ("gpt-5", ""))
    preset = cli_preset.apply(_args("--cli-preset", "claude"), report=False)
    cli_preset.print_report(preset, key_saved=True, key_extractor=key_extractor)
    err = capsys.readouterr().err
    assert "the answerer (haiku) wrote the saved answer key" in err and "none" not in err


def test_two_unknown_vendors_are_not_read_as_one(monkeypatch, capsys):
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: True)
    monkeypatch.setattr(cli_preset, "codex_config", lambda env=None: ("o4-mini", ""))
    preset = cli_preset.apply(_args("--cli-preset", "claude"), report=False)
    cli_preset.print_report(preset, key_saved=True, key_extractor="deepseek-v4")
    err = capsys.readouterr().err
    assert "one vendor" not in err and "Validity warnings that remain: none" in err


def test_the_flag_choices_and_resolve_read_the_same_preset_names(monkeypatch):
    monkeypatch.setattr(cli_preset, "PRESETS", ("claude", "other"))
    monkeypatch.setattr(cli_preset, "codex_signed_in", lambda runner=None: False)
    assert _args("--cli-preset", "other").cli_preset == "other"  # the flag accepts a name added to PRESETS
    assert cli_preset.resolve("other").judge == ("claude-cli", "sonnet")  # and so does resolve()
    with pytest.raises(InputError, match="choose one of claude, other"):
        cli_preset.resolve("third")
