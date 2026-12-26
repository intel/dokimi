# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi import llm, process
from dokimi.cli import main
from dokimi.digest import digest_text
from dokimi.eval.reference_run import questions_digest
from dokimi.external import skillopt, skillopt_worker
from dokimi.files import InputError
from dokimi.llm_cli import CliCallError
from dokimi.metrics.usage import UsageRecord
from dokimi.skills.loader import load_skill
from dokimi.treatments.arms import SkillTreatment
from tests.artifact_fixtures import artifact_fixture

SEED = b"---\r\nname: quickstart\r\n# retained\r\ndescription: Use this skill\r\n---\r\n\r\n  Old guide."
ARM = "skill:quickstart"


@pytest.fixture()
def inputs(tmp_path):
    root = tmp_path / "seed"
    root.mkdir()
    entry = root / "SKILL.md"
    entry.write_bytes(SEED)
    reference = root / "references" / "guide.md"
    reference.parent.mkdir()
    reference.write_bytes(b"Shared reference\n")
    treatment = SkillTreatment(load_skill(root)).prepare("sample", "lib")
    assert treatment.metadata["skill_context_sha256"].startswith("sha256:")
    assert treatment.metadata["skill_truncated"] is False
    training = tmp_path / "train.json"
    artifact = artifact_fixture("arms", {
        "library_name": "lib", "model": "target", "provider": "openai",
        "judge_model": "judge", "judge_provider": "openai",
        "arms": [ARM], "baseline_arm": ARM, "total_questions": 3,
        "answers": [
            {
                "question_id": q, "question_text": f"Question {q}",
                "arms": {ARM: {"answer": f"Answer {q}", "truncated": False, "metadata": treatment.metadata}},
                "ground_truth_chunk": "Private full reference",
            }
            for q in ("first", "second", "passing")
        ],
        "evaluations": [
            {"question_id": q, "scores": {ARM: {"aggregate": score, "reasoning": {"correctness": f"Feedback {q}"}}}}
            for q, score in (("first", 78), ("second", 60), ("passing", 80))
        ],
    })
    training.write_text(json.dumps(artifact), encoding="utf-8")
    return root, training, tmp_path / "proposal", artifact


def _proposal(root, training, out, **kwargs):
    result = skillopt.propose(
        root, training, out, python=Path(sys.executable),
        model=llm.LLM("gpt-6.1-sol"), **{"max_examples": 6, "edit_budget": 4, **kwargs},
    )
    return result.candidate


def _worker(monkeypatch, *, body="  Revised guide.", statuses=None, invalid_reply=None):
    received = []

    def run(argv, *, input, env, timeout, capture_limit):
        call = json.loads(input)
        received.append(call)
        assert argv[1] == "-I"
        assert env.allow is not None and not {"AWS_BEARER_TOKEN_BEDROCK", "OPENAI_API_KEY"}.intersection(env.allow)
        assert timeout > 0 and capture_limit > 0
        if "response" in call:
            assert call["response"] == "optimizer reply"
            payload = (
                {"invalid_reply": invalid_reply} if invalid_reply is not None
                else {"body": body, "statuses": statuses if statuses is not None else ["applied_replace"]}
            )
        else:
            payload = {"system": "Analyst", "user": json.dumps(call)}
        return process.Completed(tuple(map(str, argv)), 0, json.dumps({"version": "0.2.0", **payload}).encode())

    monkeypatch.setattr(skillopt.process, "run", run)
    return received


