# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""personas discover: a failed model call is exit 1 with one error line, not a traceback and exit 5 (#1555)."""

import os
import subprocess
import sys

import litellm
import pytest

from dokimi import cli, llm


def _auth(_request):
    raise litellm.AuthenticationError("invalid api key", llm_provider="openai", model="gpt-4o-mini")


def _rate_limit(_request):
    raise litellm.RateLimitError("slow down", llm_provider="openai", model="gpt-4o-mini")


def _runtime(_request):
    raise RuntimeError("boom")


CASES = {
    "auth": (_auth, "(model call to gpt-4o-mini): AuthenticationError"),
    "rate-limit": (_rate_limit, "(model call to gpt-4o-mini): RateLimitError"),
    "runtime": (_runtime, "(model call to gpt-4o-mini): RuntimeError: boom"),
    "not-json": (lambda _request: "this is not json", "the reply of the model call to gpt-4o-mini was unusable"),
    "empty": (lambda _request: '{"personas": []}',
              "the reply of the model call to gpt-4o-mini was unusable): UnusableReply: 'personas' is empty"),
    "null-persona": (lambda _request: '{"personas": [null]}',
                     "the reply of the model call to gpt-4o-mini was unusable): UnusableReply: Persona must be an object"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_failed_model_call_exits_1_with_one_line_and_no_file(tmp_path, monkeypatch, capsys, case):
    respond, fragment = CASES[case]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)  # the retries of a rate limit do not wait
    out = tmp_path / "lib.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "personas", "discover", "--product", "lib",
                                     "--description", "A library", "--model", "openai/gpt-4o-mini",
                                     "--out", str(out)])
    with llm.use_adapter(llm.FakeAdapter(respond=respond)):
        with pytest.raises(SystemExit) as exc:
            cli.main()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Error: persona generation failed " in err
    assert fragment in err
    assert "Traceback" not in err
    assert err.strip().endswith("; nothing was written")
    assert len(err.strip().splitlines()) == 1
    assert not out.exists()


def _run(monkeypatch, out, respond, *extra):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "personas", "discover", "--product", "lib",
                                     "--model", "openai/gpt-4o-mini", "--out", str(out), *extra])
    with llm.use_adapter(llm.FakeAdapter(respond=respond)):
        with pytest.raises(SystemExit) as exc:
            cli.main()
    return exc.value.code


def test_a_multiline_provider_error_is_still_one_stderr_line(tmp_path, monkeypatch, capsys):
    def respond(_request):
        raise RuntimeError("request failed\nretry later\r\nsoon")

    code = _run(monkeypatch, tmp_path / "lib.json", respond, "--description", "A library")
    assert code == 1
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert "RuntimeError: request failed retry later soon;" in err


def test_a_failure_after_save_analysis_names_the_kept_analysis(tmp_path, monkeypatch, capsys):
    class Analyzer:
        def __init__(self, **_):
            pass

        def analyze_repository(self, _repo):
            return {}

        def save_analysis(self, analysis, path):
            path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr("dokimi.commands.personas.PersonaAnalyzer", Analyzer)

    def respond(_request):
        raise RuntimeError("boom")

    out = tmp_path / "lib.json"
    code = _run(monkeypatch, out, respond, "--repo", "o/r", "--save-analysis")
    assert code == 1
    err = capsys.readouterr().err
    analysis = tmp_path / "lib_analysis.json"
    assert analysis.exists() and not out.exists()
    assert "nothing was written" not in err
    assert f"no personas file was written; the analysis saved to {analysis} is kept" in err


def test_a_provider_error_that_is_a_value_error_is_a_failed_call_not_an_unusable_reply(tmp_path, monkeypatch, capsys):
    class ProviderValueError(ValueError):
        pass

    def respond(_request):
        raise ProviderValueError("provider said no")

    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    out = tmp_path / "lib.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "personas", "discover", "--product", "lib",
                                     "--description", "A library", "--model", "openai/gpt-4o-mini",
                                     "--out", str(out)])
    with llm.use_adapter(llm.FakeAdapter(respond=respond)):
        with pytest.raises(SystemExit) as exc:
            cli.main()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "(model call to gpt-4o-mini): ProviderValueError: provider said no" in err
    assert "unusable" not in err
    assert not out.exists()


def test_a_bug_while_reading_a_good_reply_is_a_crash_not_a_failed_call(tmp_path, monkeypatch, capsys):
    reply = ('{"personas": [{"id": "a", "name": "A", "description": "d", "skill_level": "beginner", '
             '"concerns": [], "typical_questions": []}]}')

    def broken(_persona):
        raise KeyError("bug")

    monkeypatch.setattr("dokimi.personas.generator._typed", broken)
    out = tmp_path / "lib.json"
    code = _run(monkeypatch, out, lambda _request: reply, "--description", "A library")
    assert code == 5
    err = capsys.readouterr().err
    assert "persona generation failed" not in err
    assert not out.exists()


_CHILD = '''
import sys
from dokimi import cli, llm

def respond(_request):
    raise RuntimeError("boom\\nline2")

sys.argv = ["dokimi", "eval", "personas", "discover", "--product", "lib", "--description", "A library",
            "--model", "openai/gpt-4o-mini", "--out", sys.argv[1]]
with llm.use_adapter(llm.FakeAdapter(respond=respond)):
    cli.main()
'''


def test_a_real_process_writes_one_stderr_line_with_no_log_line_before_it(tmp_path):
    script = tmp_path / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    env = {**os.environ, "OPENAI_API_KEY": "sk-not-a-real-key", "PYTHONPATH": os.path.dirname(os.path.dirname(cli.__file__))}
    done = subprocess.run([sys.executable, str(script), str(tmp_path / "lib.json")],
                          capture_output=True, text=True, env=env, timeout=120, check=False)
    assert done.returncode == 1
    lines = done.stderr.strip().splitlines()
    assert len(lines) == 1, done.stderr
    assert lines[0].startswith("Error: persona generation failed (model call to gpt-4o-mini): RuntimeError: boom line2;")
