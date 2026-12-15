# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for dokimi.llm_cli: a logged-in coding-agent CLI as an LLM provider.

The payloads are trimmed from real ``claude -p --output-format json`` replies
(Claude Code 2.1.3xx): a success, an unknown model, a failed login.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from tests.cli_refusal import refusal
from dokimi import llm, llm_cli, process
from dokimi.metrics.usage import UsageRecord
from dokimi.process import FakeRunner, reply
from dokimi.files import InputError


def _ok(text: str = "PONG", **over) -> str:
    payload = {
        "type": "result", "is_error": False, "result": text, "stop_reason": "end_turn",
        "total_cost_usd": 0.005394,
        "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1340,
                  "cache_read_input_tokens": 10, "output_tokens": 3},
        "modelUsage": {"claude-sonnet-5-5": {"costUSD": 0.005394, "costBasis": "list"}},
    }
    payload.update(over)
    return json.dumps(payload)


def _err(result: str, status) -> str:
    return json.dumps({"type": "result", "is_error": True, "result": result,
                       "api_error_status": status, "usage": {}, "modelUsage": {}})


UNKNOWN_MODEL = _err("There's an issue with the selected model (claude-nope-1). "
                     "It may not exist or you may not have access to it.", 404)
NO_LOGIN = _err("Authentication error · This may be a temporary network issue, please try again", None)


