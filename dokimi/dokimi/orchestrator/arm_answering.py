# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The pipeline's answering and judging, through ``ArmRunner`` (#228 step 4c).

``evaluate`` and ``benchmark run|batch`` answer each question in two arms, a baseline arm and a docs
arm, as ``arms run --arms baseline,docs`` does, and the same runner judges both answers. The answers
and the scores are an ``arms.v1`` run; :func:`dokimi.eval.arms_adapter.to_binary` turns it into the
``answers.v1`` and ``eval.v1`` files that the pipeline's readers take. Both files carry
:data:`~dokimi.defaults.ANSWERING_METHOD_VERSION`.

A run-wide error (a usage limit, a login) stops the run: the answers file keeps what was answered
and says so in its ``terminated`` block, and nothing is judged. While the run answers, the questions
done so far go to a *checkpoint* (``<answers stem>.partial.json``, #1004), which is dropped once the
answers file is saved.
"""

from __future__ import annotations

import copy
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol

from dokimi.artifacts import save_artifact
from dokimi.caching import is_empty_reply
from dokimi.defaults import ANSWERING_METHOD_VERSION
from dokimi.eval.arm_runner import ArmRunner
from dokimi.eval.arms_adapter import to_binary
from dokimi.eval.call_counts import Calls, answer_calls, judge_calls
from dokimi.llm import check_caller_provider
from dokimi.records import ASK, BASELINE, CONTEXT
from dokimi.treatments.arms import BaselineTreatment, DocTreatment
from dokimi.treatments.base import Treatment

#: The arm names, as ``arms run --arms baseline,docs`` names them. Not ``without_docs``/``with_docs``: an arms
#: record with those names would read as a binary one (``records.arm_names``). The adapter maps them to those.
BASELINE_ARM, DOCS_ARM = "baseline", "docs"


class Checkpoint(Protocol):
    """Where a run keeps its answered questions until its answers file is saved (``arms.pipeline_checkpoint``)."""

    def name(self) -> Path: ...

    def save(self, output: Dict[str, Any]) -> None: ...

    def drop(self) -> None: ...

    def note(self) -> str: ...


class PipelineArms:
    """The pipeline's two arms on one question set: answered, then judged, by one :class:`ArmRunner`."""

    def __init__(self, mcp_client, library_id: str, *, product: str, model: str, provider: str, top_k: int,
                 rerank_threshold: float, retrieval_tokens: int) -> None:
        """No *mcp_client* (``answers generate --doc-source none``): the baseline arm alone, a knowledge run."""
        check_caller_provider(provider)  # the answer calls go through llm_call_with_usage
        arms: List[Treatment] = [BaselineTreatment(BASELINE_ARM)]
        if mcp_client is not None:
            arms.append(DocTreatment(mcp_client, name=DOCS_ARM, top_k=top_k, rerank_threshold=rerank_threshold,
                                     retrieval_tokens=retrieval_tokens))
        self.product = product
        self.library_id = library_id  # the pipeline's (its registry and --context7-id), as before
        retrieval = None if mcp_client is None else {  # what the docs arm asked the doc source for (#1999)
            "top_k": top_k, "rerank_threshold": rerank_threshold, "retrieval_tokens": retrieval_tokens}
        self.runner = ArmRunner(arms, model=model, provider=provider, retrieval=retrieval)
        self.records: List[Dict[str, Any]] = []
        self.judged = Calls()  # the judge calls of eval_file, lost and kept

    @property
    def calls(self) -> Calls:
        """The answer calls, and the judge calls once judged, that were lost and kept."""
        return answer_calls(self.records) + self.judged

    def __len__(self) -> int:
        """The questions answered (all of them, unless a run-wide error stopped the run)."""
        return len(self.records)

    @property
    def stop_error(self) -> Optional[Exception]:
        return self.runner.stop_error

    def answer(self, questions: List[Dict[str, Any]], concurrency: int,
               checkpoint: Optional[Checkpoint] = None) -> List[Dict[str, Any]]:
        """Answer *questions* in both arms; *checkpoint* gets the run so far after each question."""
        save = None if checkpoint is None else (lambda done: checkpoint.save(self._partial(done)))
        self.records = self.runner.run(self.product, questions, library_id=self.library_id,
                                       concurrency=concurrency, on_record=save)
        return self.records

    def save_answers(self, questions: List[Dict[str, Any]], concurrency: int, path: Path, *,
                     checkpoint: Optional[Checkpoint] = None, debug_retrieval: bool = False,
                     question_set_hash: Optional[str] = None) -> Dict[str, Any]:
        """Answer *questions* and save the answers file at *path*, a stopped run's too; the ``answers.v1`` payload.

        Until the file is saved, *checkpoint* keeps the questions answered so far and a failure names it; it is
        dropped once the file is saved. Whether a run-wide error stopped the run is :attr:`stop_error`.
        """
        try:
            self.answer(questions, concurrency, checkpoint)
            output = self.answers_file(debug_retrieval)
            if question_set_hash:
                output["question_set_hash"] = question_set_hash
            save_artifact("answers", output, path)
        except BaseException:
            if checkpoint is not None and (note := checkpoint.note()):
                print(f"The run failed before its answers file was saved{note}", file=sys.stderr)
            raise
        if checkpoint is not None:  # the answers file holds the run now
            checkpoint.drop()
        return output

    def answers_file(self, debug_retrieval: bool = False) -> Dict[str, Any]:
        """The ``answers.v1`` payload of the answered run, with a ``terminated`` block when it stopped."""
        answers, _ = to_binary(self._output(copy.deepcopy(self.records)), source="the pipeline's arms run")
        if debug_retrieval:
            for rec in answers["answers"]:
                _add_retrieval_metadata(rec.get(CONTEXT))
        return answers

    def eval_file(self, judge, concurrency: int) -> Dict[str, Any]:
        """Judge both arms' answers with *judge*, printing each score as it comes; the ``eval.v1`` payload."""
        progress = _JudgeProgress(self.records)
        print(f"Evaluating {progress.total} answers with judge: {judge.provider}/{judge.model} "
              f"(concurrency={concurrency})", flush=True)
        evaluations = self.runner.judge(judge, self.product, self.records, baseline_arm=BASELINE_ARM,
                                        concurrency=concurrency, on_score=progress.report)
        self.judged = judge_calls(self.records, evaluations)
        output = self._output(self.records, evaluations=evaluations, judge=judge)
        _, evaluation = to_binary(output, source="the pipeline's arms run")
        assert evaluation is not None  # a judged run has an evaluations list
        _print_averages(evaluation["evaluations"])
        return evaluation

    def _output(self, records: List[Dict[str, Any]], **judged: Any) -> Dict[str, Any]:
        output = self.runner.build_output(self.product, records, baseline_arm=BASELINE_ARM, **judged)
        output["method_version"] = ANSWERING_METHOD_VERSION
        if self.stop_error is not None:
            output["terminated"] = {"reason": str(self.stop_error),
                                    "questions_requested": self.runner.questions_requested,
                                    "questions_recorded": len(records)}
        return output

    def _partial(self, done: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The ``arms.v1`` checkpoint of a run still answering, as ``arms run`` writes it (``partial_output``)."""
        # A copy: build_output stamps the records, and the run's own records must reach the judge as they are.
        output = self.runner.build_output(self.product, copy.deepcopy(done), baseline_arm=BASELINE_ARM)
        output["method_version"] = ANSWERING_METHOD_VERSION
        output["partial"] = {"questions_requested": self.runner.questions_requested, "questions_recorded": len(done)}
        return output


class _JudgeProgress:
    """Prints ``[i/n] <question id> ✓ <score>`` (or ✗ and why) per judged answer, as ``ArmRunner.judge`` reports it,
    as ``Judge.evaluate_answers`` printed per question before #228 step 4c."""

    def __init__(self, records: List[Dict[str, Any]]) -> None:
        self.total = sum(1 for r in records for cell in (r.get("arms") or {}).values()
                         if isinstance(cell, dict) and not is_empty_reply(cell.get("answer")))
        self._done = 0
        self._lock = threading.Lock()

    def report(self, qid: str | int, arm: str, score: Dict[str, Any]) -> None:
        """``ArmRunner.judge``'s *on_score*: the runner has turned a failed judge call into ``{"error": ...}``."""
        score = score if isinstance(score, dict) else {}
        aggregate = score.get("aggregate")
        line = f"{qid} ✓ {aggregate}" if aggregate is not None else f"{qid} ✗ {score.get('error') or 'no score'}"
        with self._lock:
            self._done += 1
            print(f"[{self._done}/{self.total}] {line}", flush=True)


def _print_averages(evaluations: List[Dict[str, Any]]) -> None:
    """The judge step's closing lines, over the answer questions scored in both arms; ask questions apart."""
    asks = sum(1 for e in evaluations if e.get("expected_outcome") == ASK)
    if asks:
        print(f"  Ask questions left out (graded by the ask rubric): {asks}", flush=True)
    paired = [e for e in evaluations if e.get("delta") is not None and e.get("expected_outcome") != ASK]
    if not paired:
        return
    print("\n✓ Evaluation complete:", flush=True)
    print(f"  Context avg:      {sum(e[CONTEXT]['aggregate'] for e in paired) / len(paired):.1f}", flush=True)
    print(f"  Baseline avg:     {sum(e[BASELINE]['aggregate'] for e in paired) / len(paired):.1f}", flush=True)
    print(f"  Average delta:    {sum(e['delta'] for e in paired) / len(paired):.1f}", flush=True)


def _add_retrieval_metadata(answer: Optional[Dict[str, Any]]) -> None:
    """``--debug-retrieval``: the docs arm's retrieval counts as ``retrieval_metadata``, the key older files use."""
    if answer is None:
        return
    meta = dict(answer.get("metadata") or {})
    if "raw_count" in meta:
        # Docs came back but none passed the rerank threshold.
        meta["fallback_triggered"] = meta["raw_count"] > 0 and meta.get("after_rerank") == 0
    answer["retrieval_metadata"] = meta
