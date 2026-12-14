# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import llm
from dokimi.cli import main
from dokimi.eval.arms_run import ArmsRunConfig
from dokimi.external import skill_arms, skill_holdout, skill_search, skillopt
from dokimi.files import InputError
from dokimi.llm_cli import CliCallError
from dokimi.metrics.usage import UsageRecord
from dokimi.skills.loader import load_skill
from dokimi.treatments.arms import SkillTreatment
from tests.artifact_fixtures import artifact_fixture


@pytest.fixture
def setup(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    skill = seed / "SKILL.md"
    skill.write_text("---\nname: quickstart\ndescription: Use this skill\n---\n\nOld guide.\n", encoding="utf-8")
    (seed / "resource.txt").write_text("reference", encoding="utf-8")
    train, val = tmp_path / "train.json", tmp_path / "val.json"
    for path, key in ((train, "train1"), (val, "validation1")):
        path.write_text(json.dumps({"questions": [{"id": key, "text": f"Question {key}"}]}), encoding="utf-8")
    config = skill_search.SearchConfig(train, val, ArmsRunConfig(product="oneTBB"), 12, 2, 1, 4)
    return seed, config, tmp_path / "out"


def mock_arms(config, specs, questions):
    assert config.baseline_arm == "skill:quickstart"
    skill = load_skill(Path(specs[0].removeprefix("skill:")))
    arm = f"skill:{skill.name}"
    material = SkillTreatment(skill).prepare("question", config.product).metadata
    score = 70 if skill.body == "Old guide." else 90
    return artifact_fixture("arms", {
        "library_name": config.product, "arms": [arm], "baseline_arm": arm, "total_questions": len(questions),
        "model": "target", "provider": "openai", "judge_model": "judge", "judge_provider": "openai",
        "answers": [
            {"question_id": q["id"], "question_text": q["question"], "ground_truth_chunk": "Private reference",
             "arms": {arm: {"answer": f"Answer {q['id']}", "metadata": material, "truncated": False}}}
            for q in questions
        ],
        "evaluations": [
            {"question_id": q["id"], "scores": {arm: {"aggregate": score, "reasoning": {"correctness": "Explanation"}}}}
            for q in questions
        ],
        "cost_summary": {arm: {"total_llm_calls": len(questions), "cost_known_n": len(questions),
                               "total_cost_usd": 0.01, "prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}},
        "judge_metrics": {"calls": len(questions), "cost_known_calls": 0, "cost_usd": None,
                          "prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
    }, closed=False)


def mock_gepa(optimize):
    return SimpleNamespace(
        optimize_anything=optimize, ReflectionConfig=SimpleNamespace, EngineConfig=SimpleNamespace,
        GEPAConfig=SimpleNamespace,
    )


@pytest.mark.parametrize("failure", ["truncated", "empty", "parse", "invalid_patch", "oversized", "python"])
def test_hybrid_keeps_parent_and_usage_for_unusable_reply(setup, monkeypatch, failure):
    seed, config, out = setup

    def analyze(body, items, directory, edit_budget):
        response, _ = analyst.chat_optimizer(system="system", user="propose changes")
        if response == "parse":
            return None
        return {"patch": None if response == "invalid_patch" else {"edits": []}}

    analyst = SimpleNamespace(run_error_analyst_minibatch=analyze)
    body = "```python\nimport dpnp\n  bad_indent()\n```" if failure == "python" else "x" * 12_001
    modules = {"skillopt": SimpleNamespace(__version__="0.2.0"), "skillopt.gradient.reflect": analyst,
               "skillopt.optimizer.skill": SimpleNamespace(apply_patch_with_report=lambda *_: (body, []))}
    monkeypatch.setattr(skillopt.skillopt_worker, "import_module", modules.__getitem__)

    def worker(*args, input, **kwargs):
        raw = skillopt.skillopt_worker.reflect(json.loads(input))
        return skillopt.process.Completed(("python",), 0, json.dumps(raw).encode())

    monkeypatch.setattr(skillopt.process, "run", worker)

    def optimize(*, seed_candidate, config, **kwargs):
        evidence = {"id": "train1", "question": "Q", "answer": "A", "score": 70, "feedback": "F"}
        proposal = config.reflection.custom_candidate_proposer({"skill": seed_candidate},
                                                              {"skill": [{"dokimi": evidence}]}, ["skill"])
        assert proposal == {"skill": seed_candidate}
        return SimpleNamespace(best_candidate=seed_candidate, best_idx=0, val_aggregate_scores=[0.7],
                               total_metric_calls=2, candidates=[seed_candidate])

    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize))
    usage = UsageRecord(total_tokens=13, cost_usd=0.014, truncated=failure == "truncated")
    reply = llm.Reply(" " if failure == "empty" else failure, usage)
    with llm.use_adapter(llm.FakeAdapter(reply)):
        result = skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"),
                                            replace(config, skillopt_python=Path(sys.executable)))
    assert not result.candidate and result.spend.calls == 1
    assert result.spend.total_tokens == 13 and result.spend.usd == 0.014
    assert len(result.rejections) == 1 and result.rejections[0] in (out / "proposal.md").read_text()
    assert "Rejected SkillOpt proposals: 1" in (out / "proposal.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("body", "truncated", "reason"), [
    (" ", False, "empty or truncated"),
    ("incomplete", True, "empty or truncated"),
    ("x" * 12_001, False, "12,000-character cap"),
    ("```py\nimport dpnp\n  bad_indent()\n```", False, "unexpected indent"),
])
def test_native_search_rejects_bad_drafts_before_model_evaluation(setup, monkeypatch, body, truncated, reason):
    seed, config, out = setup

    def optimize(*, seed_candidate, batch_evaluator, dataset, valset, config, background, **kwargs):
        assert "12,000-character cap" in background
        candidate = config.reflection.reflection_lm("GEPA prompt")
        assert batch_evaluator([(candidate, dataset[0]), (candidate, valset[0])]) == [(-1.0, {}), (-1.0, {})]
        return SimpleNamespace(best_candidate=seed_candidate, best_idx=0, val_aggregate_scores=[0.7],
                               total_metric_calls=2, candidates=[seed_candidate])

    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize))
    monkeypatch.setattr(skill_search, "run_arms", lambda *a: pytest.fail("Evaluated rejected draft"))
    reply = llm.Reply(body, UsageRecord(total_tokens=15, truncated=truncated))
    with llm.use_adapter(llm.FakeAdapter(reply)):
        result = skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config)
    assert not result.candidate and result.spend.calls == 1 and result.spend.total_tokens == 15
    assert len(result.rejections) == 1 and reason in result.rejections[0]
    assert result.rejections[0] in (out / "proposal.md").read_text()