@pytest.mark.parametrize("json_mode", [False, True])
def test_cli_packages_candidate_and_limits_optimizer_evidence(inputs, monkeypatch, capsys, json_mode):
    root, training, out, _ = inputs
    calls = _worker(monkeypatch)
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "skill", "propose", str(root), "--training", str(training),
        "--out-dir", str(out), "--skillopt-python", sys.executable,
        "--model", "openai/gpt-6.1-sol", "--max-examples", "1", *(["--json"] if json_mode else []),
    ])
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")) as fake:
        main()
    stdout = capsys.readouterr().out
    if json_mode:
        doc = json.loads(stdout)
        assert doc["schema_version"] == "cli_output.v1"
        assert doc["data"] == {"candidate": True, "proposal_tokens": 15}
        assert doc["artifacts"]["report"] == str(out / "proposal.md")
    else:
        assert "Candidate:" in stdout
    assert len(calls) == 2
    assert [example["id"] for example in calls[0]["examples"]] == ["second"]
    assert "Feedback second" in fake.prompts[0]
    assert "Private full reference" not in fake.prompts[0]
    assert "Question first" not in fake.prompts[0]
    assert "11,990 characters of growth" in str(fake.requests[0])
    assert (root / "SKILL.md").read_bytes() == SEED
    bundle = out / "quickstart"
    assert (bundle / "SKILL.md").read_bytes() == SEED.replace(b"Old", b"Revised")
    assert (bundle / "references/guide.md").read_bytes() == b"Shared reference\n"
    assert load_skill(bundle).body == "  Revised guide."
    diff = (out / "proposal.diff").read_text(encoding="utf-8")
    assert "-  Old guide." in diff and "+  Revised guide." in diff and "No newline" in diff
    report = (out / "proposal.md").read_text(encoding="utf-8")
    assert "10 input and 5 output" in report
    assert digest_text((bundle / "SKILL.md").read_bytes().decode("utf-8")) in report
    with pytest.raises(InputError, match="new directory"):
        _proposal(root, training, out)


@pytest.mark.parametrize("ending", [b"\r\n", b"\n"])
def test_mixed_draft_newlines_preserve_lines_when_bundle_reloads(inputs, monkeypatch, ending):
    root, training, out, _ = inputs
    entry = root / "SKILL.md"
    seed = SEED.replace(b"\r\n", ending)
    entry.write_bytes(seed)
    _worker(monkeypatch, body="New guide.\r\nSecond line.\rThird line.\nFourth line.")
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")):
        assert _proposal(root, training, out)
    bundle = out / "quickstart"
    lines = ["New guide.", "Second line.", "Third line.", "Fourth line."]
    assert (bundle / "SKILL.md").read_bytes() == seed.replace(b"  Old guide.", ending.join(s.encode() for s in lines))
    assert load_skill(bundle).body == "\n".join(lines)


@pytest.mark.parametrize("cause", ["truncated", "stale", "unjudged", "partial", "ask", "invalid score"])
def test_refuses_bad_evidence_before_worker(inputs, monkeypatch, cause):
    root, training, out, artifact = inputs
    first = artifact["answers"][0]
    if cause == "truncated":
        first["arms"][ARM]["truncated"] = True
    elif cause == "stale":
        first["arms"][ARM]["metadata"]["skill_context_sha256"] = "other seed"
    elif cause == "unjudged":
        artifact["evaluations"].pop()
    elif cause == "partial":
        artifact["partial"] = {"questions_recorded": 1, "questions_requested": 3}
    elif cause == "ask":
        first["expected_outcome"] = "ask"
    elif cause == "invalid score":
        artifact["evaluations"][0]["scores"][ARM]["aggregate"] = 110
    training.write_text(json.dumps(artifact), encoding="utf-8")
    calls = _worker(monkeypatch)
    with pytest.raises(InputError, match="training|partial"):
        _proposal(root, training, out)
    assert not calls and not out.exists()


def test_refuses_unsuitable_paths_and_budgets(inputs):
    root, training, out, _ = inputs
    with pytest.raises(InputError, match="outside the seed skill bundle"):
        _proposal(root, training, root / "inside")
    with pytest.raises(InputError, match="between 1 and 12"):
        _proposal(root, training, out, max_examples=13)
    entry = root / "SKILL.md"
    entry.write_bytes(SEED.replace(b"name: quickstart", b"name: ../escaping"))
    with pytest.raises(InputError, match="cannot be packaged"):
        _proposal(root, training, out)


def test_all_passing_skips_worker_and_optimizer(inputs, monkeypatch):
    root, training, out, artifact = inputs
    for score in artifact["evaluations"]:
        score["scores"][ARM]["aggregate"] = 80
    training.write_text(json.dumps(artifact), encoding="utf-8")
    calls = _worker(monkeypatch)
    with llm.use_adapter(llm.FakeAdapter()) as fake:
        assert not _proposal(root, training, out)
    assert not calls and not fake.requests
    assert sorted(path.name for path in out.iterdir()) == ["proposal.md"]
    assert "Sampled training question IDs: `[]`" in (out / "proposal.md").read_text()


