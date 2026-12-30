# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""How the uncapped paid commands of #2387 are driven, and the model behind them.

``tests/test_lost_call_exit.py`` drives them to check the exit code, the line and the saved files;
``tests/exit_table_rows_uncapped.py`` makes its table rows from them. Every input and output is under the
directory given.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from dokimi import caching, cli, llm
from dokimi.eval import reranker
from dokimi.eval.checklist import ASK_COVERED
from dokimi.metrics.usage import UsageRecord

QUESTIONS = [{"id": f"q{i}", "question": f"How do I split loop {i} over threads?"} for i in (1, 2, 3)]
MODEL = "openai/answerer-m"
JUDGE = "openai/judge-m"
SCORES = json.dumps({"correctness": 70, "completeness": 70, "specificity": 70, "code_quality": 70,
                     "actionability": 70, "aggregate": 0})

Lost = Callable[[llm.Request], bool]


def reply_text(request: llm.Request) -> str:
    """The reply of each kind of call these commands make: a generation, a judge or an answer."""
    prompt = llm.prompt_text(request)
    if "questions now:" in prompt:
        topic = prompt.split("- Topic: ", 1)[1].split("\n", 1)[0]
        persona = prompt.split("- Persona: ", 1)[1].split(" (", 1)[0]
        return json.dumps([f"How does {persona} use {topic}?"])
    if "Reply with exactly one word: YES or NO" in prompt:
        return "YES" if ASK_COVERED in prompt else "NO"
    if "answerability" in prompt:
        return json.dumps({"relevance": 90, "answerability": 90, "specificity": 90, "aggregate": 90})
    if "actionability" in prompt:
        return SCORES
    return "Use parallel_for."


def isolate(monkeypatch, tmp: Path) -> None:
    """Runs and caches under ``tmp``, fake keys, no reranker model to load and no wait between retries."""
    monkeypatch.chdir(tmp)
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(tmp / "runs"))
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    monkeypatch.setattr(reranker, "SENTENCE_TRANSFORMERS_AVAILABLE", False)
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))


def _raw(reply: str, usage: UsageRecord) -> SimpleNamespace:
    """The provider's own response object, which the agent loop of an agentic arm reads."""
    message = SimpleNamespace(content=reply, tool_calls=None, role="assistant")
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage)


def drive(monkeypatch, capsys, argv: list[str], lost: Lost = lambda _request: False,
          text: Callable[[llm.Request], str] = reply_text) -> tuple[int, str, str]:
    """``cli.main`` with a model that raises for the requests ``lost`` picks: (exit code, stdout, stderr)."""
    def model(request: llm.Request) -> llm.Reply:
        if lost(request):
            raise RuntimeError("boom")
        usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.0,
                            model=request.model, provider=request.provider)
        reply = text(request)
        return llm.Reply(text=reply, usage=usage, finish_reason="stop", response=_raw(reply, usage))

    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    capsys.readouterr()
    code: Any = 0
    with llm.use_adapter(model):
        try:
            cli.main()
        except SystemExit as stop:
            code = stop.code
    said = capsys.readouterr()
    return code, said.out, said.err


def asks(*needles: str) -> Lost:
    """The requests whose prompt holds every one of ``needles``."""
    return lambda request: all(n in llm.prompt_text(request) for n in needles)


def one_answer(request: llm.Request) -> bool:
    """One answer call: the baseline arm's on the first question."""
    prompt = llm.prompt_text(request)
    return prompt.startswith("Answer the following") and "split loop 1 " in prompt


def every_call(_request: llm.Request) -> bool:
    return True


def _write(path: Path, payload: object) -> str:
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return str(path)


def _questions(tmp: Path) -> str:
    return _write(tmp / "q.json", QUESTIONS)


def _docs(tmp: Path) -> str:
    text = "# lib\n\nUse `parallel_for` to split a loop over threads. A `task_arena` sets the threads.\n"
    return "local:" + _write(tmp / "docs.md", text)


def _registry(tmp: Path, names: tuple[str, ...] = ("lib",)) -> str:
    docs = _docs(tmp)
    entries = "".join(f"  {name}:\n    name: {name.title()}\n    description: d\n    doc_sources: ['{docs}']\n"
                      for name in names)
    return _write(tmp / "products.yaml", f"products:\n{entries}")


def _golden_root(tmp: Path, names: tuple[str, ...] = ("lib",)) -> str:
    (tmp / "golden").mkdir(exist_ok=True)
    for name in names:
        _write(tmp / "golden" / f"{name}_golden.json", QUESTIONS)
    return str(tmp / "golden")