@pytest.mark.parametrize(("failure", "reason"), [
    ("truncated", "truncated"), ("answer_error", "answer"), ("judge_error", "judgment"),
    ("incomplete", "judgment"), ("invalid_score", "aggregate"),
])
def test_search_retains_failed_cell_and_its_usage(setup, monkeypatch, failure, reason):
    seed, config, out = setup

    def one_failed(config, specs, questions):
        raw = mock_arms(config, specs, questions)
        arm = "skill:quickstart"
        answer = raw["answers"][0]["arms"][arm]
        score = raw["evaluations"][0]["scores"][arm]
        if failure == "truncated":
            answer["truncated"] = True
        elif failure == "answer_error":
            answer["error"] = "call failed"
        elif failure == "judge_error":
            score["error"] = "judge failed"
        elif failure == "incomplete":
            score["votes"] = [{"error": "missing vote"}]
        else:
            score["aggregate"] = 101
        return raw

    def optimize(*, seed_candidate, batch_evaluator, dataset, valset, **kwargs):
        failed, good = batch_evaluator([(seed_candidate, dataset[0]), (seed_candidate, valset[0])])
        assert good == (0.7, {}) and failed[0] == 0
        feedback = failed[1]["dokimi"]["feedback"]
        assert reason in feedback and "--training" not in feedback
        return SimpleNamespace(best_candidate=seed_candidate, best_idx=0, val_aggregate_scores=[0.7],
                               total_metric_calls=2, candidates=[seed_candidate])

    monkeypatch.setattr(skill_search, "run_arms", one_failed)
    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize))
    result = skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config)
    assert not result.candidate and result.spend.calls == 4
    report = (out / "proposal.md").read_text(encoding="utf-8")
    assert "4 evaluator" in report
    assert "Failed cells: 1 of 2" in report