@pytest.mark.parametrize("body,statuses", [
    ("  Old guide.", []),
    ("  Old guide.\r\n", ["applied_append"]),
])
def test_patch_with_no_content_change_writes_only_the_report(inputs, monkeypatch, body, statuses):
    root, training, out, _ = inputs
    _worker(monkeypatch, body=body, statuses=statuses)
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")):
        assert not _proposal(root, training, out)
    assert sorted(p.name for p in out.iterdir()) == ["proposal.md"]
    assert "Outcome: no change" in (out / "proposal.md").read_text(encoding="utf-8")


def test_unusable_patch_keeps_seed_and_reports_paid_attempt(inputs, monkeypatch):
    root, training, out, _ = inputs
    _worker(monkeypatch, body="Partial edit", statuses=["applied_append", "skipped_replace_target_not_found"])
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")):
        assert not _proposal(root, training, out)
    assert sorted(path.name for path in out.iterdir()) == ["proposal.md"]
    report = (out / "proposal.md").read_text(encoding="utf-8")
    assert "SkillOpt could not apply every edit" in report and "1 reply, 10 input and 5 output" in report
    assert (root / "SKILL.md").read_bytes() == SEED


@pytest.mark.parametrize(("failure", "reason"), [
    ("truncated", "reply was empty or truncated"),
    ("empty", "reply was empty or truncated"),
    ("unparseable", "Could not interpret the optimizer reply"),
    ("blank_body", "empty body"),
    ("oversized", "12,000-character cap"),
    ("utf8", "is not valid UTF-8"),
    ("python", "unexpected indent"),
])
def test_unusable_optimizer_reply_keeps_seed_and_reports_usage(inputs, monkeypatch, failure, reason):
    root, training, out, _ = inputs
    body = {
        "blank_body": "  \n",
        "oversized": "x" * 12_001,
        "utf8": "invalid \ud800",
        "python": "```python\nimport dpnp\n  bad_indent()\n```",
    }.get(failure, "Revised guide.")
    calls = _worker(monkeypatch, body=body, invalid_reply=reason if failure == "unparseable" else None)
    usage = UsageRecord(prompt_tokens=8, completion_tokens=4, cost_usd=0.014, truncated=failure == "truncated")
    reply = llm.Reply(" " if failure == "empty" else "optimizer reply", usage)
    with llm.use_adapter(llm.FakeAdapter(reply)):
        assert not _proposal(root, training, out)
    assert len(calls) == (1 if failure in {"empty", "truncated"} else 2)
    assert sorted(path.name for path in out.iterdir()) == ["proposal.md"]
    report = (out / "proposal.md").read_text(encoding="utf-8")
    assert "Rejected proposal:" in report and reason in report
    assert "8 input and 4 output tokens, cost 0.014 USD" in report
    assert (root / "SKILL.md").read_bytes() == SEED


def test_cli_reports_rejected_proposal_usage(inputs, monkeypatch, capsys):
    root, training, out, _ = inputs
    _worker(monkeypatch, body="x" * 12_001)
    monkeypatch.setattr(sys, "argv", [
        "dokimi", "skill", "propose", str(root), "--training", str(training),
        "--out-dir", str(out), "--skillopt-python", sys.executable,
        "--model", "openai/gpt-6.1-sol", "--json",
    ])
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")):
        main()
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["candidate"] is False
    assert result["data"]["proposal_tokens"] == 15
    assert "12,000-character cap" in result["data"]["rejections"][0]
    assert result["cost"]["calls"] == 1
    assert not (out / "proposal.diff").exists()


def test_reports_worker_failure_after_paid_reply(inputs, monkeypatch):
    root, training, out, _ = inputs

    def worker(python, request):
        if "response" in request:
            raise InputError("SkillOpt worker failed")
        return {"system": "Analyst", "user": "Review the skill"}

    monkeypatch.setattr(skillopt, "_worker", worker)
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")):
        assert not _proposal(root, training, out)
    report = (out / "proposal.md").read_text()
    assert "Could not process the paid reply (SkillOpt worker failed)" in report
    assert "1 reply, 10 input and 5 output" in report


