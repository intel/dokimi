# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Command-level tests for fixed question-set benchmark runs."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.commands import benchmark
from dokimi.orchestrator.pipeline import EvaluationPipeline
from dokimi.orchestrator.pipeline_settings import EvaluationSettings
from dokimi.registry import ProductEntry
from tests.cli_refusal import refusal


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch):
    """#967: `benchmark run|batch` refuse a missing key, so these tests hold one."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")


class _Registry:
    def get(self, key: str) -> ProductEntry:
        assert key == "onetbb"
        return ProductEntry(
            key="onetbb",
            name="oneTBB",
            description="Threading Building Blocks",
            doc_sources=["local:docs"],
        )


@pytest.mark.outcome("pinned-questions-reuse")
def test_multi_run_reuses_first_run_questions(monkeypatch, tmp_path, capsys):
    calls: list[dict[str, object]] = []

    def fake_run_single_library(entry, **kwargs):
        calls.append(kwargs)
        return {
            "library": entry.key,
            "name": entry.name,
            "status": "ok",
            "result": {
                "steps": {
                    "evaluation": {
                        "summary": {"with_avg": 80.0},
                    }
                }
            },
        }

    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(benchmark, "_run_single_library", fake_run_single_library)

    output_dir = tmp_path / "onetbb_eval"
    args = argparse.Namespace(
        library="onetbb",
        output_dir=str(output_dir),
        model="gpt-6.1-sol",
        provider="openai",
        judge_model="gpt-4o",
        judge_provider="openai",
        doc_source=None,
        max_tokens=4000,
        force_regen=True,
        concurrency=2,
        questions_from=None,
        multi_run=3,
    )

    benchmark.cmd_benchmark_run(args)

    assert [call["output_dir"] for call in calls] == [
        f"{output_dir}_run1",
        f"{output_dir}_run2",
        f"{output_dir}_run3",
    ]
    assert [call["questions_from"] for call in calls] == [
        None,
        f"{output_dir}_run1",
        f"{output_dir}_run1",
    ]
    assert [call["force_regen"] for call in calls] == [True, False, False]

    captured = capsys.readouterr()
    assert "Multi-run summary (3 runs)" in captured.out


def test_batch_uses_per_target_subdirs_for_custom_output(monkeypatch, tmp_path):
    calls: list[dict[str, object]] = []

    def fake_run_single_library(entry, **kwargs):
        calls.append({"entry": entry.key, **kwargs})
        return {"library": entry.key, "name": entry.name, "status": "ok", "result": {}}

    class Registry:
        def get(self, key: str) -> ProductEntry:
            return ProductEntry(key=key, name=key, description=key, doc_sources=[])

    monkeypatch.setattr(benchmark, "load_registry", lambda args: Registry())
    monkeypatch.setattr(benchmark, "_run_single_library", fake_run_single_library)

    output_dir = tmp_path / "benchmarks"
    args = argparse.Namespace(
        libraries="onetbb,onedal",
        all_libraries=False,
        output_dir=str(output_dir),
        model="gpt-6.1-sol",
        provider="openai",
        judge_model="gpt-4o",
        judge_provider="openai",
        doc_source=None,
        max_tokens=4000,
        force_regen=False,
        concurrency=2,
        fail_fast=False,
    )

    benchmark.cmd_benchmark_batch(args)

    assert [call["output_dir"] for call in calls] == [
        str(output_dir / "onetbb_final"),
        str(output_dir / "onedal_final"),
    ]


def test_questions_root_is_forwarded_to_every_run(monkeypatch, tmp_path):
    calls: list[dict[str, object]] = []

    def fake_run_single_library(entry, **kwargs):
        calls.append(kwargs)
        return {"library": entry.key, "name": entry.name, "status": "ok", "result": {}}

    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(benchmark, "_run_single_library", fake_run_single_library)

    questions_root = tmp_path / "content-repo" / "questions"
    questions_root.mkdir(parents=True)
    args = build_parser().parse_args([
        "benchmark", "run", "--library", "onetbb",
        "--out-dir", str(tmp_path / "out"),
        "--questions-root", str(questions_root),
    ])
    assert args.questions_root == str(questions_root)

    benchmark.cmd_benchmark_run(args)
    assert [call["questions_root"] for call in calls] == [str(questions_root)]


def test_questions_root_reaches_the_pipeline(monkeypatch, tmp_path):
    """--questions-root ends up as EvaluationSettings(questions_root=...)."""
    seen: dict[str, object] = {}

    class FakePipeline:
        def __init__(self, settings):
            seen.update(vars(settings))

        def run(self, concurrency=5):
            return {}

    monkeypatch.setattr(
        "dokimi.orchestrator.EvaluationPipeline", FakePipeline
    )
    questions_root = tmp_path / "questions"
    questions_root.mkdir()

    benchmark._run_single_library(
        _Registry().get("onetbb"),
        output_dir=str(tmp_path / "out"),
        model="m",
        provider="openai",
        judge_model="j",
        questions_root=str(questions_root),
    )

    assert seen["questions_root"] == questions_root


def test_preflight_reports_the_questions_root(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(
        "dokimi.mcp.factory.create_doc_source_client",
        lambda doc_source: object(),
    )
    questions_root = tmp_path / "questions"
    questions_root.mkdir()
    (questions_root / "onetbb_golden.json").write_text(
        json.dumps({"questions": [{"id": "g1", "question": "How?"}]}), encoding="utf-8"
    )

    args = build_parser().parse_args([
        "benchmark", "preflight", "--library", "onetbb",
        "--doc-source", "local:docs",
        "--out-dir", str(tmp_path / "out"),
        "--questions-root", str(questions_root),
        "--model", "openai/gpt-6.1-sol", "--judge", "openai/gpt-5.5",
    ])
    args.func(args)

    out = capsys.readouterr().out
    assert f"questions_root: {questions_root}" in out
    assert "golden questions:" in out and "(1 items)" in out


@pytest.mark.outcome("pinned-questions-preflight")
def test_preflight_validates_questions_from(monkeypatch, tmp_path, capsys):
    questions_dir = tmp_path / "source" / "questions"
    questions_dir.mkdir(parents=True)
    (questions_dir / "onetbb.json").write_text(
        json.dumps([{"id": "q1", "question": "How?"}]), encoding="utf-8"
    )

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(
        "dokimi.mcp.factory.create_doc_source_client",
        lambda doc_source: object(),
    )

    args = argparse.Namespace(
        library="onetbb",
        doc_source="local:docs",
        output_dir=str(tmp_path / "out"),
        model="gpt-6.1-sol",
        provider="openai",
        judge_model="gpt-4o",
        judge_provider="openai",
        registry=None,
        max_tokens=4000,
        concurrency=2,
        questions_from=str(tmp_path / "source"),
    )

    benchmark.cmd_benchmark_preflight(args)

    assert "questions:" in capsys.readouterr().out


def _preflight(monkeypatch, tmp_path, *extra, env=("OPENAI_API_KEY",)):
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for key in env:
        monkeypatch.setenv(key, "test")
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(
        "dokimi.mcp.factory.create_doc_source_client",
        lambda doc_source: object(),
    )
    args = build_parser().parse_args([
        "benchmark", "preflight", "--library", "onetbb",
        "--doc-source", "local:docs",
        "--model", "openai/gpt-6.1-sol", "--judge", "openai/gpt-5.5",
        *extra,
    ])
    if "--out-dir" not in extra:
        args.output_dir = str(tmp_path / "out")
    args.func(args)


def _bad_questions_from(tmp_path):
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "onetbb.json").write_text(json.dumps({"a": 1}), encoding="utf-8")
    return ["--questions-from", str(tmp_path / "bad" / "onetbb.json")]


def _empty_root(tmp_path):
    (tmp_path / "questions").mkdir()
    return ["--questions-root", str(tmp_path / "questions")]


def _root_with_invalid_golden(tmp_path):
    (tmp_path / "questions").mkdir()
    (tmp_path / "questions" / "onetbb_golden.json").write_text(json.dumps({"a": 1}), encoding="utf-8")
    return ["--questions-root", str(tmp_path / "questions")]


def _root_with_empty_golden(tmp_path):
    (tmp_path / "questions").mkdir()
    (tmp_path / "questions" / "onetbb_golden.json").write_text(json.dumps({"questions": []}), encoding="utf-8")
    return ["--questions-root", str(tmp_path / "questions")]


def _root_with_bare_strings_golden(tmp_path):
    (tmp_path / "questions").mkdir()
    (tmp_path / "questions" / "onetbb_golden.json").write_text(json.dumps(["a", "b"]), encoding="utf-8")
    return ["--questions-root", str(tmp_path / "questions")]


def _root_with_null_items_golden(tmp_path):
    (tmp_path / "questions").mkdir()
    (tmp_path / "questions" / "onetbb_golden.json").write_text(json.dumps([None, 3]), encoding="utf-8")
    return ["--questions-root", str(tmp_path / "questions")]


def _root_with_mixed_dict_string_golden(tmp_path):
    (tmp_path / "questions").mkdir()
    (tmp_path / "questions" / "onetbb_golden.json").write_text(json.dumps([{"id": "a"}, "b"]), encoding="utf-8")
    return ["--questions-root", str(tmp_path / "questions")]


def _root_with_a_stale_cache(tmp_path, cached='[{"id": "old", "question": "Cached?"}]'):
    (tmp_path / "questions").mkdir()
    (tmp_path / "questions" / "onetbb_golden.json").write_text(json.dumps([{"id": "g1", "question": "How?"}]),
                                                               encoding="utf-8")
    (tmp_path / "out" / "questions").mkdir(parents=True)
    (tmp_path / "out" / "questions" / "onetbb.json").write_text(cached, encoding="utf-8")
    return ["--questions-root", str(tmp_path / "questions")]


@pytest.mark.outcome("pinned-questions-preflight")
@pytest.mark.parametrize(
    "preflight_args, env, message",
    [
        (lambda p: [], (), "missing OPENAI_API_KEY"),
        (lambda p: ["--questions-from", str(p / "nowhere")], ("OPENAI_API_KEY",), "questions source not found"),
        (_bad_questions_from, ("OPENAI_API_KEY",), "questions source invalid"),
        (lambda p: ["--questions-root", str(p / "nowhere")], ("OPENAI_API_KEY",), "questions root not found"),
        (_empty_root, ("OPENAI_API_KEY",), "questions root has no golden set"),
        (_root_with_invalid_golden, ("OPENAI_API_KEY",), "golden set invalid"),
        (_root_with_empty_golden, ("OPENAI_API_KEY",), "golden set is empty"),
        (_root_with_bare_strings_golden, ("OPENAI_API_KEY",), "golden set invalid"),
        (_root_with_null_items_golden, ("OPENAI_API_KEY",), "golden set invalid"),
        (_root_with_mixed_dict_string_golden, ("OPENAI_API_KEY",), "golden set invalid"),
        (_root_with_a_stale_cache, ("OPENAI_API_KEY",), "differs from the golden set"),
        (lambda p: _root_with_a_stale_cache(p, "{"), ("OPENAI_API_KEY",), "cached question set invalid"),
    ],
    ids=[
        "no-key", "questions-from-missing", "questions-from-invalid",
        "root-missing", "root-without-golden", "root-golden-invalid", "root-golden-empty",
        "root-golden-strings", "root-golden-nulls", "root-golden-mixed", "root-stale-cache", "root-bad-cache",
    ],
)
def test_preflight_fails_before_any_call(monkeypatch, tmp_path, capsys, preflight_args, env, message):
    with refusal() as exc:
        _preflight(monkeypatch, tmp_path, *preflight_args(tmp_path), env=env)

    # A missing credential or a missing/invalid question set or output dir is an input refusal
    # (2), the same as `benchmark run`. Only a failed check that is not an input stays 1.
    assert exc.code == 2
    captured = capsys.readouterr()
    assert message in captured.err
    assert "Preflight OK" not in captured.out


@pytest.mark.outcome("pinned-questions-preflight")
def test_preflight_passes_a_cache_that_is_the_golden_set(monkeypatch, tmp_path, capsys):
    """The run reuses such a cache (#687), so preflight does not refuse it."""
    _preflight(monkeypatch, tmp_path, *_root_with_a_stale_cache(
        tmp_path, json.dumps({"questions": [{"id": "g1", "question": "How?", "source_type": "manual"}]})))

    assert "Preflight OK" in capsys.readouterr().out


def _preflight_with_doc_source(monkeypatch, tmp_path, *extra, error=None, credential=True):
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    if credential:
        monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    # By default a failure of the check itself (the source cannot be reached), not a bad --doc-source value.
    failure = error or RuntimeError("doc source unreachable")

    def broken_client(doc_source):
        raise failure

    monkeypatch.setattr("dokimi.mcp.factory.create_doc_source_client", broken_client)
    args = build_parser().parse_args([
        "benchmark", "preflight", "--library", "onetbb",
        "--doc-source", "local:docs",
        "--model", "openai/gpt-6.1-sol", "--judge", "openai/gpt-5.5",
        "--out-dir", str(tmp_path / "out"), *extra,
    ])
    args.func(args)


@pytest.mark.outcome("pinned-questions-preflight")
def test_preflight_check_failure_alone_stays_1(monkeypatch, tmp_path, capsys):
    # Guard: a doc source that does not resolve is a failed check, not an input refusal.
    with refusal() as exc:
        _preflight_with_doc_source(monkeypatch, tmp_path)
    assert exc.code == 1
    assert "doc source check failed" in capsys.readouterr().err


@pytest.mark.outcome("pinned-questions-preflight")
def test_preflight_doc_source_value_rejected_by_the_factory_is_a_refusal(monkeypatch, tmp_path, capsys):
    # The factory's ValueError says the --doc-source value is bad: exit 2, not a failed check.
    with refusal() as exc:
        _preflight_with_doc_source(monkeypatch, tmp_path, error=ValueError("no such format"))
    assert exc.code == 2
    err = capsys.readouterr().err
    assert "doc source invalid: local:docs (no such format)" in err
    assert "doc source check failed" not in err


@pytest.mark.outcome("pinned-questions-preflight")
def test_preflight_missing_credential_wins_over_a_check_failure(monkeypatch, tmp_path, capsys):
    with refusal() as exc:
        _preflight_with_doc_source(monkeypatch, tmp_path, credential=False)
    assert exc.code == 2
    err = capsys.readouterr().err
    assert "missing OPENAI_API_KEY" in err and "doc source check failed" in err


@pytest.mark.outcome("pinned-questions-preflight")
def test_preflight_input_error_wins_over_a_check_failure(monkeypatch, tmp_path, capsys):
    # A refused input (here an unwritable output dir) is a usage error (2), and the doc source is not built then:
    # its cache directory would be left behind (#2019), so its failed check is not listed beside the refusal.
    blocker = tmp_path / "file"
    blocker.write_text("not a directory", encoding="utf-8")
    with refusal() as exc:
        _preflight_with_doc_source(monkeypatch, tmp_path, "--out-dir", str(blocker / "out"))
    assert exc.code == 2
    err = capsys.readouterr().err
    assert "output dir not writable" in err and "doc source check failed" not in err


@pytest.mark.outcome("pinned-questions-preflight")
def test_preflight_questions_from_skips_root_check(monkeypatch, tmp_path, capsys):
    """When --questions-from is set, preflight does not require a golden set in the root."""
    questions_dir = tmp_path / "source" / "questions"
    questions_dir.mkdir(parents=True)
    (questions_dir / "onetbb.json").write_text(
        json.dumps([{"id": "q1", "question": "How?"}]), encoding="utf-8"
    )

    empty_root = tmp_path / "empty_questions"
    empty_root.mkdir()

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(
        "dokimi.mcp.factory.create_doc_source_client",
        lambda doc_source: object(),
    )

    args = build_parser().parse_args([
        "benchmark", "preflight", "--library", "onetbb",
        "--doc-source", "local:docs",
        "--out-dir", str(tmp_path / "out"),
        "--questions-from", str(questions_dir / "onetbb.json"),
        "--questions-root", str(empty_root),
        "--model", "openai/gpt-6.1-sol", "--judge", "openai/gpt-5.5",
    ])
    args.func(args)

    assert "Preflight OK" in capsys.readouterr().out


def test_preflight_rejects_an_unwritable_output_dir(monkeypatch, tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory", encoding="utf-8")

    with refusal() as exc:
        _preflight(monkeypatch, tmp_path, "--out-dir", str(blocker / "out"))

    assert exc.code == 2  # unwritable output is an input refusal (docs/quickstart.md)
    assert "output dir not writable" in capsys.readouterr().err


@pytest.mark.parametrize(
    "make_source, message",
    [
        (lambda p: p / "nowhere", "questions source not found"),
        (lambda p: p / "bad.json", "questions source invalid"),
        (lambda p: p / "adir", "questions source invalid"),
    ],
    ids=["missing", "invalid", "directory"],
)
@pytest.mark.parametrize("multi_run", [1, 3])
def test_run_rejects_an_unusable_questions_from_before_any_call(
    monkeypatch, tmp_path, capsys, make_source, message, multi_run
):
    """benchmark run exits 1 with a message, not a traceback, and starts no pipeline."""
    calls: list[object] = []
    (tmp_path / "bad.json").write_text(json.dumps({"a": 1}), encoding="utf-8")
    (tmp_path / "adir" / "questions" / "onetbb.json").mkdir(parents=True)
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(benchmark, "_run_single_library", lambda *a, **k: calls.append(k))

    args = build_parser().parse_args([
        "benchmark", "run", "--library", "onetbb", "--reps", str(multi_run),
        "--out-dir", str(tmp_path / "out"),
        "--questions-from", str(make_source(tmp_path)),
    ])
    with refusal() as exc:
        benchmark.cmd_benchmark_run(args)

    assert exc.code == 2
    assert message in capsys.readouterr().err
    assert calls == []


@pytest.mark.outcome("pinned-questions-reuse")
def test_multi_run_forwards_questions_root_to_every_run(monkeypatch, tmp_path):
    """Every run in a multi-run forwards the same --questions-root."""
    calls: list[dict[str, object]] = []

    def fake_run_single_library(entry, **kwargs):
        calls.append(kwargs)
        return {
            "library": entry.key,
            "name": entry.name,
            "status": "ok",
            "result": {
                "steps": {
                    "evaluation": {
                        "summary": {"with_avg": 80.0},
                    }
                }
            },
        }

    questions_root = tmp_path / "content-repo" / "questions"
    questions_root.mkdir(parents=True)
    (questions_root / "onetbb_golden.json").write_text(
        json.dumps({"questions": [{"id": "g1", "question": "How?"}]}), encoding="utf-8"
    )

    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr(benchmark, "_run_single_library", fake_run_single_library)

    output_dir = tmp_path / "onetbb_eval"
    args = argparse.Namespace(
        library="onetbb",
        output_dir=str(output_dir),
        model="gpt-4o-mini",
        provider="openai",
        judge_model="gpt-4o",
        judge_provider="openai",
        doc_source=None,
        max_tokens=4000,
        force_regen=False,
        concurrency=2,
        questions_from=None,
        questions_root=str(questions_root),
        multi_run=3,
    )

    benchmark.cmd_benchmark_run(args)

    assert [call["questions_root"] for call in calls] == [
        str(questions_root),
        str(questions_root),
        str(questions_root),
    ]


def test_an_empty_questions_from_file_is_refused_as_an_input(tmp_path):
    source = tmp_path / "demo.json"
    source.write_text(json.dumps({"questions": []}), encoding="utf-8")

    _, records, problem = benchmark._check_questions_from(str(source), "demo")

    assert records == []
    assert problem is not None
    assert "empty" in problem


def test_preflight_rejects_an_existing_output_dir_that_takes_no_files(monkeypatch, tmp_path, capsys):
    """#1309: an existing read-only output dir passes mkdir but is still unwritable."""
    out = tmp_path / "out"
    out.mkdir()
    out.chmod(0o555)
    try:
        if os.access(out, os.W_OK):
            pytest.skip("the directory stays writable for this user")
        with refusal() as exc:
            _preflight(monkeypatch, tmp_path, "--out-dir", str(out))
        assert exc.code == 2
        assert "output dir not writable" in capsys.readouterr().err
    finally:
        out.chmod(0o755)


def test_preflight_writes_to_the_output_dir_and_leaves_no_scratch_file(monkeypatch, tmp_path, capsys):
    """#1309: the write check creates a file in the output directory and removes it."""
    import tempfile

    out = tmp_path / "out"
    out.mkdir()
    made: list[str] = []
    real = tempfile.TemporaryFile

    def spy(*args, **kwargs):
        made.append(str(kwargs.get("dir")))
        return real(*args, **kwargs)

    monkeypatch.setattr(tempfile, "TemporaryFile", spy)
    _preflight(monkeypatch, tmp_path, "--out-dir", str(out))
    assert made == [str(out)]
    assert list(out.iterdir()) == []


_USER_FLOW = Path(__file__).resolve().parent.parent / "docs" / "user-flow.md"


def _flow_section(n: int) -> str:
    match = re.search(rf"^## {n}\. .*?(?=^## \d+\. |\Z)", _USER_FLOW.read_text(encoding="utf-8"), re.S | re.M)
    assert match
    return match.group(0)


def test_user_flow_quotes_the_questions_root_placeholder():
    """#1309: an unquoted `--questions-root <path>` splits a path with a space."""
    assert not re.search(r"--questions-root\s+<", _USER_FLOW.read_text(encoding="utf-8"))


def test_user_flow_comparison_runs_have_distinct_out_dirs():
    """#1309: both comparison runs wrote to results/onetbb_final."""
    lines = [x for x in _flow_section(4).splitlines() if "--questions-from" in x and "benchmark run" in x]
    assert len(lines) == 2
    dirs = [re.search(r"--out-dir\s+(\S+)", x) for x in lines]
    assert all(dirs) and dirs[0].group(1) != dirs[1].group(1)


def test_user_flow_says_preflight_may_create_the_output_dir():
    """#1309: the writability check creates a missing output directory, even when preflight refuses."""
    assert "creates the directory" in _flow_section(2)


def test_user_flow_says_when_a_bare_run_reuses_questions():
    """#1309: a bare run reuses `questions/<target>.json` from the output directory."""
    assert "**reuses**" in _flow_section(3)


@pytest.mark.parametrize("force_regen, reused", [(False, True), (True, False)])
def test_bare_run_with_cached_questions_says_it_reuses_them(tmp_path, caplog, force_regen, reused):
    """#1309: a bare run loads `questions/<key>.json`, so it must not say it will generate them (`--force` does)."""
    out = tmp_path / "out"
    (out / "questions").mkdir(parents=True)
    (out / "questions" / "demo.json").write_text(json.dumps({"questions": [{"id": "old", "question": "Q?"}]}), encoding="utf-8")

    with caplog.at_level(logging.INFO):
        EvaluationPipeline(settings=EvaluationSettings(
            product="DemoProduct", product_key="demo", output_dir=out,
            description="A demo product", force_regen=force_regen,
        ))

    assert ("questions will be generated" not in caplog.text) is reused
    assert ("reusing the questions cached" in caplog.text) is reused
