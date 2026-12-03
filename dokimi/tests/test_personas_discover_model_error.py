# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""personas discover: a failed model call is exit 1 with one error line, not a traceback and exit 5 (#1555)."""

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
    assert len(err.strip().splitlines()) == 1
    assert not out.exists()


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