def test_candidate_allows_existing_bad_examples_and_counts_normalized_lines():
    original = "```python\nimport dpnp\n  bad_indent()\n```"
    skillopt.validate_body(original + "\n\nAdded prose.\n", original=original)
    at_cap = "a\r\n" * 5_999 + "aa"
    assert skillopt.body_chars(at_cap) == 12_000
    skillopt.validate_body(at_cap)


@pytest.mark.parametrize("result,error", [
    (process.Completed(("python",), 1), "worker failed"),
    (process.Completed(("python",), 0, b"html"), "invalid response"),
    (process.Completed(("python",), 0, b"[" * 200_000), "invalid response"),
    (process.Completed(("python",), 0, b"[]"), "incompatible response"),
    (process.Completed(("python",), 0, b'{"error": "install the package"}'), "install the package"),
])
def test_bad_worker_output(result, error, monkeypatch, tmp_path):
    monkeypatch.setattr(process, "run", lambda *args, **kwargs: result)
    with pytest.raises(InputError, match=error):
        skillopt._worker(tmp_path / "python", {})


def test_unavailable_interpreter(inputs, tmp_path):
    root, training, out, _ = inputs
    with pytest.raises(InputError, match="Cannot start --skillopt-python"):
        skillopt.propose(
            root, training, out, python=tmp_path / "missing",
            model=llm.LLM("gpt-6.1-sol"), max_examples=6, edit_budget=4,
        )


def test_worker_builds_upstream_trajectory_and_applies_reply(monkeypatch):
    saved = []

    def analyze(body, items, directory, edit_budget):
        assert body == "Old guide."
        assert items == [{"id": "0", "soft": .6, "hard": 0, "task_description": "Q"}]
        assert edit_budget == 2
        trace = Path(directory, "0", "conversation.json").read_text(encoding="utf-8")
        assert json.loads(trace) == [{"role": "assistant", "content": "A"}, {"role": "system", "content": "Feedback"}]
        response, _ = analyst.chat_optimizer(system="system", user=trace)
        saved.append(response)
        return json.loads(response)

    def apply(body, patch):
        assert body == "Old guide."
        assert patch["edits"][0]["op"] == "append"
        return "New guide.", [{"status": "applied_append"}]

    analyst = SimpleNamespace(run_error_analyst_minibatch=analyze)
    modules = {
        "skillopt": SimpleNamespace(__version__="0.2.0"),
        "skillopt.gradient.reflect": analyst,
        "skillopt.optimizer.skill": SimpleNamespace(apply_patch_with_report=apply),
    }
    monkeypatch.setattr(skillopt_worker, "import_module", modules.__getitem__)
    request = {"body": "Old guide.", "edit_budget": 2,
               "examples": [{"question": "Q", "answer": "A", "feedback": "Feedback", "score": 60}]}
    assert skillopt_worker.reflect(request)["system"] == "system"
    result = skillopt_worker.reflect({**request, "response": '{"patch": {"edits": [{"op": "append"}]}}'})
    assert result == {"version": "0.2.0", "body": "New guide.", "statuses": ["applied_append"]}
    assert len(saved) == 2


def test_worker_rejects_an_incompatible_version_and_missing_dependencies(monkeypatch, capsys):
    monkeypatch.setattr(skillopt_worker, "import_module", lambda name: SimpleNamespace(__version__="9"))
    assert skillopt_worker.reflect({}) == {"error": "Install the supported SkillOpt 0.2.0 revision"}

    def missing(name):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(skillopt_worker, "import_module", missing)
    monkeypatch.setattr(skillopt_worker.json, "load", lambda stream: {})
    skillopt_worker.main()
    assert json.loads(capsys.readouterr().out) == {"error": "Install SkillOpt and its dependencies in --skillopt-python"}


def test_worker_refuses_a_deeply_nested_request(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("[" * 200_000))
    skillopt_worker.main()
    assert json.loads(capsys.readouterr().out) == {"error": "SkillOpt request is nested too deeply"}


HOLDOUT_REFERENCE = "The benchmark reference is longer than eight words and short enough to fit the grading fixture."


def _holdout_args(root, training, out, holdout):
    return [
        "dokimi", "skill", "propose", str(root), "--training", str(training),
        "--out-dir", str(out), "--skillopt-python", sys.executable, "--model", "openai/gpt-6.1-sol",
        "--holdout-questions", str(holdout), "--product", "oneTBB", "--answerer", "anthropic/claude-haiku-5-5",
        "--judge", "openai/gpt-6.2-sol", "--json",
    ]