def test_search_scores_ask_validation_case(setup, monkeypatch):
    seed, config, out = setup
    config.validation.write_text(json.dumps({"questions": [
        {"id": "ask", "text": "Which version?", "expected_outcome": "ask"},
    ]}), encoding="utf-8")

    def judged_ask(config, specs, questions):
        raw = mock_arms(config, specs, questions)
        raw["answers"][0]["expected_outcome"] = questions[0]["expected_outcome"]
        return raw

    def optimize(*, seed_candidate, batch_evaluator, valset, **kwargs):
        assert batch_evaluator([(seed_candidate, valset[0])]) == [(0.7, {})]
        return SimpleNamespace(best_candidate=seed_candidate, best_idx=0, val_aggregate_scores=[0.7],
                               total_metric_calls=1, candidates=[seed_candidate])

    monkeypatch.setattr(skill_search, "run_arms", judged_ask)
    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize))
    result = skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config)
    assert not result.candidate and result.spend.calls == 2


@pytest.mark.parametrize("hybrid", [False, True])
def test_search_reuses_dokimi_judge_and_saves_validation_winner(setup, monkeypatch, hybrid):
    seed, config, out = setup
    if hybrid:
        config = replace(config, skillopt_python=Path(sys.executable))
    monkeypatch.setattr(skill_search, "run_arms", mock_arms)

    def mock_patch(python, model, body, evidence, limit):
        assert python == Path(sys.executable) and limit == 4
        assert body == "Old guide." and len(evidence) == 1
        assert evidence[0]["question"] == "Question train1"
        return "Revised guide.", ["applied_replace"], UsageRecord(total_tokens=6)

    def optimize_anything(*, seed_candidate, batch_evaluator, dataset, valset, config, **kwargs):
        assert dataset == ["train1"] and valset == ["validation1"]
        assert config.engine.max_metric_calls == 12 and config.engine.max_candidate_proposals == 2
        before = batch_evaluator([(seed_candidate, valset[0]), (seed_candidate, dataset[0])])
        assert before[0] == (0.7, {})
        evidence = before[1][1]
        assert evidence["dokimi"]["answer"] == "Answer train1"
        assert "Private reference" not in json.dumps(evidence)
        proposer = config.reflection.custom_candidate_proposer
        if proposer is not None:
            assert proposer({"skill": seed_candidate}, {"skill": [evidence]}, ["skill"]) == {"skill": "Revised guide."}
            passed = {"dokimi": {**evidence["dokimi"], "score": 90}}
            assert proposer({"skill": seed_candidate}, {"skill": [passed]}, ["skill"]) == {"skill": seed_candidate}

            def reject(*args):
                raise skillopt.RejectedPatch(UsageRecord(total_tokens=7))

            monkeypatch.setattr(skillopt, "_reflect", reject)
            assert proposer({"skill": seed_candidate}, {"skill": [evidence]}, ["skill"]) == {"skill": seed_candidate}
        else:
            assert config.reflection.reflection_lm("GEPA prompt") == "Revised guide."
        assert batch_evaluator([("Revised guide.", valset[0])]) == [(0.9, {})]
        assert batch_evaluator([(" ", valset[0])]) == [(-1.0, {})]
        return SimpleNamespace(best_candidate="Revised guide.", best_idx=1, val_aggregate_scores=[0.7, 0.9],
                               total_metric_calls=4, candidates=[seed_candidate, "Revised guide."])

    monkeypatch.setattr(skillopt, "_reflect", mock_patch)
    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize_anything))
    with llm.use_adapter(llm.FakeAdapter("Revised guide.")):
        result = skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config)
    assert result.candidate and result.spend.calls == (8 if hybrid else 7) and result.spend.usd is None
    assert (out / "quickstart" / "resource.txt").read_text(encoding="utf-8") == "reference"
    assert "Revised guide." in (out / "proposal.diff").read_text(encoding="utf-8")
    assert "70.00 seed, 90.00 selected" in (out / "proposal.md").read_text(encoding="utf-8")
    if hybrid:
        assert "Rejected SkillOpt proposals: 1" in (out / "proposal.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("error", ["overlap-id", "overlap-text", "budget", "empty"])
def test_search_checks_inputs_before_engine(setup, error):
    seed, config, out = setup
    if error == "overlap-id":
        config = replace(config, validation=config.train)
    elif error == "overlap-text":
        config.validation.write_text('{"questions":[{"id":"different","text":"QUESTION train1"}]}', encoding="utf-8")
    elif error == "budget":
        config = replace(config, max_evals=1)
    else:
        config.validation.write_text('[]', encoding="utf-8")
    with pytest.raises(InputError, match="disjoint|--max-evals|validation|question"):
        skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config)
    assert not out.exists()


