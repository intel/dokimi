# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One default retrieval breadth for every command that takes ``--top-k`` (#1969, part of #1595).

The flag, else ``retrieval.top_k`` of the runtime config, else ``DEFAULT_RETRIEVAL_TOP_K`` (3): ``arms run``,
``arms matrix-run`` and ``subjects run`` ask the doc source for that many docs, as ``evaluate`` and
``answers generate`` do. The doc source is a spy and the answers come from a stub, so nothing leaves the host.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

import dokimi.eval.arm_runner as arm_runner_mod
from dokimi import llm_cli
from dokimi.cli import parse_args
from dokimi.commands._shared import resolve_top_k
from dokimi.defaults import DEFAULT_RETRIEVAL_TOP_K
from dokimi.eval.arms_run import ArmsRunConfig
from dokimi.files import InputError
from dokimi.treatments.arms import DocTreatment, MCPAgentTreatment
from dokimi.treatments.factory import create_treatment, create_treatments
from dokimi.treatments.tools import DocQueryTool
from tests.answers_command_helpers import _Docs
from tests.cli_refusal import refusal


def _write_config(monkeypatch, tmp_path: Path, text: str | None) -> None:
    path = tmp_path / "products.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr("dokimi.config.runtime_config_path", lambda: path)


@pytest.mark.parametrize(("config", "expected"), [
    (None, DEFAULT_RETRIEVAL_TOP_K),                  # no config file
    ("products:\n", DEFAULT_RETRIEVAL_TOP_K),         # no retrieval block
    ("retrieval:\n", DEFAULT_RETRIEVAL_TOP_K),        # an empty one
    ("retrieval: {}\n", DEFAULT_RETRIEVAL_TOP_K),
    ("retrieval:\n  top_k: 4\n", 4),
    ("retrieval:\n  top_k: 1\n", 1),
])
def test_the_config_gives_the_breadth_the_flag_leaves_out(monkeypatch, tmp_path, config, expected):
    _write_config(monkeypatch, tmp_path, config)
    assert resolve_top_k(None) == expected


@pytest.mark.parametrize("config", [
    "retrieval:\n  top_k: 0\n", "retrieval:\n  top_k: -1\n", "retrieval:\n  top_k: true\n",
    "retrieval:\n  top_k: '3'\n", "retrieval:\n  top_k:\n", "retrieval:\n  top_k: 3.0\n",
])
def test_a_config_breadth_that_is_not_a_positive_integer_is_refused(monkeypatch, tmp_path, config):
    _write_config(monkeypatch, tmp_path, config)
    with pytest.raises(InputError, match="retrieval.top_k in the config must be a positive integer"):
        resolve_top_k(None)


@pytest.mark.parametrize("config", ["retrieval: 3\n", "retrieval: [3]\n", "retrieval: '3'\n"])
def test_a_retrieval_block_that_is_not_a_mapping_is_refused(monkeypatch, tmp_path, config):
    _write_config(monkeypatch, tmp_path, config)
    with pytest.raises(InputError, match="'retrieval' in .* must be a mapping"):
        resolve_top_k(None)


def test_the_flag_wins_and_the_config_is_not_read(monkeypatch, tmp_path):
    _write_config(monkeypatch, tmp_path, "retrieval:\n  top_k: 0\n")  # refused if it were read
    assert resolve_top_k(5) == 5


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Inputs of the three commands, a doc-source spy, and answers from a stub. ``env.asked`` lists max_results."""
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    docs = docs_dir / "docs.md"
    docs.write_text("# Demo\nUse parallel_for for loops.\n", encoding="utf-8")
    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps([{"id": "q1", "question": "What API runs loops?"},
                                     {"id": "q2", "question": "What API runs reductions?"}]), encoding="utf-8")
    cells = tmp_path / "matrix.cells.json"
    cells.write_text(json.dumps({"matrix": {"cells": [
        {"id": "cell-a", "model": "m", "provider": "openai", "harness": "arms-runner", "plugins": []}]}}),
        encoding="utf-8")
    profile = tmp_path / "plain.md"
    profile.write_text("---\nid: plain\nname: Plain\ndescription: d\n---\nAnswer plainly.\n", encoding="utf-8")
    subject = tmp_path / "subject.toml"
    subject.write_text(f"""