@pytest.mark.parametrize(("scenario", "status"), [
    ("improvement", "supported"), ("regression", "keep_seed"), ("missing_reference", "inconclusive"),
    ("incomplete", "inconclusive"), ("copied_reference", "blocked"), ("no_draft", "no_candidate"),
])
def test_cli_holdout_freezes_arms_and_scores_only_unseen_questions(inputs, monkeypatch, capsys, scenario, status):
    root, training, out, _ = inputs
    body = {"copied_reference": HOLDOUT_REFERENCE, "no_draft": "  Old guide."}.get(scenario, "Revised guide.")
    worker_calls = _worker(monkeypatch, body=body, statuses=[] if scenario == "no_draft" else None)
    holdout = out.parent / "holdout.json"
    questions = [{"id": f"test-{i}", "question": f"Holdout question {i}"} for i in range(6)]
    if scenario != "missing_reference":
        for question in questions:
            question["ground_truth_chunk"] = HOLDOUT_REFERENCE
    holdout.write_text(json.dumps({"questions": questions}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", _holdout_args(root, training, out, holdout))
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", "")

    def respond(request):
        prompt = llm.prompt_text(request)
        if request.model == "gpt-6.1-sol":
            assert "Holdout question" not in prompt and HOLDOUT_REFERENCE not in prompt
            return "optimizer reply"
        if request.model == "claude-haiku-5-5":
            assert "Holdout question" in prompt and HOLDOUT_REFERENCE not in prompt
            report = (out / "proposal.md").read_text(encoding="utf-8")
            assert "Draft bundle SHA-256:" in report and "evaluation pending" in report
            if "Revised guide." in prompt:
                return llm.Reply(text="draft answer", usage=UsageRecord(), finish_reason="length") \
                    if scenario == "incomplete" else "draft answer"
            return "seed answer" if "Old guide." in prompt else "no-skill answer"
        assert request.model == "gpt-6.2-sol"
        assert "Old guide." not in prompt and "Revised guide." not in prompt
        score = (60 if scenario == "regression" else 90) if "draft answer" in prompt else (
            70 if "seed answer" in prompt else 50
        )
        return json.dumps({name: score for name in (
            "correctness", "completeness", "specificity", "code_quality", "actionability", "factual_grounding",
            "aggregate",
        )})

    with llm.use_adapter(llm.FakeAdapter(respond=respond)) as fake:
        main()
    result = json.loads(capsys.readouterr().out)
    assert result["data"] == {"candidate": scenario != "no_draft", "holdout_status": status, "proposal_tokens": 15}
    assert len(worker_calls) == 2
    assert (root / "SKILL.md").read_bytes() == SEED
    if scenario not in {"copied_reference", "no_draft"}:
        for kind in ("seed", "draft"):
            path = Path(result["artifacts"][f"holdout_{kind}"])
            run = json.loads(path.read_text(encoding="utf-8"))
            assert run["schema_version"] == "arms.v1"
            assert [r["question_id"] for r in run["answers"]] == [q["id"] for q in questions]
            assert run["arms"] == (["baseline", ARM] if kind == "seed" else [ARM])
    else:
        assert len(fake.requests) == 1
    if scenario == "copied_reference":
        leak = json.loads(Path(result["artifacts"]["holdout_draft_leak"]).read_text(encoding="utf-8"))
        assert leak["status"] == "blocked" and leak["summary"]["flagged"] == 6


@pytest.mark.parametrize("stopped_run", ["seed", "draft"])
def test_cli_holdout_stops_on_runwide_answer_error(inputs, monkeypatch, capsys, stopped_run):
    root, training, out, _ = inputs
    _worker(monkeypatch)
    holdout = out.parent / "holdout.json"
    questions = [{"id": f"test-{i}", "question": f"Holdout question {i}", "ground_truth_chunk": HOLDOUT_REFERENCE}
                 for i in range(6)]
    holdout.write_text(json.dumps({"questions": questions}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", _holdout_args(root, training, out, holdout))
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", "")
    draft_answers = []

    def respond(request):
        prompt = llm.prompt_text(request)
        if request.model == "gpt-6.1-sol":
            return "optimizer reply"
        if request.model == "claude-haiku-5-5":
            draft = "Revised guide." in prompt
            draft_answers.append(draft)
            if draft == (stopped_run == "draft"):
                raise CliCallError("invalid x-api-key", retryable=False, run_wide=True)
            return "answer"
        return json.dumps(dict.fromkeys(("correctness", "completeness", "specificity", "code_quality",
                                         "actionability", "factual_grounding", "aggregate"), 70))

    with llm.use_adapter(llm.FakeAdapter(respond=respond)), pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["status"] == "partial" and "invalid x-api-key" in result["reason"]
    assert result["data"]["holdout_status"] == "stopped" and "invalid x-api-key" in captured.err
    assert "- Outcome: stopped (invalid x-api-key)" in (out / "proposal.md").read_text(encoding="utf-8")
    assert any(draft_answers) == (stopped_run == "draft")


@pytest.mark.parametrize(("identifier", "question"), [("first", "New question"), ("new", " QUESTION   PASSING ")])
def test_holdout_rejects_overlap_with_any_training_question(inputs, monkeypatch, capsys, identifier, question):
    root, training, out, _ = inputs
    worker_calls = _worker(monkeypatch)
    holdout = out.parent / "holdout.json"
    holdout.write_text(json.dumps({"questions": [{"id": identifier, "question": question}]}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", _holdout_args(root, training, out, holdout))
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "disjoint by ID and text" in json.loads(capsys.readouterr().out)["error"]["message"]
    assert not out.exists() and not worker_calls


@pytest.mark.parametrize("engine", ["skillopt", "gepa", "hybrid"])
def test_cli_checks_arm_setup_before_optimizer(inputs, monkeypatch, capsys, engine):
    from dokimi.eval import arms_run
    from dokimi.external import skill_search

    root, training, out, _ = inputs
    holdout = out.parent / "holdout.json"
    holdout.write_text(json.dumps({"questions": [{"id": "held", "question": "Held?"}]}), encoding="utf-8")
    argv = _holdout_args(root, training, out, holdout)
    if engine != "skillopt":
        train = out.parent / "search.json"
        train.write_text(json.dumps({"questions": [{"id": "train", "question": "Train?"}]}), encoding="utf-8")
        argv[argv.index("--training"):argv.index("--training") + 2] = ["--train-questions", str(train)]
        argv[argv.index("--holdout-questions")] = "--validation-questions"
        argv.extend(["--engine", engine])
        if engine == "gepa":
            del argv[argv.index("--skillopt-python"):argv.index("--skillopt-python") + 2]
        monkeypatch.setattr(skill_search, "_gepa", lambda: pytest.fail("started search with invalid arms"))
    calls = _worker(monkeypatch)

    def refuse(_providers):
        raise ValueError("answerer sign-in required")

    monkeypatch.setattr(arms_run, "check_clis_signed_in", refuse)
    monkeypatch.setattr(sys, "argv", argv)
    with llm.use_adapter(llm.FakeAdapter(respond=lambda _: "optimizer reply")) as fake, pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "answerer sign-in required" in json.loads(capsys.readouterr().out)["error"]["message"]
    assert not calls and not fake.requests and not out.exists()


@pytest.mark.parametrize("optimizer", ["openai/gpt-6.2-sol", "anthropic/claude-sonnet-5-5"])
@pytest.mark.parametrize("engine", ["skillopt", "gepa", "hybrid"])
def test_cli_warns_when_the_optimizer_is_the_judge(inputs, monkeypatch, capsys, engine, optimizer):
    from dokimi.eval import arms_run

    root, training, out, _ = inputs
    holdout = out.parent / "holdout.json"
    holdout.write_text(json.dumps({"questions": [{"id": "held", "question": "Held?"}]}), encoding="utf-8")
    argv = _holdout_args(root, training, out, holdout)
    argv[argv.index("--model") + 1] = optimizer
    if engine != "skillopt":
        train = out.parent / "search.json"
        train.write_text(json.dumps({"questions": [{"id": "train", "question": "Train?"}]}), encoding="utf-8")
        argv[argv.index("--training"):argv.index("--training") + 2] = ["--train-questions", str(train)]
        argv[argv.index("--holdout-questions")] = "--validation-questions"
        argv.extend(["--engine", engine])
        if engine == "gepa":
            del argv[argv.index("--skillopt-python"):argv.index("--skillopt-python") + 2]

    def refuse(_providers):
        raise ValueError("answerer sign-in required")

    monkeypatch.setattr(arms_run, "check_clis_signed_in", refuse)
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        main()
    warnings = capsys.readouterr().err.count("optimizer model equals judge model")
    assert warnings == (optimizer == "openai/gpt-6.2-sol")


@pytest.mark.parametrize("cause", [None, "malformed", "implicit path", "changed rubric", "changed text", "changed results", "extra id", "no digest"])
def test_reference_feedback(inputs, monkeypatch, tmp_path, cause):
    root, training, out, artifact = inputs
    snapshot = tmp_path / "questions.json"
    questions = [
        {"id": row["question_id"], "question": row["question_text"], "grading": {"checks": [
            {"type": "judge", "criterion": "Explain how to set up the queue",
             "reference": "Private queue reference", "weight": 0.05},
            {"type": "match", "value": "Private match target", "weight": 0.025},
            {"type": "identifiers", "pattern": "(--private-[a-z]+)",
             "known": ["--private-approved"], "weight": 0.025},
            {"type": "judge", "criterion": "Already covered requirement", "weight": 0.9},
        ]}}
        for row in artifact["answers"]
    ]
    for i, evaluation in enumerate(artifact["evaluations"]):
        failed = i == 0
        evaluation["scores"][ARM] = {
            "scorer": "reference", "aggregate": 90 if failed else 100, "passed": not failed,
            "checks": [{"type": "judge", "passed": not failed, "score": 0 if failed else 1, "weight": 0.05},
                       {"type": "match", "passed": not failed, "score": 0 if failed else 1, "weight": 0.025},
                       {"type": "identifiers", "passed": not failed, "score": 0 if failed else 1, "weight": 0.025,
                        "detail": "not in source: --private-unknown" if failed else ""},
                       {"type": "judge", "passed": True, "score": 1, "weight": 0.9}],
        }
    artifact["reference_scoring"] = {"questions": str(snapshot), "questions_sha256": questions_digest(questions)}
    if cause == "no digest":
        del artifact["reference_scoring"]
    elif cause == "changed rubric":
        questions[0]["grading"]["checks"][0]["criterion"] = "Different requirement"
    elif cause == "changed text":
        questions[0]["question"] = "Different question"
    elif cause == "extra id":
        questions.append({**questions[0], "id": "private-holdout"})
    elif cause == "changed results":
        artifact["evaluations"][0]["scores"][ARM]["checks"].reverse()
    snapshot.write_text(json.dumps({"questions": None} if cause == "malformed" else questions), encoding="utf-8")
    training.write_text(json.dumps(artifact), encoding="utf-8")
    calls = _worker(monkeypatch)
    if cause is not None:
        messages = {"malformed": "--training-questions", "implicit path": "matching --training-questions", "changed rubric": "grading digest",
                    "changed text": "exact question IDs and text", "extra id": "exact question IDs and text",
                    "changed results": "do not align", "no digest": "grading digest"}
        with pytest.raises(InputError, match=messages[cause]):
            _proposal(root, training, out, training_questions=None if cause == "implicit path" else snapshot)
        assert calls == []
        assert not out.exists()
        return

    monkeypatch.setattr(sys, "argv", [
        "dokimi", "skill", "propose", str(root), "--training", str(training), "--training-questions", str(snapshot),
        "--out-dir", str(out), "--skillopt-python", sys.executable, "--model", "openai/gpt-6.1-sol",
    ])
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")) as fake:
        main()
    assert [example["id"] for example in calls[0]["examples"]] == ["first"]
    assert "Explain how to set up the queue" in fake.prompts[0]
    assert "Already covered requirement" not in fake.prompts[0]
    assert "Private full reference" not in fake.prompts[0]
    assert "Private queue reference" not in fake.prompts[0]
    assert "Private match target" not in fake.prompts[0]
    assert "(--private-[a-z]+)" not in fake.prompts[0]
    assert "--private-approved" not in fake.prompts[0]
    assert "not in source: --private-unknown" in fake.prompts[0]


@pytest.mark.parametrize("results", [None, [], [{"type": "judge", "passed": False}]])
def test_failed_pilot_needs_aligned_results(results):
    """docs/features/skills.md requires the matching reference checks before sending feedback."""
    grading = {"checks": [{"type": "judge"}, {"type": "judge"}]}
    score = SimpleNamespace(raw={"checks": results})
    with pytest.raises(InputError, match="do not align"):
        skillopt._failed_checks(score, grading)


@pytest.mark.parametrize(("check", "expected"), [
    ({"type": "judge", "criterion": "Tells the user to reopen immediately", "negate": True},
     {"type": "judge", "criterion": "Tells the user to reopen immediately", "negate": True}),
    ({"type": "judge", "criterion": "Private expected output", "native": "expected_output"}, {"type": "judge"}),
])
def test_reference_feedback_keeps_polarity_and_omits_imported_answers(check, expected):
    score = SimpleNamespace(raw={"checks": [{"type": "judge", "passed": False, "score": 0}]})
    feedback = json.loads(skillopt._failed_checks(score, {"checks": [check]}))
    assert feedback["failed_checks"][0]["check"] == expected


def test_only_counted_failures_enter_pilot_feedback():
    """Only a failed criterion contributing to the reference verdict belongs in a proposal."""
    counted = {"type": "judge", "criterion": "Required"}
    grading = {"checks": [counted, {"type": "judge", "criterion": "Optional", "weight": 0}]}
    score = SimpleNamespace(raw={"checks": [
        {"type": "judge", "passed": False, "score": 0},
        {"type": "judge", "passed": False, "score": 0, "weight": 0},
    ]})
    assert json.loads(skillopt._failed_checks(score, grading)) == {
        "failed_checks": [{"check": counted, "score": 0, "detail": ""}]
    }
    score.raw["checks"][0]["passed"] = True
    with pytest.raises(InputError, match="no failed checks"):
        skillopt._failed_checks(score, grading)


def test_duplicate_inline_answer_cannot_reuse_a_single_training_question(inputs, tmp_path, monkeypatch):
    """The matching snapshot in docs/features/skills.md must account for every answer."""
    root, training, out, artifact = inputs
    row = artifact["answers"][0]
    row["scores"] = artifact.pop("evaluations")[0]["scores"]
    artifact["answers"] = [row, row]
    artifact["total_questions"] = 2
    questions = [{"id": row["question_id"], "question": row["question_text"],
                  "grading": {"checks": [{"type": "judge", "criterion": "Explain how to set up the queue"}]}}]
    artifact["reference_scoring"] = {"questions_sha256": questions_digest(questions)}
    snapshot = tmp_path / "questions.json"
    snapshot.write_text(json.dumps(questions), encoding="utf-8")
    training.write_text(json.dumps(artifact), encoding="utf-8")
    calls = _worker(monkeypatch)
    with llm.use_adapter(llm.FakeAdapter("optimizer reply")), pytest.raises(InputError, match="exact question IDs and text"):
        _proposal(root, training, out, training_questions=snapshot)
    assert calls == []
    assert not out.exists()


@pytest.mark.parametrize("result", [
    {"type": "match", "passed": False},
    {"type": "judge", "passed": False, "weight": 0.5},
    None,
])
def test_pilot_result_must_match_both_type_and_weight(result):
    """A failed score must refer to the same check as the training snapshot."""
    score = SimpleNamespace(raw={"checks": [result]})
    with pytest.raises(InputError, match="do not align"):
        skillopt._failed_checks(score, {"checks": [{"type": "judge"}]})


def test_pilot_feedback_preserves_unicode_and_ignores_unsupported_checks():
    """SkillOpt reads the feedback string directly as a model message."""
    criterion = "Show the limit in µs"
    grading = {"checks": [{"type": "unsupported"}, {"type": "judge", "criterion": criterion}]}
    score = SimpleNamespace(raw={"checks": [
        {"type": "unsupported", "passed": False, "score": 0},
        {"type": "judge", "passed": False, "score": 0},
    ]})
    feedback = skillopt._failed_checks(score, grading)
    assert criterion in feedback
    assert [item["check"]["type"] for item in json.loads(feedback)["failed_checks"]] == ["judge"]
