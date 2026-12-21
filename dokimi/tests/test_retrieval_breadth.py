# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An arms file records the retrieval breadth of its run, and the compare commands say when two differ (#1999).

``arms.v1.json`` names an optional ``retrieval`` object (``top_k``, ``rerank_threshold``, ``retrieval_tokens``):
the docs the run's doc and MCP arms asked the doc source for. The default of that breadth moved from 5 to 3, so
two files made without ``--top-k`` on either side of it look alike and are not comparable.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import dokimi.eval.arm_runner as arm_runner_mod
from dokimi import cli
from dokimi.artifacts import load_artifact, validate_artifact
from dokimi.eval import reranker as reranker_mod
from dokimi.eval.plugin_delta import compare_plugin_runs
from dokimi.orchestrator import pipeline as pipeline_mod
from dokimi.orchestrator.pipeline_settings import EvaluationSettings
from dokimi.records import breadth_notes
from dokimi.files import InputError
from dokimi.report.model_compare import check_run_consistency, replicate_key

OLD_ARMS = Path(__file__).parent / "fixtures" / "artifacts" / "arms.v1.json"
USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


@pytest.fixture
def docs(tmp_path, monkeypatch) -> Path:
    """A local doc source and two questions, answered by a fake model; cwd is ``tmp_path``."""
    monkeypatch.setattr(arm_runner_mod, "llm_call_with_usage", lambda *a, **kw: ("use parallel_for", USAGE))
    monkeypatch.setattr(reranker_mod, "SENTENCE_TRANSFORMERS_AVAILABLE", False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a.md").write_text("# oneTBB\nUse parallel_for for loops.\n", encoding="utf-8")
    (tmp_path / "q.json").write_text(json.dumps([{"id": f"q{i}", "question": f"How do I loop {i}?"} for i in range(2)]),
                                     encoding="utf-8")
    (tmp_path / "cells.json").write_text(json.dumps({"cells": [
        {"name": "c1", "model": "m", "provider": "openai", "harness": "arms-runner"}]}), encoding="utf-8")
    return tmp_path


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    cli.main()


def _arms_file(monkeypatch, tmp_path, *extra: str, arm: str = "baseline,docs:local:d") -> dict:
    out = tmp_path / "arms.json"
    _run(monkeypatch, "arms", "run", "--product", "onetbb", "--questions", "q.json", "--arm", arm,
         "--concurrency", "1", "--out", str(out), *extra)
    return load_artifact("arms", out)


@pytest.mark.parametrize(("flags", "top_k"), [(("--top-k", "5"), 5), ((), 3)])
def test_arms_run_records_the_breadth_it_asked_the_doc_source_for(docs, monkeypatch, flags, top_k):
    """The flag, else the config's or the default (3): the file validates against arms.v1 and names the breadth."""
    data = _arms_file(monkeypatch, docs, *flags)

    assert data["retrieval"] == {"top_k": top_k, "rerank_threshold": 0.3}


def test_a_run_with_no_doc_arm_records_no_breadth(docs, monkeypatch):
    """Nothing was asked of a doc source: two such runs differ in no breadth, so no object names one."""
    assert "retrieval" not in _arms_file(monkeypatch, docs, "--top-k", "5", arm="baseline")


def test_an_agent_arm_records_its_top_k_but_no_rerank_threshold(docs, monkeypatch):
    """``agent:`` asks for ``top_k`` results; only ``docs:`` and ``mcp:`` rerank them."""
    from dokimi.eval.arms_run import ArmsRunConfig, retrieval_stamp

    config = ArmsRunConfig(product="p", top_k=4, rerank_threshold=0.5)
    assert retrieval_stamp(config, ["baseline", "agent:local:d"]) == {"top_k": 4}
    assert retrieval_stamp(config, ["docs:local:d+skill:x"]) == {"top_k": 4, "rerank_threshold": 0.5}
    assert retrieval_stamp(config, ["code-mode:docs:local:d"]) == {"top_k": 4, "rerank_threshold": 0.5}
    assert retrieval_stamp(config, ["baseline", "skill:x"]) is None


def test_matrix_run_records_the_breadth_in_every_cell(docs, monkeypatch):
    _run(monkeypatch, "arms", "matrix-run", "--product", "onetbb", "--questions", "q.json", "--arm",
         "baseline,docs:local:d", "--matrix-cells", "cells.json", "--concurrency", "1", "--top-k", "4",
         "--out-dir", "cells")
    assert load_artifact("arms", docs / "cells" / "cells" / "c1.json")["retrieval"] == {"top_k": 4, "rerank_threshold": 0.3}


def test_subjects_run_records_the_breadth_in_every_cell(docs, monkeypatch):
    (docs / "subject.toml").write_text(
        '[subject]\nid = "s"\nkind = "doc-source"\nref = "local:d"\n\n[suite]\nproducts = ["oneTBB"]\n'
        'questions = ["q.json"]\n\n[[matrix.cells]]\nid = "cell-a"\nmodel = "m"\nprovider = "openai"\n'
        'harness = "arms-runner"\nplugins = []\n', encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RUN_ID", "run-a")
    _run(monkeypatch, "subjects", "run", "subject.toml", "--top-k", "4")
    cell = load_artifact("arms", docs / "results" / "run-a" / "oneTBB" / "cells" / "cell-a.json")
    assert cell["retrieval"] == {"top_k": 4, "rerank_threshold": 0.3}


class _Docs:
    def resolve_library_id(self, product):
        return "lib/id"

    def get_library_docs(self, library_id, query, **kwargs):
        return [{"source": "docs/a.md", "content": f"About {query}: use parallel_for."}]


def test_the_pipelines_answers_and_eval_files_record_the_breadth(docs, monkeypatch):
    """``evaluate`` and ``benchmark`` answer through the arms runner: both files carry what its docs arm asked for."""
    monkeypatch.setattr(pipeline_mod, "create_doc_source_client", lambda source: _Docs())

    class Judge:
        model, provider = "j", "openai"

        def __init__(self, **kwargs):
            pass

        def score_answer(self, **kwargs):
            return {"aggregate": 60.0}

    monkeypatch.setattr("dokimi.eval.Judge", Judge)
    pipe = pipeline_mod.EvaluationPipeline(settings=EvaluationSettings(
        product="lib", output_dir=docs, description="d", model="m", provider="openai", top_k=4, max_tokens_per_question=900))
    questions = [{"id": "q1", "question": "How do I loop?"}]
    pipe._evaluate_answers(pipe._generate_answers(questions, concurrency=1))

    expected = {"top_k": 4, "rerank_threshold": 0.3, "retrieval_tokens": 900}
    assert json.loads(pipe.answers_path.read_text(encoding="utf-8"))["retrieval"] == expected
    assert json.loads(pipe.eval_path.read_text(encoding="utf-8"))["retrieval"] == expected


def _old(**changes) -> dict:
    """A file written before the object: the existing fixture, which the schema still accepts."""
    return {**json.loads(OLD_ARMS.read_text(encoding="utf-8")), "schema_version": "arms.v1", **changes}


def test_a_file_without_the_object_stays_valid_and_one_with_it_validates():
    validate_artifact("arms", _old())
    validate_artifact("arms", _old(retrieval={"top_k": 3, "rerank_threshold": 0.3, "retrieval_tokens": 900}))
    with pytest.raises(ValueError, match="top_k"):
        validate_artifact("arms", _old(retrieval={"top_k": 0}))


def test_model_compare_notes_a_file_that_does_not_record_its_breadth():
    """No refusal: the old file still compares, with a note that its breadth is not recorded."""
    old, new = _old(), _old(model="other", retrieval={"top_k": 3, "rerank_threshold": 0.3})
    notes = check_run_consistency([("old", old), ("new", new)], "regular", "docs")
    assert [n for n in notes if "retrieval breadth" in n] == [
        "[regular]: the retrieval breadth is not recorded in old (a file written before it was recorded, or a run "
        "with no doc arm), so it is not checked against the other run(s)."]
    assert check_run_consistency([("a", old), ("b", {**old, "model": "other"})], "regular", "docs") == []  # nothing to compare


def test_model_compare_warns_on_two_different_breadths_and_not_on_equal_ones():
    five = _old(retrieval={"top_k": 5, "rerank_threshold": 0.3})
    three = _old(model="other", retrieval={"top_k": 3, "rerank_threshold": 0.3})
    (note,) = check_run_consistency([("a", five), ("b", three)], "regular", "docs")
    assert note == ("[regular]: runs asked the doc source for different retrieval breadths "
                    "(a: top_k=5, rerank_threshold=0.3; b: top_k=3, rerank_threshold=0.3). "
                    "The breadth moves the scores, so they are not directly comparable.")
    assert check_run_consistency([("a", five), ("b", {**three, "retrieval": five["retrieval"]})], "regular", "docs") == []


def test_a_threshold_that_differs_is_a_different_breadth():
    a, b = {"retrieval": {"top_k": 3, "rerank_threshold": 0.3}}, {"retrieval": {"top_k": 3, "rerank_threshold": 0.5}}
    assert len(breadth_notes([("a", a), ("b", b)], "g")) == 1
    assert breadth_notes([("a", a), ("b", copy.deepcopy(a))], "g") == []


@pytest.mark.parametrize("value", [None, [], "3", {}, {"top_k": None}])
def test_a_retrieval_value_of_the_wrong_shape_reads_as_not_recorded(value):
    (note,) = breadth_notes([("a", {"retrieval": value}), ("b", {"retrieval": {"top_k": 3}})], "g")
    assert "not recorded in a " in note


@pytest.mark.parametrize("bad", [[], {"k": 1}, [3]])
def test_a_retrieval_field_of_the_wrong_type_reads_as_not_recorded_not_a_crash(bad):
    notes = breadth_notes([("a", {"retrieval": {"top_k": bad}}), ("b", {"retrieval": {"top_k": 3}})], "g")
    assert len(notes) == 1 and "not recorded in a " in notes[0]
    mixed = {"retrieval": {"top_k": bad, "rerank_threshold": 0.3}}
    assert breadth_notes([("a", mixed), ("b", {"retrieval": {"top_k": 3}})], "g") == []  # no field both name
    (note,) = breadth_notes([("a", mixed), ("b", {"retrieval": {"top_k": 3, "rerank_threshold": 0.5}})], "g")
    assert "a: rerank_threshold=0.3" in note


def test_a_field_only_one_stamp_names_is_not_a_different_breadth():
    """``agent`` alone records ``top_k``; a run with a ``docs`` arm adds ``rerank_threshold``: same ``top_k``, same breadth."""
    docs_run = {"retrieval": {"top_k": 3, "rerank_threshold": 0.3}}
    agent_run = {"retrieval": {"top_k": 3}}
    assert breadth_notes([("a", docs_run), ("b", agent_run)], "g") == []
    (note,) = breadth_notes([("a", docs_run), ("b", {"retrieval": {"top_k": 5}})], "g")
    assert "different retrieval breadths (a: top_k=3, rerank_threshold=0.3; b: top_k=5)" in note


def test_eval_score_pointwise_carries_the_retrieval_of_the_answers_it_judges(tmp_path, monkeypatch):
    """A re-judged file keeps the breadth its answers were made with, so it compares with an ``evaluate`` eval file."""
    from dokimi.eval.judge import Judge

    retrieval = {"top_k": 5, "rerank_threshold": 0.3, "retrieval_tokens": 900}
    answers = {**json.loads(OLD_ARMS.with_name("answers.v1.json").read_text(encoding="utf-8")), "retrieval": retrieval}
    monkeypatch.setattr(Judge, "evaluate_answers", lambda self, product, answers, output_path=None, concurrency=5: [])
    for source, expected in ((answers, retrieval), ({k: v for k, v in answers.items() if k != "retrieval"}, None)):
        (tmp_path / "a.json").write_text(json.dumps(source), encoding="utf-8")
        _run(monkeypatch, "eval", "score", "pointwise", "--product", "P", "--answers", str(tmp_path / "a.json"),
             "--out", str(tmp_path / "e.json"), "--judge", "amazon-bedrock/us.anthropic.x")
        written = json.loads((tmp_path / "e.json").read_text(encoding="utf-8"))
        assert written.get("retrieval") == expected


def test_plugin_delta_warns_and_does_not_refuse():
    control = _old(plugin_set="none", retrieval={"top_k": 5})
    plugin = _old(plugin_set="p", retrieval={"top_k": 3})
    warnings = compare_plugin_runs(control, plugin)["warnings"]
    assert warnings == ["[plugin delta]: runs asked the doc source for different retrieval breadths "
                        "(baseline: top_k=5; plugin: top_k=3). The breadth moves the scores, so they are not "
                        "directly comparable."]
    mixed = compare_plugin_runs(_old(plugin_set="none"), _old(plugin_set="p", retrieval={"top_k": 3}))["warnings"]
    assert mixed == ["[plugin delta]: the retrieval breadth is not recorded in baseline (a file written before "
                     "it was recorded, or a run with no doc arm), so it is not checked against the other run(s)."]
    assert compare_plugin_runs(_old(plugin_set="none"), _old(plugin_set="p"))["warnings"] == []


_FIVE = {"top_k": 5, "rerank_threshold": 0.3}


@pytest.mark.parametrize(("first", "second"), [
    pytest.param(_FIVE, {"top_k": 3, "rerank_threshold": 0.3}, id="two-breadths"),
    pytest.param(_FIVE, {"top_k": 5, "rerank_threshold": 0.5}, id="same-top_k-other-threshold"),
    pytest.param(_FIVE, None, id="one-names-none"),
    pytest.param(None, _FIVE, id="other-names-none"),
])
def test_files_that_differ_only_in_the_retrieval_breadth_are_two_configurations_and_never_pooled(first, second):
    a, b = ({**_old(), **({} if r is None else {"retrieval": r})} for r in (first, second))
    assert replicate_key(a) != replicate_key(b)
    for pool in (False, True):
        notes = check_run_consistency([("a", a), ("b", b)], "regular", "docs", pool_replicates=pool)
        assert len(notes) == 1 and "retrieval breadth" in notes[0]  # warned about, not refused as replicates


@pytest.mark.parametrize("retrieval", [None, _FIVE])
def test_files_with_the_same_breadth_or_none_still_are_replicates(retrieval):
    a = b = {**_old(), **({} if retrieval is None else {"retrieval": retrieval})}
    with pytest.raises(InputError, match="1 configuration.s. appear more than once"):
        check_run_consistency([("a", a), ("b", b)], "regular", "docs")
    assert check_run_consistency([("a", a), ("b", b)], "regular", "docs", pool_replicates=True) == []


@pytest.mark.parametrize("value", [None, [], "3", {}, {"top_k": []}, {"top_k": None}])
def test_a_retrieval_of_the_wrong_shape_keys_as_a_file_that_names_none(value):
    assert replicate_key({**_old(), "retrieval": value}) == replicate_key(_old())


def test_the_order_of_the_breadth_fields_does_not_make_two_configurations():
    flipped = {"rerank_threshold": 0.3, "top_k": 5}
    assert replicate_key(_old(retrieval=_FIVE)) == replicate_key(_old(retrieval=flipped))
