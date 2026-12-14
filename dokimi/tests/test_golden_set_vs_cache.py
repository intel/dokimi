# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A golden set under the questions root against the question set cached in the output directory (#687)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.files import InputError
from dokimi.orchestrator.pipeline import EvaluationPipeline, compute_question_set_hash
from dokimi.orchestrator.pipeline_settings import EvaluationSettings

GOLDEN = [{"id": "g1", "question": "Golden 1?"}, {"id": "g2", "question": "Golden 2?"}]


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def answered(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The ids each run answers; every model step is stubbed, and generating questions or personas fails."""
    calls: list[list[str]] = []

    def no_generation(self, *args):
        raise AssertionError("a pinned run generates nothing")

    def generate_answers(self, questions, concurrency=5, question_set_hash=None):
        calls.append([q["id"] for q in questions])
        return []

    monkeypatch.setattr(EvaluationPipeline, "_discover_personas", no_generation)
    monkeypatch.setattr(EvaluationPipeline, "_generate_questions", no_generation)
    monkeypatch.setattr(EvaluationPipeline, "_generate_answers", generate_answers)
    monkeypatch.setattr(EvaluationPipeline, "_evaluate_answers", lambda self, a, concurrency=5, question_set_hash=None: [])
    monkeypatch.setattr(EvaluationPipeline, "_generate_report", lambda self, e, q: "report")
    return calls


def _run(tmp_path: Path, force_regen: bool = False) -> EvaluationPipeline:
    pipeline = EvaluationPipeline(settings=EvaluationSettings(
        product="DemoProduct",
        product_key="demo",
        output_dir=tmp_path / "out",
        description="A demo product",
        questions_root=tmp_path / "questions",
        force_regen=force_regen,
    ))
    pipeline.run(concurrency=1)
    return pipeline


@pytest.mark.outcome("pinned-questions-root", "cjm-question-cache")
def test_cache_that_differs_from_the_golden_set_is_refused_until_force(tmp_path, answered):
    """A stale cache is not answered in the golden set's place: the run refuses before any answer, naming both
    sets and --force; with --force the golden set is answered and becomes the cache."""
    golden = tmp_path / "questions" / "demo_golden.json"
    cache = tmp_path / "out" / "questions" / "demo.json"
    _write_json(golden, GOLDEN)
    stale = [{"id": "old", "question": "Cached?"}]
    _write_json(cache, {"questions": stale})

    with pytest.raises(InputError) as refused:
        _run(tmp_path)

    message = str(refused.value)
    assert str(cache) in message and str(golden) in message
    assert f"n=1, hash={compute_question_set_hash(stale)}" in message
    assert f"n=2, hash={compute_question_set_hash(GOLDEN)}" in message
    assert "benchmark run or batch: --force" in message and "evaluate: use a fresh output directory" in message
    assert answered == []
    assert json.loads(cache.read_text(encoding="utf-8")) == {"questions": stale}  # a refused run writes nothing

    _run(tmp_path, force_regen=True)
    assert answered == [["g1", "g2"]]
    _run(tmp_path)  # the cache --force wrote is the golden set: reused, not refused
    assert answered == [["g1", "g2"], ["g1", "g2"]]


@pytest.mark.outcome("pinned-questions-root", "cjm-question-cache")
def test_cache_of_the_golden_records_with_the_run_labels_is_reused(tmp_path, answered):
    """The labels a run adds on reading (source_type, persona_id) do not make a cache stale: it is answered, in its
    own order."""
    _write_json(tmp_path / "questions" / "demo_golden.json", GOLDEN)
    cached = [{**q, "source_type": "manual", "persona_id": "manual"} for q in reversed(GOLDEN)]
    _write_json(tmp_path / "out" / "questions" / "demo.json", {"questions": cached})

    _run(tmp_path)

    assert answered == [["g2", "g1"]]


@pytest.mark.outcome("pinned-questions-root", "cjm-question-cache")
def test_golden_reference_corrected_after_the_cache_was_written_is_refused(tmp_path, answered):
    """A rerun reuses the cache the golden run wrote, every v2 field included; once the golden set's reference and
    outcome are corrected, the cache (same ids and texts, same question_set_hash) is refused, naming the record."""
    golden = tmp_path / "questions" / "demo_golden.json"
    record = {"id": "g1", "question": "A?", "ground_truth_chunk": "old", "difficulty": "hard",
              "metadata": {"topic": "loops"}}
    _write_json(golden, {"schema_version": "questions.v2", "questions": [record]})
    _run(tmp_path)
    _run(tmp_path)
    assert answered == [["g1"], ["g1"]]

    _write_json(golden, {"schema_version": "questions.v2",
                         "questions": [{**record, "ground_truth_chunk": "new", "expected_outcome": "ask"}]})
    with pytest.raises(InputError, match="records that differ: 'g1'"):
        _run(tmp_path)

    assert answered == [["g1"], ["g1"]]


@pytest.mark.parametrize("cached", [
    [{"id": "g1", "question": "Golden 1?"}],  # a question short
    [*GOLDEN, {"id": "q_001", "question": "Generated?"}],  # one more
    [{"id": "g1", "question": "Golden 1, edited?"}, GOLDEN[1]],  # same ids, a text edited since
    [{**GOLDEN[0], "ground_truth_chunk": "Old reference."}, GOLDEN[1]],  # same ids and texts, a reference since dropped
])
def test_every_kind_of_stale_cache_is_refused(tmp_path, answered, cached):
    _write_json(tmp_path / "questions" / "demo_golden.json", GOLDEN)
    _write_json(tmp_path / "out" / "questions" / "demo.json", {"questions": cached})

    with pytest.raises(InputError, match="differs from the golden set"):
        _run(tmp_path)

    assert answered == []


@pytest.mark.outcome("pinned-questions-root")
@pytest.mark.parametrize("content", [b'{"questions": [', b'["just a string"]', b'\xff\xfe not utf-8'])
def test_unreadable_golden_set_is_refused_even_with_a_cache(tmp_path, answered, content):
    """The cache cannot be checked against a golden set that cannot be read, so the run does not fall back to it
    (as a run without a cache does not)."""
    golden = tmp_path / "questions" / "demo_golden.json"
    golden.parent.mkdir(parents=True)
    golden.write_bytes(content)
    _write_json(tmp_path / "out" / "questions" / "demo.json", {"questions": GOLDEN})

    with pytest.raises(InputError, match="the golden set") as refused:
        _run(tmp_path)

    assert str(golden) in str(refused.value) and "differs" not in str(refused.value)
    assert answered == []


def test_questions_file_merged_into_the_cache_is_not_checked_against_it(tmp_path, answered):
    """``--questions`` is merged into generated questions, so the cache is a superset of it, not equal: no refusal."""
    golden = tmp_path / "questions" / "demo_golden.json"
    _write_json(golden, GOLDEN)
    _write_json(tmp_path / "out" / "personas" / "demo.json", {"personas": []})
    _write_json(tmp_path / "out" / "questions" / "demo.json", {"questions": [*GOLDEN, {"id": "x", "question": "X?"}]})

    EvaluationPipeline(settings=EvaluationSettings(
        product="DemoProduct", product_key="demo", output_dir=tmp_path / "out",
        description="A demo product", custom_questions_path=golden,
    )).run(concurrency=1)

    assert answered == [["g1", "g2", "x"]]


def test_empty_golden_set_with_a_cache_is_refused_as_empty(tmp_path, answered):
    """The refusal a run without a cache gives, not "differs" and a --force that would end in it."""
    golden = tmp_path / "questions" / "demo_golden.json"
    _write_json(golden, [])
    _write_json(tmp_path / "out" / "questions" / "demo.json", {"questions": GOLDEN})

    with pytest.raises(InputError, match="Golden set is empty") as refused:
        _run(tmp_path)

    assert str(golden) in str(refused.value) and "--force" not in str(refused.value)
    assert answered == []


def test_cache_with_the_golden_fields_in_another_order_is_reused(tmp_path, answered):
    """A golden file rewritten with its keys in another order is the same set: the cache written before is reused."""
    _write_json(tmp_path / "questions" / "demo_golden.json",
                [{"ground_truth_chunk": "Ref.", "question": "Golden 1?", "id": "g1"}])
    _write_json(tmp_path / "out" / "questions" / "demo.json",
                {"questions": [{"id": "g1", "question": "Golden 1?", "ground_truth_chunk": "Ref."}]})

    _run(tmp_path)

    assert answered == [["g1"]]


@pytest.mark.parametrize(("cached", "detail"), [
    ([{"id": "g1", "question": "Edited?"}, GOLDEN[1], {"id": "x", "question": "X?"}], "); records that differ: 'g1'\n"),
    ([{"id": "x", "question": "X?"}], ")\n("),  # no id in common: nothing to name
])
def test_refusal_names_only_the_records_that_changed(tmp_path, answered, cached, detail):
    """The refusal names the ids found in both sets with other content, not the ones only one set has."""
    _write_json(tmp_path / "questions" / "demo_golden.json", GOLDEN)
    _write_json(tmp_path / "out" / "questions" / "demo.json", {"questions": cached})

    with pytest.raises(InputError) as refused:
        _run(tmp_path)

    assert f"hash={compute_question_set_hash(GOLDEN)}{detail}" in str(refused.value)