def answers_generate(tmp: Path) -> list[str]:
    return ["answers", "generate", "--product", "lib", "--questions", _questions(tmp), "--model", MODEL,
            "--doc-source", "none", "--concurrency", "1", "--out", str(tmp / "answers.json")]


def evaluate(tmp: Path) -> list[str]:
    return ["evaluate", "--product", "lib", "--description", "d", "--questions-root", _golden_root(tmp),
            "--model", MODEL, "--judge", JUDGE, "--doc-source", _docs(tmp), "--out-dir", str(tmp / "work")]


def benchmark_run(tmp: Path) -> list[str]:
    return ["benchmark", "run", "--library", "lib", "--registry", _registry(tmp), "--questions-from",
            _questions(tmp), "--model", MODEL, "--judge", JUDGE, "--concurrency", "1", "--out-dir", str(tmp / "work")]


def benchmark_batch(tmp: Path, names: tuple[str, ...] = ("lib",)) -> list[str]:
    return ["benchmark", "batch", "--libraries", ",".join(names), "--registry", _registry(tmp, names),
            "--questions-root", _golden_root(tmp, names), "--model", MODEL, "--judge", JUDGE,
            "--out-dir", str(tmp / "work")]


def _arm_specs(tmp: Path) -> str:
    return "baseline,profile:" + _write(tmp / "terse.md", "Be terse.\n")


def arms_run(tmp: Path) -> list[str]:
    return ["arms", "run", "--product", "lib", "--questions", _questions(tmp), "--arm", _arm_specs(tmp),
            "--model", MODEL, "--concurrency", "1", "--out-dir", str(tmp / "run")]


def judged(argv: list[str]) -> list[str]:
    return [*argv, "--judge", "--judge-model", "judge-m", "--judge-provider", "openai"]


def arms_matrix_run(tmp: Path, cells: tuple[str, ...] = ("c1",)) -> list[str]:
    matrix = {"cells": [{"name": name, "model": "answerer-m", "provider": "openai", "harness": "arms-runner"}
                        for name in cells]}
    return ["arms", "matrix-run", "--product", "lib", "--questions", _questions(tmp), "--arm", _arm_specs(tmp),
            "--model", MODEL, "--matrix-cells", _write(tmp / "cells.json", matrix), "--concurrency", "1",
            "--out-dir", str(tmp / "run")]


def subjects_run(tmp: Path) -> list[str]:
    docs = _docs(tmp).removeprefix("local:")
    subject = (f'[subject]\nid = "docs-subject"\nkind = "doc-source"\nref = {json.dumps("local:" + docs)}\n'
               f'[suite]\nproducts = ["lib"]\nquestions = [{json.dumps(_questions(tmp))}]\n'
               '[[matrix.cells]]\nid = "cell-a"\nmodel = "answerer-m"\nprovider = "openai"\n'
               'harness = "arms-runner"\nplugins = []\n')
    return ["subjects", "run", _write(tmp / "subject.toml", subject), "--concurrency", "1",
            "--out-dir", str(tmp / "run")]


def questions_generate(tmp: Path) -> list[str]:
    """Two personas by two topics: four generation calls."""
    personas = {"personas": [{"id": f"p{i}", "name": name, "description": "d", "skill_level": "advanced",
                              "concerns": ["speed"]} for i, name in enumerate(("Ada", "Bo"), 1)]}
    return ["eval", "questions", "generate", "--product", "lib", "--personas", _write(tmp / "personas.json", personas),
            "--topics", _write(tmp / "topics.json", ["parallel_for", "task_arena"]), "--model", MODEL,
            "--out", str(tmp / "generated.json")]


def score_reference(tmp: Path) -> list[str]:
    """Three answers, each with one judged check: three judge calls."""
    graded = [{**q, "grading": {"checks": [{"type": "judge", "criterion": "names parallel_for"}]}} for q in QUESTIONS]
    questions = {"schema_version": "questions.v2", "questions": graded}
    answers = {"answers": [{"question_id": q["id"], "question_text": q["question"],
                            "without_docs": {"answer": "Use parallel_for."}} for q in QUESTIONS]}
    return ["eval", "score", "reference", "--answers", _write(tmp / "scored-answers.json", answers), "--questions",
            _write(tmp / "graded.json", questions), "--judge", JUDGE, "--concurrency", "1",
            "--out", str(tmp / "reference.json")]


#: Each command by its leaf in the parser tree.
COMMANDS: dict[str, Callable[[Path], list[str]]] = {
    "arms run": arms_run,
    "arms matrix-run": arms_matrix_run,
    "subjects run": subjects_run,
    "answers generate": answers_generate,
    "evaluate": evaluate,
    "benchmark run": benchmark_run,
    "benchmark batch": benchmark_batch,
    "eval questions generate": questions_generate,
    "eval score reference": score_reference,
}