def test_hybrid_refuses_missing_interpreter_before_evaluation(setup, monkeypatch):
    seed, config, out = setup
    monkeypatch.setattr(skill_search, "prepare", lambda *_: pytest.fail("Search prepared evaluation"))
    with pytest.raises(InputError, match="--skillopt-python"):
        skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"),
                            replace(config, skillopt_python=seed.parent / "missing-python"))
    assert not out.exists()


@pytest.mark.parametrize(("hybrid", "error"), [
    (False, ConnectionError("optimizer unavailable")), (True, ValueError("optimizer credentials missing")),
])
def test_search_reports_optimizer_error_as_rejected_proposal(setup, monkeypatch, hybrid, error):
    seed, config, out = setup
    if hybrid:
        config = replace(config, skillopt_python=Path(sys.executable))
        monkeypatch.setattr(skillopt, "_worker", lambda *_: {"system": "System", "user": "Prompt"})

    outcomes = iter([error, llm.Reply(" ", UsageRecord(total_tokens=5))])

    def complete(*args, **kwargs):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def optimize(*, seed_candidate, batch_evaluator, dataset, config, **kwargs):
        try:
            proposer = config.reflection.custom_candidate_proposer
            if proposer:
                evidence = {"id": "train1", "question": "Q", "answer": "A", "score": 70, "feedback": "F"}
                candidate = proposer({"skill": seed_candidate}, {"skill": [{"dokimi": evidence}]}, ["skill"])
                assert candidate == {"skill": seed_candidate}
            else:
                for _ in range(2):
                    candidate = config.reflection.reflection_lm("GEPA prompt")
                    assert batch_evaluator([(candidate, dataset[0])]) == [(-1.0, {})]
        except type(error):
            # GEPA 0.1.4 drops reflection callback exceptions.
            pass
        return SimpleNamespace(best_candidate=seed_candidate, best_idx=0, val_aggregate_scores=[0.7],
                               total_metric_calls=2, candidates=[seed_candidate])

    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize))
    monkeypatch.setattr(llm.LLM, "complete", complete)
    result = skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config)
    assert not result.candidate and result.stop_reason is None
    assert len(result.rejections) == (1 if hybrid else 2) and str(error) in result.rejections[0]
    assert result.rejections[0] in (out / "proposal.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("used_split", ["train", "validation"])
def test_search_checks_holdout_before_loading_gepa(setup, monkeypatch, used_split):
    seed, config, out = setup
    path = getattr(config, used_split)
    holdout = skill_holdout.Holdout(path, skill_holdout.load_examples(path, "--holdout-questions"), config.arms)
    monkeypatch.setattr(skill_search, "_gepa", lambda: pytest.fail("checked holdout after loading GEPA"))
    with pytest.raises(InputError, match="Holdout and training/validation questions must be disjoint"):
        skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config, check_training=holdout.check_training)
    assert not out.exists()


@pytest.mark.parametrize("ending", ["", "\n", "\r\n"])
def test_search_default_seed_writes_only_report(setup, monkeypatch, ending):
    seed, config, out = setup

    def no_winner(**kwargs):
        assert kwargs["seed_candidate"] == "Old guide."
        return SimpleNamespace(best_candidate="Old guide." + ending, best_idx=0, val_aggregate_scores=[0.7],
                               total_metric_calls=6, candidates=["Old guide."])

    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(no_winner))
    assert skill_search.search(seed, out, llm.LLM("gpt-6.1-sol"), config) == skillopt.ProposalResult(False, skill_search.Spend())
    assert sorted(p.name for p in out.iterdir()) == ["proposal.md"]
    assert "Outcome: seed retained" in (out / "proposal.md").read_text()