baseline = "profile:{profile.as_posix()}"

[subject]
id = "docs-subject"
kind = "doc-source"
ref = "local:{docs.as_posix()}"

[suite]
products = ["demo"]
questions = ["{questions.as_posix()}"]
""", encoding="utf-8")
    spy = _Docs()
    monkeypatch.setattr("dokimi.mcp.factory.create_doc_source_client", lambda source, cache_dir=None: spy)
    monkeypatch.setattr("dokimi.eval.reranker.SENTENCE_TRANSFORMERS_AVAILABLE", False)
    _write_config(monkeypatch, tmp_path, None)
    calls: list[str] = []

    def answer(prompt, model, provider="openai", **kw):
        calls.append(prompt)
        return f"answer {len(calls)}", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", answer)
    arms = f"baseline,docs:local:{docs}"
    commands = {
        "arms run": ["arms", "run", "--product", "demo", "--questions", str(questions), "--arm", arms,
                     "--context7-id", "/demo/docs", "--concurrency", "1", "--out-dir", str(tmp_path / "out")],
        "arms matrix-run": ["arms", "matrix-run", "--product", "demo", "--questions", str(questions), "--arm", arms,
                            "--matrix-cells", str(cells), "--context7-id", "/demo/docs", "--concurrency", "1",
                            "--out-dir", str(tmp_path / "out")],
        "subjects run": ["subjects", "run", str(subject), "--context7-id", "/demo/docs", "--concurrency", "1",
                         "--out-dir", str(tmp_path / "out")],
    }
    return {"asked": spy.asked, "commands": commands, "calls": calls, "dir": tmp_path, "questions": questions,
            "arms": arms, "profile": profile}


def _run(argv: list[str]) -> None:
    args = parse_args(argv)
    args.func(args)


@pytest.mark.parametrize("command", ["arms run", "arms matrix-run", "subjects run"])
@pytest.mark.parametrize(("flags", "config", "expected"), [
    ((), None, 3),                                      # the default, as evaluate has it
    (("--top-k", "5"), None, 5),                        # the flag
    ((), "retrieval:\n  top_k: 4\n", 4),                # the config
    (("--top-k", "5"), "retrieval:\n  top_k: 4\n", 5),  # the flag over the config
])
def test_a_command_asks_the_doc_source_for_the_breadth_it_resolves(monkeypatch, env, command, flags, config, expected):
    _write_config(monkeypatch, env["dir"], config)
    _run([*env["commands"][command], *flags])
    assert env["asked"], "the docs arm asked the doc source"
    assert {a["max_results"] for a in env["asked"]} == {expected}


@pytest.mark.parametrize("command", ["arms run", "arms matrix-run", "subjects run"])
def test_a_config_breadth_that_is_refused_stops_the_command_before_the_doc_source_is_asked(monkeypatch, env, command):
    _write_config(monkeypatch, env["dir"], "retrieval:\n  top_k: 0\n")
    with refusal() as exc:
        _run(env["commands"][command])
    assert exc.code == 2 and "retrieval.top_k in the config must be a positive integer" in exc.err
    assert env["asked"] == [] and env["calls"] == []


@pytest.mark.parametrize("command", ["arms run", "arms matrix-run", "subjects run"])
def test_a_flag_breadth_of_zero_is_refused(env, capsys, command):
    with pytest.raises(SystemExit) as stop:
        parse_args([*env["commands"][command], "--top-k", "0"])
    assert stop.value.code == 2 and "--top-k" in capsys.readouterr().err


@pytest.mark.parametrize(("kind", "message"), [
    ("docs", "this checkpoint has no resume fingerprint"),  # a doc arm cannot be fingerprinted, so it is never resumed
    ("profile", "questions, run settings or treatment contents differ from the checkpoint"),
])
def test_a_run_stopped_at_5_is_refused_on_resume_without_the_flag(monkeypatch, env, kind, message):
    """Answers of two breadths never end up in one file: the resume is refused, and goes on with ``--top-k 5``."""
    state = {"stop": 3}

    def answer(prompt, model, provider="openai", **kw):
        env["calls"].append(prompt)
        if len(env["calls"]) == state["stop"]:
            raise llm_cli.CliCallError("usage limit exceeded", retryable=False, run_wide=True)
        return f"answer {len(env['calls'])}", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", answer)
    tmp = env["dir"]
    arms = env["arms"] if kind == "docs" else f"baseline,profile:{env['profile']}"
    base = ["arms", "run", "--product", "demo", "--questions", str(env["questions"]), "--arm", arms,
            "--context7-id", "/demo/docs", "--concurrency", "1", "--out", str(tmp / "arms.json"),
            "--out-md", str(tmp / "arms.md")]
    with refusal() as exc:
        _run([*base, "--top-k", "5", "--out-dir", str(tmp / "run-1")])
    assert exc.code == 1
    partial = tmp / "run-1" / "arms.v1.partial.json"
    assert {a["max_results"] for a in env["asked"]} <= {5}

    state["stop"] = 0
    env["asked"].clear()
    calls_before = len(env["calls"])
    resume = [*base, "--out-dir", str(tmp / "run-2"), "--resume-from", str(partial)]
    with refusal() as exc:
        _run(resume)
    assert exc.code == 2 and message in exc.err
    assert env["asked"] == [] and len(env["calls"]) == calls_before

    if kind == "profile":
        _run([*base, "--out-dir", str(tmp / "run-3"), "--resume-from", str(partial), "--top-k", "5"])
        assert len(env["calls"]) > calls_before  # the flag names the old breadth: the resume goes on


@pytest.mark.parametrize(("owner", "parameter"), [
    (ArmsRunConfig, "top_k"), (create_treatment, "top_k"), (create_treatments, "top_k"),
    (DocTreatment, "top_k"), (MCPAgentTreatment, "max_results"), (DocQueryTool, "max_results"),
])
def test_a_caller_that_omits_the_breadth_below_the_commands_does_not_get_5_back(owner, parameter):
    assert inspect.signature(owner).parameters[parameter].default == DEFAULT_RETRIEVAL_TOP_K


def test_a_doc_query_tool_built_without_keep_hands_the_model_3_docs():
    class _Client:
        def get_library_docs(self, **_):
            return [{"content": f"doc{i}"} for i in range(6)]

    tool = DocQueryTool(_Client(), "lib")
    assert tool.keep == 3
    assert tool.call("q") == "doc0\n\n---\n\ndoc1\n\n---\n\ndoc2"


class _Stop(Exception):
    pass


@pytest.mark.parametrize(("flags", "config", "expected"), [
    ((), None, 3), (("--top-k", "5"), None, 5), ((), "retrieval:\n  top_k: 4\n", 4),
])
def test_evaluate_and_benchmark_take_the_same_breadth(monkeypatch, tmp_path, flags, config, expected):
    from types import SimpleNamespace

    from dokimi.commands.benchmark import _resolved_benchmark_plan

    _write_config(monkeypatch, tmp_path, config)
    seen: list[int] = []

    def pipeline(settings):
        seen.append(settings.top_k)
        raise _Stop

    monkeypatch.setattr("dokimi.orchestrator.EvaluationPipeline", pipeline)
    args = parse_args(["evaluate", "--product", "P", "--description", "d", "--out-dir", str(tmp_path / "o"),
                       "--name", "ev", *flags])
    with pytest.raises(_Stop):
        args.func(args)
    assert seen == [expected]
    if not flags:  # benchmark takes no --top-k
        entry = SimpleNamespace(key="k", name="n", description="d", repo=None, doc_sources=["context7"])
        ns = SimpleNamespace(provider="openai", model="m", judge_provider="openai", judge_model="j")
        assert _resolved_benchmark_plan(entry, ns)["retrieval"] == f"semantic-only, top_k={expected}"