@pytest.fixture
def runner(monkeypatch, tmp_path):
    """Every CLI call answers from ``runner.answers`` (a list, consumed in order)."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    def answer(call):
        # The system prompt file is removed after the call: keep what the CLI was given.
        if "--system-prompt-file" in call.argv:
            path = call.argv[call.argv.index("--system-prompt-file") + 1]
            fake.system_texts.append(Path(path).read_text(encoding="utf-8"))
        return fake.answers.pop(0)

    fake = FakeRunner(answer)
    fake.answers = []  # type: ignore[attr-defined]
    fake.system_texts = []  # type: ignore[attr-defined]
    monkeypatch.setattr(llm_cli.process, "run", fake)
    # The version is part of the cache key; a test of the key sets its own.
    monkeypatch.setattr(llm_cli, "cli_version", lambda provider: "2.1.303 (Claude Code)")
    return fake


def test_a_reply_reads_text_tokens_and_model_and_leaves_cost_unknown(runner):
    runner.answers.append(reply(_ok()))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="ping", system="Be terse.")
    assert out.text == "PONG"
    assert out.model_id == "claude-sonnet-5-5"
    u = out.usage
    assert (u.prompt_tokens, u.completion_tokens, u.total_tokens) == (1352, 3, 1355)
    assert (u.cache_write_tokens, u.cache_read_tokens) == (1340, 10)
    # A subscription is not billed per call: the CLI's figure is list price, kept apart.
    assert u.cost_usd is None and u.cost_known_calls == 0
    assert out.list_cost_usd == pytest.approx(0.005394)
    assert (u.model, u.provider) == ("sonnet", "claude-cli")


@pytest.mark.parametrize("over, text, model_id, total", [
    ({"modelUsage": {}}, "PONG", None, 1355),  # no model listed: the id is unknown, not an error
    ({"usage": None}, "PONG", "claude-sonnet-5-5", 0),
    ({"result": None}, "", "claude-sonnet-5-5", 1355),
], ids=["empty-model-usage", "null-usage", "null-result"])
def test_an_empty_model_usage_usage_or_result_still_parses(runner, over, text, model_id, total):
    runner.answers.append(reply(_ok(**over)))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="ping")
    assert (out.text, out.model_id, out.usage.total_tokens) == (text, model_id, total)


def test_the_call_is_isolated_and_the_prompt_goes_on_stdin(runner, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    for name in llm_cli.CLAUDE_ENV_DROP:
        monkeypatch.setenv(name, "parent")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-would-bill")
    monkeypatch.setenv("DOKIMI_TEST_KEEP", "kept")
    runner.answers.extend([reply(_ok()), reply(_ok())])
    llm_cli.call("claude-cli", model="haiku", prompt="x" * 300_000, system="Grade it.")
    llm_cli.call("claude-cli", model="haiku", prompt="again")
    first, second = runner.calls
    argv = list(first.argv)
    assert argv[:2] == ["claude", "-p"] and "--bare" not in argv
    for flag in ("--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--setting-sources") + 1] == ""
    assert runner.system_texts[0] == "Grade it."
    assert first.input == b"x" * 300_000 and "x" * 100 not in " ".join(argv)
    assert not llm_cli.CLAUDE_ENV_DROP & set(first.env)
    assert {"CLAUDE_CODE_ENTRYPOINT", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
            "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_PID"} <= llm_cli.CLAUDE_ENV_DROP
    assert first.env["DOKIMI_TEST_KEEP"] == "kept"
    # One fixed, empty directory: the cwd the CLI states is the same in every call.
    assert first.cwd == second.cwd and list(first.cwd.iterdir()) == []
    # No system prompt is still a system prompt: never the CLI's own agent prompt.
    assert "--system-prompt-file" in second.argv and runner.system_texts[1] == llm_cli.DEFAULT_SYSTEM


@pytest.mark.parametrize(("system", "written"), [
    pytest.param("sys \ud800", "sys ?", id="lone-high"),
    pytest.param("sys \udcff", "sys ?", id="lone-low"),
    pytest.param("sys \ud83d\ude00", "sys \U0001f600", id="json-pair"),
])
def test_a_surrogate_in_the_system_prompt_is_written_as_utf8_not_raised(runner, system, written):
    runner.answers.append(reply(_ok()))
    llm_cli.call("claude-cli", model="sonnet", prompt="q", system=system)
    assert runner.system_texts == [written]


def test_a_long_system_prompt_goes_in_a_file_not_an_argument(runner):
    # One argument is limited to 128 KiB on Linux; a system prompt of this size must not reach argv.
    system = "s" * 150_000
    runner.answers.append(reply(_ok()))
    llm_cli.call("claude-cli", model="sonnet", prompt="ping", system=system)
    assert runner.system_texts == [system]
    assert max(len(a) for a in runner.calls[0].argv) < 1_000


@pytest.mark.parametrize("answer, retryable, words", [
    (reply(UNKNOWN_MODEL, returncode=1), False, "selected model"),
    (reply(NO_LOGIN, returncode=1), False, "setup-token"),
    (reply(_err("Rate limit reached", 429), returncode=1), True, "Rate limit"),
    (reply(_err("Overloaded", 529), returncode=1), True, "Overloaded"),
    (reply("", timed_out=True), True, "no reply"),
    (reply("segfault", stderr="boom", returncode=139), False, "no JSON reply"),
    (reply("", stderr="API Error: 503 Service Unavailable, overloaded", returncode=1), True, "no JSON reply"),
    # An HTTP status the CLI prints is transient on its own, with no retry word beside it.
    (reply("", stderr="API Error: 503 Service Unavailable", returncode=1), True, "no JSON reply"),
    (reply(_err("API Error: 503 Service Unavailable", None), returncode=1), True, "503"),
    (reply(_err("API Error: 400 Bad Request: invalid request", None), returncode=1), False, "400"),
    # The structured status is authoritative: a quoted "error code 500" does not make a 400 retryable.
    (reply(_err("API Error: 400 invalid request; error code 500 in field x", 400), returncode=1), False, "400"),
    # Without the JSON: the first status the text names decides, and a subscription cap is not retried.
    (reply("", stderr="API Error: 400 Bad Request: invalid request; error code 500 in field x", returncode=1), False, "400"),
    (reply("", stderr="Claude AI usage limit reached. Error 429", returncode=1), False, "usage limit"),
    # A status printed as text decides alone, as a structured one does: a 400 naming rate_limit is a 400.
    (reply("", stderr="API Error: 400 Bad Request: invalid field rate_limit", returncode=1), False, "no JSON reply"),
    (reply(_err("API Error: 400 Bad Request: invalid field rate_limit", None), returncode=1), False, "400"),
])
def test_a_failed_call_says_whether_another_attempt_can_help(runner, answer, retryable, words):
    runner.answers.append(answer)
    with pytest.raises(llm_cli.CliCallError, match=words) as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is retryable
    assert llm.is_retryable(info.value) is retryable


# The status and word lists are written out here, not read from llm_cli: dropping a
# member from the module must fail a test, not drop the test with it.
@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504, 529])
def test_each_retryable_status_is_retried_whatever_the_message(runner, status):
    runner.answers.append(reply(_err("something went wrong", status), returncode=1))
    with pytest.raises(llm_cli.CliCallError) as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is True


@pytest.mark.parametrize("word", ["rate limit", "rate_limit", "overloaded", "timed out"])
def test_each_retryable_word_is_retried_without_a_status(runner, word):
    runner.answers.append(reply(_err(f"API said: {word}", None), returncode=1))
    with pytest.raises(llm_cli.CliCallError) as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is True


@pytest.mark.parametrize("status", [None, 400, 401, 404, 501])
def test_a_bad_request_or_auth_failure_is_not_retried(runner, status):
    runner.answers.append(reply(_err("invalid request error", status), returncode=1))
    with pytest.raises(llm_cli.CliCallError) as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is False


@pytest.mark.parametrize("message", ["Invalid request: unrecognized field rate_limit", "overloaded_error: bad"])
def test_a_structured_400_is_not_retried_because_its_message_names_a_retryable_word(runner, message):
    runner.answers.append(reply(_err(message, 400), returncode=1))
    with pytest.raises(llm_cli.CliCallError) as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is False


@pytest.mark.parametrize("status", [None, 429])
def test_a_subscription_usage_limit_is_not_retried(runner, status):
    # It resets after hours: three more CLI starts would only delay the same failure.
    runner.answers.append(reply(_err("Claude AI usage limit reached|1761660000", status), returncode=1))
    with pytest.raises(llm_cli.CliCallError, match="usage limit") as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is False


@pytest.mark.parametrize("answer", [
    reply(_ok("bad", is_error=True), returncode=0),  # is_error alone, exit 0
    reply(_ok("boom"), returncode=1),                # exit 1 alone, is_error false
])
def test_is_error_and_the_exit_code_each_mark_a_failure(runner, answer):
    runner.answers.append(answer)
    with pytest.raises(llm_cli.CliCallError) as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is False


def test_an_unusable_work_dir_is_a_permanent_cli_error(runner, monkeypatch, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocker))
    with pytest.raises(llm_cli.CliCallError, match="work dir") as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is False and runner.calls == []


def test_a_cli_provider_never_reads_an_api_key_file(runner, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", f"file:{tmp_path / 'missing'}")
    assert llm.resolve_api_key("claude-cli") is None
    runner.answers.append(reply(_ok("4")))
    assert llm.LLM("sonnet", provider="claude-cli", max_tokens=50).complete("2+2?").text == "4"


def test_a_missing_binary_is_a_permanent_error(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    def missing(call):
        raise FileNotFoundError("claude")
    monkeypatch.setattr(llm_cli.process, "run", FakeRunner(missing))
    with pytest.raises(llm_cli.CliCallError, match="not installed") as info:
        llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert info.value.retryable is False


def test_llm_routes_a_cli_provider_retries_it_and_meters_it(runner):
    runner.answers.extend([reply(_err("Rate limit reached", 429), returncode=1), reply(_ok("4"))])
    model = llm.LLM("sonnet", provider="claude-cli", max_tokens=50, retry_delay=0)
    out = model.complete("2+2?", system="Answer with a number.")
    assert out.text == "4" and len(runner.calls) == 2
    assert runner.calls[1].input == b"2+2?"
    assert model.metrics().completion_tokens == 3 and model.metrics().cost_usd is None


def test_tools_or_a_conversation_are_refused_before_any_call(runner):
    model = llm.LLM("sonnet", provider="claude-cli")
    with pytest.raises(llm_cli.CliCallError, match="one prompt"):
        model.chat([{"role": "user", "content": "hi"}],
                   tools=[{"type": "function", "function": {"name": "f"}}])
    with pytest.raises(llm_cli.CliCallError, match="one prompt"):
        model.chat([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
                    {"role": "user", "content": "c"}])
    from dokimi.eval.judge import Judge
    from dokimi.eval.panel import JudgePanel
    for sampling in ({"temperature": 0.0}, {"seed": 7}):  # --judge-temperature / --seed: before the run
        with pytest.raises(ValueError, match="temperature or seed"):
            Judge(model="sonnet", provider="claude-cli", **sampling)
        with pytest.raises(ValueError, match="temperature or seed"):  # eval score panel
            JudgePanel(default_provider="claude-cli", **sampling)
    JudgePanel(default_provider="claude-cli")
    with pytest.raises(llm_cli.CliCallError, match="temperature"):
        llm.LLM("sonnet", provider="claude-cli", seed=1).complete("x")
    assert runner.calls == []


def test_the_compatibility_entry_point_refuses_a_cli_provider_before_any_call(runner):
    from dokimi.llm import chat_completion

    with pytest.raises(llm_cli.CliCallError, match="chat_completion"):
        chat_completion([{"role": "user", "content": "ping"}], "sonnet", provider="claude-cli")
    assert runner.calls == []  # no model call is paid for: the caller would read a None response


def test_sampling_the_cli_cannot_honour_is_named():
    assert llm.unsupported_sampling_params("sonnet", "claude-cli", temperature=0.0, seed=7) == [
        "temperature", "seed"]
    assert llm.unsupported_sampling_params("sonnet", "claude-cli") == []


def test_the_judge_and_a_generator_reach_the_cli_backend(runner):
    from dokimi.eval.judge import JUDGE_PROVIDERS, Judge
    from dokimi.personas.generator import PersonaGenerator

    assert "claude-cli" in JUDGE_PROVIDERS and "claude-cli" in llm.ANSWER_PROVIDERS
    runner.answers.extend([reply(_ok("judged")), reply(_ok("generated"))])
    assert Judge(model="sonnet", provider="claude-cli").llm.invoke("grade").content == "judged"
    resp = PersonaGenerator(model="haiku", provider="claude-cli").llm.invoke("write")
    assert resp.content == "generated" and resp.usage.provider == "claude-cli"


def test_the_backend_doc_names_tools_as_the_command_that_refuses_a_cli_provider():
    from pathlib import Path

    from dokimi.commands import tools

    text = (Path(__file__).resolve().parents[1] / "docs" / "subscription-backends.md").read_text(encoding="utf-8")
    assert "claude-cli" not in tools.PROVIDERS
    assert "`--model`, `--judge`) or `--judge-provider`, except `tools`" in text


def test_the_reviewing_guide_lists_every_answer_provider():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "docs" / "reviewing.md").read_text(encoding="utf-8")
    assert [p for p in llm.ANSWER_PROVIDERS if f"`{p}`" not in text] == []


def _auth_runner(status: dict | None, version: str = "2.1.304 (Claude Code)"):
    def handle(call):
        if call.argv[-1] == "--version":
            if status is None:
                raise FileNotFoundError("claude")
            return reply(version + "\n")
        return reply(json.dumps(status))
    return FakeRunner(handle)


def test_detect_reports_install_login_and_method_without_a_model_call():
    fake = _auth_runner({"loggedIn": True, "authMethod": "oauth_token"})
    got = llm_cli.detect("claude-cli", runner=fake)
    assert (got.installed, got.authenticated, got.method, got.version) == (
        True, True, "oauth_token", "2.1.304 (Claude Code)")
    assert got.hint == "" and [c.argv[1:] for c in fake.calls] == [
        ("--version",), ("--setting-sources", "", "auth", "status")]
    out = llm_cli.detect("claude-cli", runner=_auth_runner({"loggedIn": False}))
    assert out.authenticated is False and "setup-token" in out.hint
    gone = llm_cli.detect("claude-cli", runner=_auth_runner(None))
    assert gone.installed is False and gone.authenticated is None
    bedrock = _auth_runner({"loggedIn": True, "authMethod": "third_party", "apiProvider": "bedrock"})
    route = llm_cli.detect("claude-cli", runner=bedrock)
    assert (route.authenticated, route.source, route.hint) == (True, "settings file", "")
    assert got.source == ""  # an OAuth login is not a settings-file route


def test_detect_with_an_empty_version_output_has_no_version_and_still_reads_the_login():
    fake = _auth_runner({"loggedIn": True, "authMethod": "oauth_token"}, version="")
    got = llm_cli.detect("claude-cli", runner=fake)
    assert (got.installed, got.version, got.authenticated, got.method, got.hint) == (
        True, "", True, "oauth_token", "")


def _settings_route_runner(login: dict):
    """``claude`` 2.1.300 with only a Bedrock route in settings.json: ``auth status`` reports the route,
    ``--setting-sources ""`` (how a call runs) the login."""
    def handle(call):
        if call.argv[-1] == "--version":
            return reply("2.1.300 (Claude Code)\n")
        if tuple(call.argv[1:3]) == ("--setting-sources", ""):
            return reply(json.dumps(login), returncode=0 if login["loggedIn"] else 1)
        return reply(json.dumps({"loggedIn": True, "authMethod": "third_party", "apiProvider": "bedrock"}))
    return FakeRunner(handle)


def test_detect_reads_the_login_a_call_can_use_not_a_settings_file_route(monkeypatch):
    from dokimi.commands.benchmark import _provider_checks

    alone = llm_cli.detect("claude-cli", runner=_settings_route_runner({"loggedIn": False, "authMethod": "none"}))
    assert (alone.authenticated, alone.method) == (False, "none") and "setup-token" in alone.hint
    both = llm_cli.detect("claude-cli", runner=_settings_route_runner({"loggedIn": True, "authMethod": "oauth_token"}))
    assert (both.authenticated, both.method, both.source) == (True, "oauth_token", "")
    monkeypatch.setattr(process, "run", _settings_route_runner({"loggedIn": False, "authMethod": "none"}))
    errors, _ = _provider_checks(["claude-cli"])
    assert errors and "is not signed in" in errors[0]


def test_backends_command_prints_one_row_per_backend(monkeypatch, capsys):
    from dokimi.commands.backends import cmd_backends

    monkeypatch.setattr(process, "run", _auth_runner(
        {"loggedIn": True, "authMethod": "third_party", "apiProvider": "bedrock"}))
    cmd_backends(argparse.Namespace(json=False))
    text = capsys.readouterr().out
    assert "| claude-cli | claude | 2.1.304 (Claude Code) | signed in (settings file) | third_party (bedrock) |" in text
    cmd_backends(argparse.Namespace(json=True))
    doc = json.loads(capsys.readouterr().out)  # one cli_output.v1 document
    assert doc["kind"] == "backends" and doc["verdict"] is None and doc["status"] == "complete"
    rows = {r["backend"]: r for r in doc["data"]["rows"]}
    assert set(rows) == {"claude-cli", "codex-cli", "copilot-cli"}  # the fake runner answers every binary alike
    assert rows["claude-cli"]["authenticated"] is True
    assert doc["summary"]["backends"] == len(doc["data"]["rows"])
    assert doc["summary"]["installed"] == len(rows)
    from dokimi import artifacts
    assert doc["run_id"] == artifacts.run_id()  # the id this process writes, as the artifacts carry it


def test_an_installed_cli_that_prints_no_version_is_unknown_not_not_installed(monkeypatch, capsys):
    from dokimi.commands.backends import cmd_backends

    monkeypatch.setattr(process, "run", _auth_runner({"loggedIn": True}, version=""))
    cmd_backends(argparse.Namespace(json=False))
    (row,) = [line for line in capsys.readouterr().out.splitlines() if line.startswith("| claude-cli |")]
    assert row.split("|")[3:5] == [" unknown ", " yes "]
    monkeypatch.setattr(process, "run", _auth_runner(None))
    cmd_backends(argparse.Namespace(json=False))
    (gone,) = [line for line in capsys.readouterr().out.splitlines() if line.startswith("| claude-cli |")]
    assert gone.split("|")[3] == " not installed "


def test_benchmark_preflight_checks_the_login_not_a_key(monkeypatch):
    from dokimi.commands.benchmark import _provider_checks

    monkeypatch.setenv("ANTHROPIC_API_KEY", "")  # no key anywhere: the CLI login is what counts
    monkeypatch.setattr(process, "run", _auth_runner({"loggedIn": False}))
    errors, _ = _provider_checks(["claude-cli"])
    assert any("not signed in" in e for e in errors)
    monkeypatch.setattr(process, "run", _auth_runner({"loggedIn": True}))
    assert _provider_checks(["claude-cli"]) == ([], [])
    monkeypatch.setattr(process, "run", _auth_runner(None))
    errors, _ = _provider_checks(["claude-cli"])
    assert any("not installed" in e for e in errors)
    monkeypatch.setattr(process, "run", _auth_runner({"loggedIn": True}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    errors, _ = _provider_checks(["openai"])
    assert any("missing OPENAI_API_KEY" in e for e in errors)


def test_the_preflight_probes_a_cli_provider_once_for_its_error_and_its_warning(monkeypatch):
    from dokimi.commands.benchmark import _provider_checks

    fake = _auth_runner("no answer")
    monkeypatch.setattr(process, "run", fake)
    errors, warnings = _provider_checks(["claude-cli", "claude-cli"])
    assert errors == [] and len(warnings) == 1
    assert [c.argv[-1] for c in fake.calls] == ["--version", "status"]  # one detect, not one per check


@pytest.mark.parametrize("argv", [
    ["eval", "score", "pointwise", "--judge", "claude-cli/opus", "--judge-temperature", "0"],
    ["eval", "score", "panel", "--model", "claude-cli/sonnet", "--judge-temperature", "0"],
])
def test_a_cli_judge_given_a_temperature_is_an_error_line_and_exit_2(argv, tmp_path, monkeypatch, capsys):
    from dokimi import cli

    answers = tmp_path / "answers.json"
    answers.write_text("[]", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", *argv, "--product", "p", "--answers", str(answers)])
    with refusal() as out:
        cli.main()
    err = capsys.readouterr().err
    assert out.code == 2 and err.startswith("Error: claude-cli takes no temperature")
    assert "Traceback" not in err


def test_a_judge_panel_refuses_sampling_on_the_cli_with_explicit_judges():
    from dokimi.eval.panel import JudgeConfig, JudgePanel

    with pytest.raises(ValueError, match="takes no temperature"):
        JudgePanel(judges=[JudgeConfig(role="a", model="sonnet", provider="claude-cli", temperature=0.0)])


def test_an_unanswered_login_check_is_a_warning_not_a_pass(monkeypatch):
    from dokimi.commands.benchmark import _login_warning, _provider_checks

    monkeypatch.setattr(process, "run", _auth_runner("no answer"))
    assert _provider_checks(["claude-cli"]) == ([], [
        "claude-cli: could not check the login ('claude auth status' gave no answer)"])
    assert "could not check the login" in _login_warning("claude-cli")
    monkeypatch.setattr(process, "run", _auth_runner({"loggedIn": True}))
    assert _login_warning("claude-cli") is None


def test_the_default_judge_runs_on_the_cli():
    from dokimi.defaults import DEFAULT_GENERATOR_MODEL
    from dokimi.judge_rule import default_judge

    # The shared rule: the first Claude alias not of the answerer's family (a gpt answerer: opus).
    assert default_judge(DEFAULT_GENERATOR_MODEL, "claude-cli") == ("opus", "claude-cli")


def test_a_cli_provider_needs_a_claude_model_on_the_command_line():
    from dokimi.cli import parse_args

    base = ["answers", "generate", "--product", "p", "--questions", "q.json", "--model", "claude-cli/gpt-6.1-sol"]
    with pytest.raises(SystemExit):
        parse_args(base)  # the default answer model is not a Claude model
    assert parse_args([*base, "--model", "haiku"]).model == "haiku"
    assert parse_args([*base, "--model", "claude-sonnet-5-5"]).model == "claude-sonnet-5-5"


@pytest.mark.parametrize("command", [
    ["evaluate", "--product", "demo", "--description", "demo"],
    ["benchmark", "run", "--library", "onetbb"],
])
def test_a_cli_judge_given_a_non_claude_model_is_refused_at_parse_time(command):
    from dokimi.cli import parse_args

    with refusal() as out:
        parse_args([*command, "--judge", "claude-cli/gpt-6.1-sol"])
    assert out.code == 2
    explicit = parse_args([*command, "--judge", "claude-cli/claude-sonnet-5-5"])
    assert (explicit.judge_model, explicit.judge_provider) == ("claude-sonnet-5-5", "claude-cli")
    implicit = parse_args([*command, "--model", "claude-cli/haiku"])
    assert (implicit.judge_model, implicit.judge_provider) == ("opus", "claude-cli")


def test_generators_accept_the_cli_provider(runner):
    from dokimi.personas.generator import PersonaGenerator
    from dokimi.questions.llm_gen import QuestionGenerator

    runner.answers.extend([reply(_ok("persona")), reply(_ok("question"))])
    assert PersonaGenerator(model="haiku", provider="claude-cli").llm.invoke("p").content == "persona"
    assert QuestionGenerator(model="haiku", provider="claude-cli").llm.invoke("q").content == "question"


def test_the_child_env_drops_billing_and_session_variables_by_prefix(runner, monkeypatch):
    # Named in review: an endpoint, a model alias override and a provider switch each
    # change who is billed; a messaging socket joins the parent's session.
    for name, value in {
        "ANTHROPIC_BASE_URL": "https://gateway.example", "ANTHROPIC_DEFAULT_SONNET_MODEL": "other",
        "ANTHROPIC_CUSTOM_HEADERS": "x: y", "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_MESSAGING_SOCKET": "messaging.sock", "CLAUDE_CODE_SSE_PORT": "1234",
        "CLAUDE_CODE_OAUTH_TOKEN": "headless-token", "CLAUDE_CONFIG_DIR": "/accounts/work",
    }.items():
        monkeypatch.setenv(name, value)
    runner.answers.append(reply(_ok()))
    llm_cli.call("claude-cli", model="sonnet", prompt="p")
    env = runner.calls[0].env
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_CUSTOM_HEADERS",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_SSE_PORT"):
        assert name not in env, name
    # The login is kept: the headless token and the account's config dir.
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "headless-token"
    assert env["CLAUDE_CONFIG_DIR"] == "/accounts/work"


def test_the_git_bash_path_a_windows_claude_needs_is_passed_on(runner, monkeypatch):
    bash = r"C:\Program Files\Git\bin\bash.exe"
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", bash)
    runner.answers.append(reply(_ok()))
    llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert runner.calls[0].env["CLAUDE_CODE_GIT_BASH_PATH"] == bash


def test_git_does_not_read_a_repository_above_the_work_dir(runner, monkeypatch, tmp_path):
    # The cache dir sits inside a git repository (a home directory under git): the CLI must not
    # read that repository's branch and status into its prompt. Probed with the call's own env.
    import os
    import subprocess

    home = tmp_path / "home"
    subprocess.run(["git", "init", "-q", str(home)], check=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / "cache"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path / "users-own"))
    # An inherited repository override names that repository too: git would not search at all.
    monkeypatch.setenv("GIT_DIR", str(home / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(home))
    runner.answers.append(reply(_ok()))
    llm_cli.call("claude-cli", model="sonnet", prompt="p")
    call = runner.calls[0]
    # The caller's own ceiling entry is kept next to the one for the work dir's parent.
    assert call.env["GIT_CEILING_DIRECTORIES"].split(os.pathsep) == [str(call.cwd.parent), str(tmp_path / "users-own")]
    assert "GIT_DIR" not in call.env and "GIT_WORK_TREE" not in call.env
    # Probed with the child's own env, overrides included: it must find no repository.
    probe = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=call.cwd, env=call.env,
                           capture_output=True, text=True)
    assert probe.returncode != 0, probe.stdout


def test_the_work_dir_is_under_the_users_cache_not_the_shared_temp_dir(monkeypatch, tmp_path):
    import tempfile

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "shared-tmp"))
    path = llm_cli.work_dir("claude-cli")
    assert path == tmp_path / "cache" / "dokimi" / "cli" / "claude-cli" and path.is_dir()
    assert not (tmp_path / "shared-tmp").exists()


def test_a_reply_names_the_main_model_the_cli_resolved(runner):
    # modelUsage lists a helper model too; the main one has the output tokens.
    payload = json.loads(_ok(modelUsage={"claude-haiku-5-5": {"outputTokens": 9},
                                         "claude-sonnet-5-5": {"outputTokens": 3}}))
    runner.answers.append(reply(json.dumps(payload)))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.model_id == "claude-sonnet-5-5"


@pytest.mark.parametrize("bad", [
    pytest.param("n/a", id="text"), pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"), pytest.param(-5, id="negative"), pytest.param([3], id="list"),
])
def test_a_token_count_that_does_not_parse_counts_as_0_and_the_reply_is_kept(runner, bad):
    runner.answers.append(reply(_ok(usage={"input_tokens": bad, "cache_creation_input_tokens": bad,
                                           "cache_read_input_tokens": bad, "output_tokens": bad})))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.text == "PONG"
    assert (out.usage.prompt_tokens, out.usage.completion_tokens, out.usage.cache_read_tokens) == (0, 0, 0)


def test_a_usage_that_is_not_an_object_gives_no_tokens(runner):
    runner.answers.append(reply(_ok(usage=[2, 3])))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.text == "PONG" and (out.usage.prompt_tokens, out.usage.completion_tokens) == (0, 0)


@pytest.mark.parametrize("bad", [
    pytest.param(True, id="true"), pytest.param(float("nan"), id="nan"), pytest.param(float("inf"), id="inf"),
    pytest.param(-0.5, id="negative"), pytest.param("0.5", id="string"),
])
def test_a_list_cost_that_is_not_a_finite_number_of_0_or_more_is_unknown(runner, bad):
    runner.answers.append(reply(_ok(total_cost_usd=bad)))
    assert llm_cli.call("claude-cli", model="sonnet", prompt="p").list_cost_usd is None


def test_a_list_cost_of_0_is_kept(runner):
    runner.answers.append(reply(_ok(total_cost_usd=0)))
    assert llm_cli.call("claude-cli", model="sonnet", prompt="p").list_cost_usd == 0.0


def test_a_model_usage_that_is_not_an_object_names_no_model(runner):
    runner.answers.append(reply(_ok(modelUsage=["claude-haiku-5-5"])))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.text == "PONG" and out.model_id is None


def test_an_empty_reply_gives_no_model_no_tokens_and_no_text(runner):
    # The parser's empty branches: no modelUsage entries, a null usage and a null result.
    runner.answers.append(reply(_ok(modelUsage={}, usage=None, result=None)))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.model_id is None and out.text == ""
    assert (out.usage.prompt_tokens, out.usage.completion_tokens, out.usage.resolved_model) == (0, 0, "")


def test_a_reply_without_a_model_usage_key_names_no_model(runner):
    payload = json.loads(_ok())
    del payload["modelUsage"]
    runner.answers.append(reply(json.dumps(payload)))
    out = llm_cli.call("claude-cli", model="sonnet", prompt="p")
    assert out.model_id is None and out.usage.resolved_model == ""


def test_the_llm_reply_carries_the_resolved_model_id(runner):
    runner.answers.append(reply(_ok()))
    request = llm.Request(model="sonnet", provider="claude-cli", litellm_model="sonnet",
                          messages=[{"role": "user", "content": "ping"}], max_tokens=50)
    assert llm._cli_reply(request).model_id == "claude-sonnet-5-5"


def test_the_prompt_is_the_user_turn_even_when_a_system_message_follows_it(runner):
    # The guard counts the non-system turns; the prompt must come from that turn, not the last message.
    runner.answers.append(reply(_ok()))
    request = llm.Request(model="sonnet", provider="claude-cli", litellm_model="sonnet",
                          messages=[{"role": "user", "content": "the question"},
                                    {"role": "system", "content": "the rules"}], max_tokens=50)
    llm._cli_reply(request)
    call = runner.calls[0]
    assert call.input.decode() == "the question"
    assert runner.system_texts == ["the rules"]


def test_an_agentic_arm_or_a_session_is_refused_on_the_cli_before_any_answer():
    from dokimi.eval import arms_refusals
    from dokimi.eval.arms_run import ArmsRunConfig
    from dokimi.treatments import create_treatments

    plain = create_treatments(["baseline", "docs"], top_k=3, rerank_threshold=0.3)
    agentic = create_treatments(["baseline", "agent"], top_k=3, rerank_threshold=0.3)
    cli = ArmsRunConfig(product="p", provider="claude-cli")
    arms_refusals.refuse_cli_arms(cli, plain)
    with pytest.raises(InputError, match="agentic arm"):
        arms_refusals.refuse_cli_arms(cli, agentic)
    with pytest.raises(InputError, match="--session-turns"):
        arms_refusals.refuse_cli_arms(ArmsRunConfig(product="p", provider="claude-cli", session_turns=3), plain)
    arms_refusals.refuse_cli_arms(ArmsRunConfig(product="p", provider="openai", session_turns=3), agentic)


def test_a_cli_judge_given_a_temperature_stops_the_full_pipeline_before_any_work(monkeypatch, capsys):
    from dokimi.commands import orchestrate
    from dokimi import orchestrator

    def pipeline_must_not_start(*args, **kwargs):
        raise AssertionError("the pipeline started before the sampling refusal")

    monkeypatch.setattr(orchestrator, "EvaluationPipeline", pipeline_must_not_start)
    args = argparse.Namespace(repo="owner/repo", description=None, product="demo",
                              judge_provider="claude-cli", judge_temperature=0.0)
    with refusal() as out:
        orchestrate.cmd_evaluate(args)
    assert out.code == 2 and "takes no temperature" in out.err


def test_every_command_with_a_hidden_or_default_model_refuses_the_cli_without_a_claude_model(capsys):
    from dokimi.cli import parse_args

    cases = [
        ["answers", "generate", "--product", "p", "--questions", "q.json", "--model", "claude-cli/gpt-6.1-sol"],
        ["eval", "questions", "generate", "--product", "p", "--personas", "p.json", "--model", "claude-cli/gpt-6.1-sol"],
        ["eval", "questions", "analyze", "--questions", "q.json", "--product", "p", "--model", "claude-cli/gpt-6.1-sol"],
        ["eval", "questions", "review", "--questions", "q.json", "--product", "p", "--model", "claude-cli/gpt-6.1-sol"],
        ["eval", "personas", "discover", "--product", "p", "--model", "claude-cli/gpt-6.1-sol"],
        ["subjects", "run", "subject.toml", "--model", "claude-cli/gpt-6.1-sol"],
    ]
    for argv in cases:
        with pytest.raises(SystemExit):
            parse_args(argv)
        # the refusal is the model gate, not an unrelated argparse error
        assert "takes a Claude model" in capsys.readouterr().err, argv
    assert parse_args(["subjects", "run", "subject.toml", "--model", "claude-cli/haiku"]).model == "haiku"


def test_every_agentic_arm_kind_is_refused_on_the_cli_including_wrapped_and_combined(demo_skill):
    from dokimi.skills import load_skill

    from dokimi.eval import arms_refusals
    from dokimi.eval.arms_run import ArmsRunConfig
    from dokimi.plugins import PluginWrappedTreatment
    from dokimi.treatments.arms import (
        BaselineTreatment,
        CombinedTreatment,
        MCPAgentTreatment,
        SkillAgentTreatment,
        SkillCatalogTreatment,
    )

    cli = ArmsRunConfig(product="p", provider="claude-cli")
    skill = load_skill(demo_skill)
    base = BaselineTreatment()
    agentic = {
        "mcp_agent": MCPAgentTreatment(mcp_client=None),
        "skill_agent": SkillAgentTreatment(skill),
        "skill_catalog": SkillCatalogTreatment([skill]),
        "combined_with_agent": CombinedTreatment([base, SkillAgentTreatment(skill)]),
        "plugin_wrapped_agent": PluginWrappedTreatment(SkillAgentTreatment(skill), []),
    }
    for arm in agentic.values():
        with pytest.raises(InputError, match="agentic arm"):
            arms_refusals.refuse_cli_arms(cli, [arm])
    arms_refusals.refuse_cli_arms(
        cli, [base, CombinedTreatment([base, base]), PluginWrappedTreatment(base, [])])


def test_the_arms_entry_point_refuses_a_cli_agentic_arm_before_any_answer(monkeypatch):
    from dokimi.eval import arm_runner, arms_run

    class RunnerMustNotStart:
        def __init__(self, *args, **kwargs):
            raise AssertionError("the arm runner started before the CLI refusal")

    monkeypatch.setattr(arm_runner, "ArmRunner", RunnerMustNotStart)
    monkeypatch.setattr(arms_run, "resolve_doc_library_id", lambda *a, **k: None)
    monkeypatch.setattr(arms_run, "validate_expected_skills", lambda *a, **k: None)
    config = arms_run.ArmsRunConfig(product="p", provider="claude-cli", model="sonnet", top_k=3)
    with pytest.raises(InputError, match="agentic arm"):
        arms_run.run_arms(config, ["baseline", "agent"], [])


def test_a_matrix_with_a_cli_agentic_cell_is_refused_before_the_first_cell_is_answered(monkeypatch, tmp_path, capsys):
    from dokimi.commands import arms
    from dokimi.eval import arm_runner
    from dokimi.eval import arms_run
    from dokimi.eval import cells as eval_cells

    class RunnerMustNotStart:
        def __init__(self, *args, **kwargs):
            raise AssertionError("a cell was answered before the CLI refusal")

    cells = [
        argparse.Namespace(name="api", model="gpt-6.1-sol", provider="openai", harness="arms-runner",
                           plugin_specs=[]),
        argparse.Namespace(name="cli", model="sonnet", provider="claude-cli", harness="arms-runner",
                           plugin_specs=[]),
    ]
    monkeypatch.setattr(arm_runner, "ArmRunner", RunnerMustNotStart)
    monkeypatch.setattr(eval_cells, "load_matrix_cells", lambda path: cells)
    monkeypatch.setattr(arms, "_load_questions", lambda path: [])
    monkeypatch.setattr(arms_run, "validate_supported_matrix_harnesses", lambda cells: None)
    monkeypatch.setattr(arms, "_validate_unique_cell_filenames", lambda cells: None)
    args = argparse.Namespace(arms="baseline,agent", questions="q.json", matrix_cells="m.json",
                              product="p", out_dir=str(tmp_path), top_k=3, rerank_threshold=0.3,
                              temperature=None, seed=None, judge=False, session_turns=None,
                              plugins="", harness="arms-runner", matrix_cell=None, judge_provider=None,
                              judge_model=None, max_iterations=5, context7_id=None,
                              out_json=None, out_md=None, plugin_deltas=True)
    with pytest.raises(InputError, match="agentic arm"):  # cli.main maps it to exit 2
        arms.cmd_arms_matrix_run(args)
    assert not tmp_path.joinpath("cells").exists()


def _matrix_run(monkeypatch, tmp_path, cli_model, arms_spec, capsys):
    """matrix-run on an API cell then a CLI cell, where no cell may run: the stderr of the exit."""
    import sys

    from dokimi import cli
    from dokimi.eval import arms_run

    cells = tmp_path / "cells.json"
    cells.write_text(json.dumps({"matrix": {"cells": [
        {"id": "api", "model": "gpt-6.1-sol", "provider": "openai", "harness": "arms-runner"},
        {"id": "cli", "model": cli_model, "provider": "claude-cli", "harness": "arms-runner"},
    ]}}), encoding="utf-8")
    questions = tmp_path / "q.json"
    questions.write_text(json.dumps([{"id": "q1", "question": "Q?"}]), encoding="utf-8")
    def cell_must_not_run(*a, **kw):
        raise AssertionError("a matrix cell ran before the CLI cell was refused")

    monkeypatch.setattr(arms_run, "run_arms", cell_must_not_run)
    monkeypatch.setattr(sys, "argv", ["dokimi", "arms", "matrix-run", "--product", "p",
                                      "--questions", str(questions), "--arm", arms_spec,
                                      "--matrix-cells", str(cells), "--out-dir", str(tmp_path / "out")])
    with refusal() as out:  # a usage error: exit 2, as the other input errors
        cli.main()
    assert out.code == 2
    return capsys.readouterr().err


def test_a_matrix_cell_pairing_a_cli_provider_with_a_non_claude_model_is_refused(
        monkeypatch, tmp_path, capsys):
    from dokimi.commands import arms
    from dokimi.eval.arms_run import ArmsRunConfig

    assert "takes a Claude model" in _matrix_run(monkeypatch, tmp_path, "gpt-6.1-sol", "baseline", capsys)
    # arms run --matrix-cells/--matrix-cell applies the cell the same way
    with pytest.raises(InputError, match="takes a Claude model"):
        arms._with_named_cell(ArmsRunConfig(product="p"), str(tmp_path / "cells.json"), "cli")


def test_the_direct_matrix_runner_refuses_a_later_cli_cell_before_the_first_cell_runs(monkeypatch):
    # run_matrix is the typed runner: its own preflight must check the cells against the arms
    # too, not only the command wrapper, or the first cell is paid for before the refusal.
    from dokimi.eval import arms_run
    from dokimi.eval.cells import MatrixCellDescriptor

    ran = []
    monkeypatch.setattr(arms_run, "run_arms", lambda *a, **kw: ran.append("answered") or {})
    cells = [
        MatrixCellDescriptor(name="api", model="gpt-6.1-sol", provider="openai", harness="arms-runner"),
        MatrixCellDescriptor(name="cli", model="sonnet", provider="claude-cli", harness="arms-runner"),
    ]
    config = arms_run.ArmsRunConfig(product="p", session_turns=2)
    with pytest.raises(InputError, match="matrix cell 'cli'"):
        arms_run.run_matrix(config, cells, ["baseline"], [{"id": "q1", "question": "Q?"}],
                            on_cell=lambda cell, out: ran.append(cell.name))
    assert ran == []


def test_matrix_cells_that_name_a_cli_model_pass_the_parse_gate_whatever_the_top_level_model(tmp_path):
    # The cells set provider and model per cell; the top-level --model default is not a cell's model.
    from dokimi import cli

    cells = tmp_path / "cells.json"
    cells.write_text(json.dumps({"matrix": {"cells": [
        {"id": "cli", "model": "sonnet", "provider": "claude-cli", "harness": "arms-runner"},
    ]}}), encoding="utf-8")
    questions = tmp_path / "q.json"
    questions.write_text(json.dumps([{"id": "q1", "question": "Q?"}]), encoding="utf-8")
    args = cli.parse_args(["arms", "matrix-run", "--product", "p", "--questions", str(questions),
                           "--arm", "baseline", "--matrix-cells", str(cells), "--model", "claude-cli/gpt-6.1-sol",
                           "--out-dir", str(tmp_path / "out")])
    assert args.provider == "claude-cli"


def test_evaluate_with_a_cli_judge_given_a_temperature_exits_2_like_the_other_judge_commands(
        monkeypatch, capsys):
    from dokimi import cli

    monkeypatch.setattr("sys.argv", ["dokimi", "evaluate", "--product", "demo", "--description", "demo",
                                     "--judge", "claude-cli/opus", "--judge-temperature", "0"])
    with refusal() as out:
        cli.main()
    err = capsys.readouterr().err
    assert out.code == 2 and err.startswith("Error: claude-cli takes no temperature")
    assert "Traceback" not in err


def test_benchmark_run_with_a_cli_judge_given_a_temperature_refuses_before_any_answer(monkeypatch, capsys):
    """The refusal comes before the pipeline is built, so no answer is paid for."""
    from dokimi import cli, orchestrator

    built = []
    monkeypatch.setattr(orchestrator, "EvaluationPipeline", lambda **kwargs: built.append(kwargs))
    monkeypatch.setattr("sys.argv", ["dokimi", "benchmark", "run", "--library", "onetbb",
                                     "--judge", "claude-cli/opus", "--judge-temperature", "0"])
    with refusal() as out:
        cli.main()
    err = capsys.readouterr().err
    assert out.code == 2 and err.startswith("Error: claude-cli takes no temperature")
    assert built == []


def test_the_main_model_falls_back_to_most_output_when_the_requested_family_is_unknown():
    usage = {"helper-a": {"outputTokens": 5}, "helper-b": {"outputTokens": 500}}
    assert llm_cli._main_model(usage, "claude-fable-5-1") == "helper-b"


def test_the_login_check_runs_with_the_same_reduced_env_as_the_call(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example")
    fake = _auth_runner({"loggedIn": True, "authMethod": "oauth_token"})
    llm_cli.detect("claude-cli", runner=fake)
    assert fake.calls
    for call in fake.calls:
        assert "ANTHROPIC_BASE_URL" not in call.env


def test_the_session_turns_flag_defaults_to_none():
    from dokimi.cli import parse_args

    args = parse_args(["arms", "run", "--product", "p", "--questions", "q.json", "--arm", "baseline",
                       "--model", "claude-cli/sonnet"])
    assert args.session_turns is None


def test_the_resolved_model_is_on_the_usage_row_and_in_its_metrics(runner):
    runner.answers.append(reply(_ok()))
    usage = llm.llm_call_with_usage("ping", model="sonnet", provider="claude-cli")[1]
    assert usage.resolved_model == "claude-sonnet-5-5"
    assert usage.as_metrics_dict()["resolved_model"] == "claude-sonnet-5-5"
    assert "resolved_model" not in UsageRecord().as_metrics_dict()


def test_a_sum_of_usage_rows_keeps_every_resolved_model_it_mixes():
    sonnet = UsageRecord(resolved_model="claude-sonnet-5-5")
    assert (sonnet + UsageRecord()).resolved_model == "claude-sonnet-5-5"
    assert (sonnet + UsageRecord(resolved_model="claude-sonnet-5-5")).resolved_model == "claude-sonnet-5-5"
    mixed = sonnet + UsageRecord(resolved_model="claude-opus-5-0")
    assert mixed.resolved_model == "claude-opus-5-0,claude-sonnet-5-5"


def test_a_cached_cli_reply_replays_the_resolved_model(runner, monkeypatch, tmp_path):
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "responses"))
    runner.answers.append(reply(_ok()))
    first = llm.llm_call_with_usage("ping", model="sonnet", provider="claude-cli")[1]
    second = llm.llm_call_with_usage("ping", model="sonnet", provider="claude-cli")[1]
    assert len(runner.calls) == 1  # the second reply came from the cache
    assert second.replayed and second.resolved_model == first.resolved_model == "claude-sonnet-5-5"


def test_a_cached_cli_reply_keeps_the_model_id_on_complete(runner, monkeypatch, tmp_path):
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "responses"))
    runner.answers.append(reply(_ok()))
    client = llm.LLM("sonnet", provider="claude-cli")
    first, second = client.complete("ping"), client.complete("ping")
    assert len(runner.calls) == 1  # the second reply came from the cache
    assert first.model_id == second.model_id == "claude-sonnet-5-5"


def test_a_new_cli_version_misses_the_response_cache(runner, monkeypatch, tmp_path):
    # An alias resolves inside the CLI: a new release can move "sonnet" to another model,
    # so its answers must not be replayed for the new one.
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "responses"))
    runner.answers.extend([reply(_ok("OLD")), reply(_ok("NEW"))])
    monkeypatch.setattr(llm_cli, "cli_version", lambda provider: "2.1.303 (Claude Code)")
    assert llm.llm_call_with_usage("ping", model="sonnet", provider="claude-cli")[0] == "OLD"
    monkeypatch.setattr(llm_cli, "cli_version", lambda provider: "2.1.400 (Claude Code)")
    assert llm.llm_call_with_usage("ping", model="sonnet", provider="claude-cli")[0] == "NEW"
    assert len(runner.calls) == 2


def test_the_cli_version_is_its_first_line_and_is_read_once(monkeypatch):
    llm_cli._version_line.cache_clear()
    fake = FakeRunner(lambda call: reply("2.1.303 (Claude Code)\nmore"))
    monkeypatch.setattr(llm_cli.process, "run", fake)
    try:
        assert llm_cli.cli_version("claude-cli") == "2.1.303 (Claude Code)"
        assert llm_cli.cli_version("claude-cli") == "2.1.303 (Claude Code)"
        assert len(fake.calls) == 1
    finally:
        llm_cli._version_line.cache_clear()


@pytest.mark.parametrize(
    "unreadable",
    [reply("", timed_out=True), reply("error: login broke", returncode=1), reply("")],
    ids=["timeout", "non-zero-exit-with-text", "no-output"],
)
def test_an_unreadable_cli_version_is_not_kept_for_the_process(monkeypatch, unreadable):
    # An empty or failed probe must not become the cache key for the rest of the process.
    llm_cli._version_line.cache_clear()
    answers = [unreadable, reply("2.1.303 (Claude Code)\nmore")]
    fake = FakeRunner(lambda call: answers.pop(0))
    monkeypatch.setattr(llm_cli.process, "run", fake)
    try:
        assert llm_cli.cli_version("claude-cli") == ""
        assert llm_cli.cli_version("claude-cli") == "2.1.303 (Claude Code)"
        assert len(fake.calls) == 2
    finally:
        llm_cli._version_line.cache_clear()


@pytest.mark.parametrize(
    "answer, status, exits, printed",
    [
        ("claude-cli", {"loggedIn": False}, True, "is not signed in"),
        ("claude-cli", "no answer", False, "could not check the login"),
        ("claude-cli", {"loggedIn": True}, False, "Preflight OK"),
        ("claude-cli", {"loggedIn": True, "authMethod": "third_party", "apiProvider": "bedrock"}, False,
         "claude-cli: signed in (settings file)"),
        ("openai", {"loggedIn": False}, True, "is not signed in"),
    ],
    ids=["signed-out-is-an-error", "no-answer-is-a-warning", "signed-in-passes",
         "settings-file-login-is-signed-in", "judge-login-is-checked"],
)
def test_benchmark_preflight_exit_status_follows_the_cli_login(monkeypatch, tmp_path, capsys,
                                                                answer, status, exits, printed):
    from dokimi.cli import build_parser
    from dokimi.commands import benchmark
    from dokimi.registry import ProductEntry

    class Registry:
        def get(self, key):
            return ProductEntry(key="onetbb", name="oneTBB", description="TBB", doc_sources=["local:docs"])

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(benchmark, "load_registry", lambda args: Registry())
    monkeypatch.setattr("dokimi.mcp.factory.create_doc_source_client", lambda doc_source: object())
    monkeypatch.setattr(process, "run", _auth_runner(status))
    args = build_parser().parse_args([
        "benchmark", "preflight", "--library", "onetbb", "--doc-source", "local:docs",
        "--model", f"{answer}/" + ("sonnet" if answer == "claude-cli" else "gpt-4o"), "--judge", "claude-cli/opus", "--out-dir", str(tmp_path / "out"),
    ])
    if exits:
        with refusal() as out:
            args.func(args)
        assert out.code == 2
    else:
        args.func(args)
    captured = capsys.readouterr()
    assert printed in captured.out + captured.err
    assert ("Preflight OK" in captured.out) is (not exits)