@pytest.mark.parametrize(("engine", "default_judge"), [("gepa", False), ("hybrid", False), ("gepa", True)])
def test_cli_search_parses_roles_and_reports_json(setup, monkeypatch, capsys, engine, default_judge):
    seed, config, out = setup

    def search(root, dest, optimizer, settings, *, check_training):
        assert (root, dest) == (seed, out)
        assert check_training is None
        assert settings.train == config.train and settings.validation == config.validation
        assert settings.arms.judge_context == "baseline"
        if default_judge:
            assert (settings.arms.provider, settings.arms.model) == ("claude-cli", "sonnet")
            assert (settings.arms.judge_provider, settings.arms.judge_model) == ("claude-cli", "opus")
            assert optimizer.provider == "anthropic"
        else:
            assert settings.arms.model == "claude-haiku-5-5"
            assert settings.arms.judge_model == "gpt-6.2-sol"
            assert settings.arms.provider == settings.arms.judge_provider == "amazon-bedrock"
            assert optimizer.provider == "openai"
        assert settings.skillopt_python == (Path(sys.executable) if engine == "hybrid" else None)
        return skillopt.ProposalResult(False, skill_search.Spend())

    monkeypatch.setattr(skill_search, "search", search)
    roles = (["--answerer", "claude-cli/sonnet", "--model", "anthropic/claude-sonnet-5-5"] if default_judge else
             ["--answerer", "amazon-bedrock/claude-haiku-5-5", "--judge", "amazon-bedrock/gpt-6.2-sol",
              "--model", "openai/gpt-6.1-sol"])
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "skill", "propose", str(seed), "--out-dir", str(out), "--engine", engine,
        "--train-questions", str(config.train), "--validation-questions", str(config.validation), "--product", "oneTBB",
        *roles, "--json", *(["--skillopt-python", sys.executable] if engine == "hybrid" else []),
    ])
    main()
    assert json.loads(capsys.readouterr().out)["data"] == {"candidate": False, "proposal_tokens": 0}


@pytest.mark.parametrize("complete_batch", [False, True])
def test_cli_search_stops_on_runwide_answer_error_and_keeps_usage(setup, monkeypatch, capsys, complete_batch):
    seed, config, out = setup
    monkeypatch.setattr(skill_search, "prepare", lambda *_: None)
    holdout_flags = []
    if complete_batch:
        holdout = seed.parent / "holdout.json"
        holdout.write_text('{"questions": [{"id": "holdout", "text": "Unseen question"}]}', encoding="utf-8")
        monkeypatch.setattr(skill_arms, "prepare", lambda *_: None)
        monkeypatch.setattr(skill_holdout.Holdout, "evaluate", lambda *a, **kw: pytest.fail("Holdout ran after stop"))
        holdout_flags = ["--holdout-questions", str(holdout)]
    run_count = 0

    def stopped_arms(config, specs, questions):
        nonlocal run_count
        run_count += 1
        raw = mock_arms(config, specs, questions)
        if run_count == 1:
            return raw
        raw["terminated"] = {"reason": "usage limit reached", "questions_requested": 1,
                             "questions_recorded": int(complete_batch)}
        if not complete_batch:
            raw["answers"].clear()
            raw["evaluations"].clear()
        return raw

    def optimize(*, seed_candidate, batch_evaluator, dataset, valset, **kwargs):
        batch_evaluator([(seed_candidate, dataset[0])])
        batch_evaluator([(seed_candidate, valset[0]), ("Other candidate", valset[0])])
        pytest.fail("Search continued after the answerer stopped")

    monkeypatch.setattr(skill_search, "run_arms", stopped_arms)
    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize))
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "skill", "propose", str(seed), "--engine", "gepa", "--json", "--out-dir", str(out),
        "--train-questions", str(config.train), "--validation-questions", str(config.validation),
        "--product", "oneTBB", "--answerer", "openai/gpt-6.1-sol", "--model", "openai/gpt-6.1-sol",
        "--judge", "openai/gpt-6.2-sol", *holdout_flags,
    ])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "usage limit reached" in captured.err
    document = json.loads(captured.out)
    assert document["status"] == "partial" and document["cost"]["calls"] == 4
    assert document["data"] == {"candidate": False, "proposal_tokens": 28}
    assert document["artifacts"] == {"report": str(out / "proposal.md")}
    assert run_count == 2
    assert "usage limit reached" in (out / "proposal.md").read_text(encoding="utf-8")
    assert list(out.iterdir()) == [out / "proposal.md"]


def _raising(error):
    def fail(*args, **kwargs):
        raise error
    return fail


@pytest.mark.parametrize("last_proposal", [False, True])
@pytest.mark.parametrize(("hybrid", "error"), [
    (False, CliCallError("usage limit reached", retryable=False, run_wide=True)),
    (False, type("AuthenticationError", (Exception,), {})("invalid api key")),
    (True, InputError("Install SkillOpt and its dependencies in --skillopt-python")),
])
def test_cli_search_stops_on_runwide_optimizer_error(setup, monkeypatch, capsys, hybrid, error, last_proposal):
    seed, config, out = setup
    monkeypatch.setattr(skill_search, "prepare", lambda *_: None)
    monkeypatch.setattr(skill_search, "run_arms", mock_arms)
    monkeypatch.setattr(llm.LLM, "complete", _raising(error))
    monkeypatch.setattr(skillopt, "_worker", _raising(error))

    def optimize(*, seed_candidate, batch_evaluator, dataset, config, **kwargs):
        evidence = batch_evaluator([(seed_candidate, dataset[0])])[0][1]
        proposer = config.reflection.custom_candidate_proposer
        try:
            if proposer:
                candidate = proposer({"skill": seed_candidate}, {"skill": [evidence]}, ["skill"])["skill"]
            else:
                candidate = config.reflection.reflection_lm("GEPA prompt") or ""
        except Exception:  # noqa: BLE001 - GEPA 0.1.4 drops reflection and proposer exceptions
            candidate = seed_candidate
        if not last_proposal:
            batch_evaluator([(candidate, dataset[0])])
            pytest.fail("Search evaluated a candidate after a run-wide optimizer error")
        return SimpleNamespace(best_candidate=seed_candidate, best_idx=0, val_aggregate_scores=[0.7],
                               total_metric_calls=1, candidates=[seed_candidate])

    monkeypatch.setattr(skill_search, "_gepa", lambda: mock_gepa(optimize))
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "skill", "propose", str(seed), "--engine", "hybrid" if hybrid else "gepa", "--json",
        "--out-dir", str(out), "--train-questions", str(config.train), "--validation-questions", str(config.validation),
        "--product", "oneTBB", "--answerer", "openai/gpt-6.1-sol", "--model", "openai/gpt-6.1-sol",
        "--judge", "openai/gpt-6.2-sol", *(["--skillopt-python", sys.executable] if hybrid else []),
    ])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert str(error) in captured.err
    document = json.loads(captured.out)
    assert document["status"] == "partial" and str(error) in document["reason"]
    assert document["cost"]["calls"] == 2
    assert "- Outcome: search stopped" in (out / "proposal.md").read_text(encoding="utf-8")


def test_search_grading_references_reach_only_the_judge(setup, monkeypatch):
    root, _, _ = setup
    skill = load_skill(root)
    arms = ArmsRunConfig(product="oneTBB", model="claude-haiku-5-5", provider="anthropic", judge=True,
                         judge_model="gpt-6.2-sol", judge_provider="openai", judge_context="baseline")
    references = {"train": "Name the flux capacitor.", "val": "Name the auxiliary battery."}
    cases = {key: {"id": key, "question": f"Question {key}?", "grading": {"checks": [
        {"type": "judge", "reference": reference},
    ]}} for key, reference in references.items()}
    evaluator = skill_search._Evaluator(skill, skill.path.read_text(encoding="utf-8"), arms, cases, {"train"})
    verdict = json.dumps({key: 80 for key in (
        "correctness", "completeness", "specificity", "code_quality", "actionability", "factual_grounding", "aggregate",
    )})
    fake = llm.FakeAdapter(respond=lambda req: verdict if req.model == arms.judge_model else "An answer")
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", "")
    with llm.use_adapter(fake):
        scores = evaluator([(skill.body, key) for key in cases])
    for key, reference in references.items():
        prompts = [(req.model, llm.prompt_text(req)) for req in fake.requests if f"Question {key}?" in llm.prompt_text(req)]
        assert [model for model, prompt in prompts if reference in prompt] == [arms.judge_model]
    assert scores[1] == (0.8, {})
