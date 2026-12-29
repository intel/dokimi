# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import sys
from pathlib import Path

import pytest

from dokimi import llm
from dokimi.cli import main
from dokimi.commands import visibility, visibility_review_run, visibility_score
from dokimi.commands.tasks_checkpoint import locked_run
from dokimi.metrics.usage import UsageRecord
from dokimi.visibility_workflow import artifact_digest


FIXTURES = Path(__file__).parent / 'fixtures' / 'artifacts'
SECRET = 'PRIVATE-review-756b'
PROMPT = 'PRIVATE-prompt-064c'
SCENARIO_VERDICT = json.dumps(dict(intent_id='cluster', realistic=True, grounded=True, valid_control=True,
                                   measurable_usage=True, reason=SECRET))
QUESTION_VERDICT = json.dumps(dict(intent_id='cluster', realistic=True, grounding='supported',
                                   valid_control=None, reason=SECRET))


@pytest.fixture
def review_inputs(tmp_path, monkeypatch):
    scenarios = json.loads((FIXTURES / 'visibility_scenarios.v1.json').read_text())
    reference = json.loads((FIXTURES / 'visibility_intents.v1.json').read_text())
    reference['product'] = scenarios['product']
    scenarios['scenarios'] = [
        dict(scenarios['scenarios'][0], scenario_id=f'scenario-{i}', discovery_prompt=f'Prompt {i} {PROMPT}')
        for i in range(10)
    ]
    scenarios_file = tmp_path / 'scenarios.json'
    reference_file = tmp_path / 'reference.json'
    scenarios_file.write_text(json.dumps(scenarios), encoding='utf-8')
    reference_file.write_text(json.dumps(reference), encoding='utf-8')
    monkeypatch.setattr(visibility_review_run, 'list_cost_usd', lambda *_: .02)
    return scenarios_file, reference_file


@pytest.fixture
def question_inputs(tmp_path):
    questions = tmp_path / 'questions.json'
    reference = tmp_path / 'question-reference.json'
    questions.write_bytes((FIXTURES / 'visibility_questions.v1.json').read_bytes())
    catalog = json.loads((FIXTURES / 'visibility_intents.v1.json').read_text())
    reference.write_text(json.dumps(dict(catalog, product='demo')), encoding='utf-8')
    return questions, reference


def cli(monkeypatch, *argv):
    monkeypatch.setattr(sys, 'argv', ['dokimi', 'visibility', *map(str, argv)])
    try:
        main()
    except SystemExit as exc:
        return exc.code
    return 0


def review_cli(monkeypatch, files, out, *options):
    return cli(monkeypatch, 'review', files[0], '--intents', files[1], '--out', out, '--json',
               '--model', 'openai/fake-first', '--judge', 'openai/fake-second', *options)


def question_cli(monkeypatch, files, out, *options):
    return cli(monkeypatch, 'review-questions', files[0], '--intents', files[1], '--out', out, '--json',
               '--model', 'openai/fake-first', '--judge', 'openai/fake-second', *options)


def fake_responder(reply=SCENARIO_VERDICT, cost=.01):
    return llm.FakeAdapter(respond=lambda _: llm.Reply(reply, UsageRecord(cost_usd=cost)))


def test_twenty_attempts_across_resumes(review_inputs, tmp_path, monkeypatch, capsys):
    out, checkpoint = tmp_path / 'out.json', tmp_path / 'private'
    adapter = fake_responder()
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, out, '--checkpoint', checkpoint, '--max-calls', 12) == 3
        assert len(adapter.requests) == 12
        first = json.loads(capsys.readouterr().out)
        assert first['status'] == 'budget_stopped' and first['cost']['calls'] == 12
        assert first['data']['review_run']['completed'] == 6
        assert first['data']['summary']['coverage'] is None

        assert review_cli(monkeypatch, review_inputs, out, '--checkpoint', checkpoint,
                          '--resume', '--max-calls', 12) == 3
        assert len(adapter.requests) == 12
        assert json.loads(capsys.readouterr().out)['cost']['spent_usd'] == .12

        assert review_cli(monkeypatch, review_inputs, out, '--checkpoint', checkpoint,
                          '--resume', '--max-calls', 20) == 0
        assert len(adapter.requests) == 20
        final = json.loads(capsys.readouterr().out)
        assert final['cost']['calls'] == 20 and final['cost']['spent_usd'] == .20
        assert final['data']['review_run']['completed'] == 10
        assert final['data']['summary']['coverage'] == 1
        reused = json.loads(out.read_text())['results'][:6]
        assert all(row['reason'] == row['second_review']['reason'] == SECRET for row in reused)
        assert final['data']['scenarios_sha256'] == artifact_digest(json.loads(review_inputs[0].read_text()))
    journal = json.loads((checkpoint / 'review-checkpoint.json').read_text())
    contents = json.dumps(journal)
    assert len(journal['attempts']) == 20 and PROMPT not in contents and 'cluster' not in contents
    assert {row['status'] for row in journal['attempts']} == {'complete'}


def test_bounded_review_disables_litellm_and_sdk_retries(review_inputs, tmp_path, monkeypatch, capsys):
    import litellm

    requests = []

    def completion(**kwargs):
        requests.append(kwargs)
        raise TimeoutError()

    monkeypatch.setattr(litellm, 'completion', completion)
    monkeypatch.setenv('OPENAI_API_KEY', 'fixture')
    assert cli(monkeypatch, 'review', '--help') == 0
    help_text = ' '.join(capsys.readouterr().out.split())
    assert '800 output tokens' in help_text and 'disable automatic retries' in help_text
    assert review_cli(monkeypatch, review_inputs, tmp_path / 'out.json', '--max-calls', 1) == 3
    assert len(requests) == 1 and requests[0]['max_tokens'] == 800
    assert requests[0]['num_retries'] == requests[0]['max_retries'] == 0
    assert json.loads(capsys.readouterr().out)['cost']['calls'] == 1


def test_dry_run_and_deterministic_judge_sampling(review_inputs, tmp_path, monkeypatch, capsys):
    out = tmp_path / 'new' / 'out.json'
    checkpoint = tmp_path / 'checkpoint'
    adapter = fake_responder()
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, out, '--checkpoint', checkpoint,
                          '--dry-run', '--judge-fraction', .3, '--judge-seed', 7) == 0
        estimate = json.loads(capsys.readouterr().out)['data']
        assert estimate['planned_calls'] == 13 and estimate['selected'] == 3
        assert estimate['max_request_bytes'] > 0 and estimate['prompt_tokens_estimate'] > 0
        assert not out.parent.exists() and not checkpoint.exists() and adapter.requests == []
        first = None
        for _ in range(2):
            adapter.requests.clear()
            assert review_cli(monkeypatch, review_inputs, out, '--judge-fraction', .3, '--judge-seed', 7) == 0
            second = [llm.prompt_text(request) for request in adapter.requests if request.model == 'fake-second']
            assert len(second) == 3 and len(adapter.requests) == 13
            if first is not None:
                assert first == second
            first = second
            metadata = json.loads(capsys.readouterr().out)['data']['review_run']
            assert metadata['total'] == 10 and metadata['selected'] == metadata['completed'] == 3


@pytest.mark.parametrize(('fraction', 'selected'), [('0.07', 7), ('0.07000000000000001', 8), ('1e-20', 1)])
def test_second_judge_sample_ceil_uses_decimal_fraction(
        fraction, selected, review_inputs, tmp_path, monkeypatch, capsys):
    scenarios = json.loads(review_inputs[0].read_text())
    scenarios['scenarios'] = [
        dict(scenarios['scenarios'][0], scenario_id=f'scenario-{i}', discovery_prompt=f'Prompt {i}')
        for i in range(100)
    ]
    review_inputs[0].write_text(json.dumps(scenarios), encoding='utf-8')
    adapter = fake_responder()
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, tmp_path / 'out.json',
                          '--dry-run', '--judge-fraction', fraction) == 0
    estimate = json.loads(capsys.readouterr().out)['data']
    assert estimate['selected'] == selected and estimate['planned_calls'] == 100 + selected
    assert adapter.requests == []


def test_currency_refusal_and_per_attempt_cost(review_inputs, tmp_path, monkeypatch, capsys):
    out = tmp_path / 'out.json'
    adapter = fake_responder(cost=.011)
    monkeypatch.setattr(visibility_review_run, 'list_cost_usd', lambda *_: None)
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, out, '--max-usd', .04) == 3
        assert adapter.requests == [] and not out.exists()
        assert json.loads(capsys.readouterr().out)['cost']['calls'] == 0
        monkeypatch.setattr(visibility_review_run, 'list_cost_usd', lambda *_: .02)
        assert review_cli(monkeypatch, review_inputs, out, '--max-usd', .04) == 3
        assert len(adapter.requests) == 2
        assert json.loads(capsys.readouterr().out)['cost']['spent_usd'] == .022


def test_checkpoint_can_resume_after_currency_cap_stops_first_attempt(question_inputs, tmp_path, monkeypatch, capsys):
    """The visibility guide allows resuming with a raised cap and the same inputs."""
    out, checkpoint = tmp_path / 'out.json', tmp_path / 'private'
    monkeypatch.setattr(visibility_review_run, 'list_cost_usd', lambda *_: .02)
    adapter = fake_responder(QUESTION_VERDICT)
    with llm.use_adapter(adapter):
        assert question_cli(monkeypatch, question_inputs, out, '--checkpoint', checkpoint, '--max-usd', .001) == 3
        assert adapter.requests == []
        assert json.loads(capsys.readouterr().out)['cost']['calls'] == 0
        assert question_cli(monkeypatch, question_inputs, out, '--checkpoint', checkpoint,
                            '--resume', '--max-usd', 5) == 0
        assert len(adapter.requests) == 2


def test_retry_invalid_verdict_and_refuse_changed_run_or_other_writer(review_inputs, tmp_path, monkeypatch, capsys):
    out, checkpoint = tmp_path / 'out.json', tmp_path / 'private'
    malformed = llm.FakeAdapter(llm.Reply(SECRET, UsageRecord(cost_usd=.01)))
    options = ['--checkpoint', checkpoint, '--max-calls', 1]
    with llm.use_adapter(malformed):
        assert review_cli(monkeypatch, review_inputs, out, *options) == 3
        assert json.loads(capsys.readouterr().out)['cost']['calls'] == 1
    journal_file = checkpoint / 'review-checkpoint.json'
    row = json.loads(journal_file.read_text())['attempts'][0]
    assert row['status'] == 'malformed_verdict' and row['verdict'] is None and row['cost_usd'] == .01
    assert SECRET not in journal_file.read_text()

    adapter = fake_responder()
    with llm.use_adapter(adapter):
        with locked_run(checkpoint):
            assert review_cli(monkeypatch, review_inputs, out, *options, '--resume') == 2
        assert review_cli(monkeypatch, review_inputs, out, *options) == 2
        assert review_cli(monkeypatch, review_inputs, out, *options, '--resume', '--judge', 'openai/new') == 2
        assert review_cli(monkeypatch, review_inputs, out, *options, '--resume', '--judge-seed', 9) == 2
        assert adapter.requests == []
        assert review_cli(monkeypatch, review_inputs, out, '--checkpoint', checkpoint,
                          '--resume', '--max-calls', 2) == 3
        assert len(adapter.requests) == 1
    history = json.loads(journal_file.read_text())['attempts']
    assert history[0]['key'] == history[1]['key'] and history[1]['status'] == 'complete'


def test_question_cli_exports_decisions_and_keeps_costs_when_one_judge_fails(
        question_inputs, tmp_path, monkeypatch, capsys, caplog):
    out, decisions = tmp_path / 'out.json', tmp_path / 'decisions.jsonl'
    adapter = llm.FakeAdapter(llm.Reply(QUESTION_VERDICT, UsageRecord(cost_usd=.01)), RuntimeError(SECRET))
    with llm.use_adapter(adapter):
        assert question_cli(monkeypatch, question_inputs, out, '--export-decisions', decisions) == 1
    captured = capsys.readouterr()
    assert 'Visibility judge request failed: RuntimeError' in caplog.text and SECRET not in caplog.text
    report = json.loads(captured.out)
    assert SECRET not in captured.out + captured.err
    assert report['cost']['calls'] == 2 and report['cost']['spent_usd'] == .01 and not report['cost']['priced']
    assert json.loads(decisions.read_text())['status'] == 'error'
    assert json.loads(out.read_text())['results'][0]['primary']['reason'] == SECRET


def test_question_review_writes_escaped_judge_reasons_on_resume(question_inputs, tmp_path, monkeypatch, capsys):
    report, checkpoint, decisions = tmp_path / 'out.json', tmp_path / 'private', tmp_path / 'decisions.jsonl'
    reason = 'Missing a constraint \ud83d'
    reply = json.dumps(dict(json.loads(QUESTION_VERDICT), reason=reason))
    adapter = fake_responder(reply)
    options = ['--checkpoint', checkpoint, '--export-decisions', decisions]
    with llm.use_adapter(adapter):
        assert question_cli(monkeypatch, question_inputs, report, *options) == 0
        initial_results = json.loads(report.read_text(encoding='utf-8'))['results']
        initial_decisions = decisions.read_bytes()
        calls = len(adapter.requests)
        assert calls == 2
        assert question_cli(monkeypatch, question_inputs, report, *options, '--resume') == 0
        assert len(adapter.requests) == calls
    assert json.loads(report.read_text(encoding='utf-8'))['results'] == initial_results
    assert decisions.read_bytes() == initial_decisions
    result = initial_results[0]
    assert result['primary']['reason'] == result['secondary']['reason'] == reason
    assert 'Missing a constraint' not in capsys.readouterr().out


@pytest.mark.parametrize('questions', [False, True])
def test_checkpoint_lock_covers_report_publication(
        questions, review_inputs, question_inputs, tmp_path, monkeypatch, capsys):
    report, checkpoint, decisions = tmp_path / 'out.json', tmp_path / 'private', tmp_path / 'decisions.jsonl'
    adapter = fake_responder(QUESTION_VERDICT if questions else SCENARIO_VERDICT)
    runner, inputs = (question_cli, question_inputs) if questions else (review_cli, review_inputs)
    options = ['--checkpoint', checkpoint]
    if questions:
        options += ['--export-decisions', decisions]
    interleaved = []

    def resume_before_publication():
        if interleaved:
            return
        interleaved.append(None)
        with monkeypatch.context() as other:
            interleaved[0] = runner(other, inputs, report, *options, '--resume', '--max-calls', 20)

    if questions:
        save_private = visibility_review_run.write_private

        def publish_decisions(path, text, **kwargs):
            if path == decisions:
                resume_before_publication()
            save_private(path, text, **kwargs)

        monkeypatch.setattr(visibility_review_run, 'write_private', publish_decisions)
    else:
        save_scenario = visibility._save_scenario_review

        def publish_scenarios(*args):
            resume_before_publication()
            return save_scenario(*args)

        monkeypatch.setattr(visibility, '_save_scenario_review', publish_scenarios)

    with llm.use_adapter(adapter):
        assert runner(monkeypatch, inputs, report, *options, '--max-calls', 1) == 3
        assert interleaved == [2]
        captured = capsys.readouterr()
        assert 'visibility review checkpoint is in use' in captured.out + captured.err
        assert len(adapter.requests) == 1
        assert runner(monkeypatch, inputs, report, *options, '--resume', '--max-calls', 20) == 0
    assert json.loads(report.read_text(encoding='utf-8'))['summary']['errors'] == 0
    if questions:
        assert json.loads(decisions.read_bytes())['status'] == 'matched'


def test_failed_request_resumes_with_remaining_usd(question_inputs, tmp_path, monkeypatch, capsys):
    questions, reference = question_inputs
    data = json.loads(questions.read_text())
    data['questions'] = [dict(data['questions'][0], id=f'q{i}', text=f'Question {i}?') for i in range(4)]
    questions.write_text(json.dumps(data), encoding='utf-8')
    monkeypatch.setattr(visibility_review_run, 'list_cost_usd', lambda *_: .02)
    args = ['review-questions', questions, '--intents', reference, '--out', tmp_path / 'out.json',
            '--model', 'openai/fake-first', '--checkpoint', tmp_path / 'private', '--json']
    first = llm.FakeAdapter(llm.Reply(QUESTION_VERDICT, UsageRecord(cost_usd=.01)), RuntimeError('rate limit'))
    with llm.use_adapter(first):
        assert cli(monkeypatch, *args, '--max-usd', 5) == 3
    assert len(first.requests) == 2
    capsys.readouterr()

    adapter = fake_responder(QUESTION_VERDICT)
    with llm.use_adapter(adapter):
        # The first charge, failed reservation and next request together need $0.05.
        assert cli(monkeypatch, *args, '--resume', '--max-usd', .04) == 3
        assert adapter.requests == []
        capsys.readouterr()
        assert cli(monkeypatch, *args, '--resume', '--max-usd', 5) == 0
        assert len(adapter.requests) == 3
    resumed = json.loads(capsys.readouterr().out)
    assert resumed['cost']['calls'] == 5 and resumed['cost']['spent_usd'] == .04
    assert not resumed['cost']['priced'] and resumed['data']['review_run']['unknown_cost_calls'] == 1


def test_interrupted_reservation_is_charged_to_call_cap(review_inputs, tmp_path, monkeypatch, capsys):
    out, checkpoint = tmp_path / 'out.json', tmp_path / 'private'
    with llm.use_adapter(llm.FakeAdapter(KeyboardInterrupt())):
        with pytest.raises(KeyboardInterrupt):
            review_cli(monkeypatch, review_inputs, out, '--checkpoint', checkpoint, '--max-calls', 1)
    journal = json.loads((checkpoint / 'review-checkpoint.json').read_text())
    assert journal['attempts'][0]['status'] == 'reserved'
    assert journal['attempts'][0]['cost_usd'] is None
    assert not out.exists()

    adapter = fake_responder()
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, out, '--checkpoint', checkpoint,
                          '--resume', '--max-calls', 1) == 3
    assert adapter.requests == []
    summary = json.loads(capsys.readouterr().out)
    assert summary['cost']['calls'] == 1 and not summary['cost']['priced']
    assert summary['data']['review_run']['unknown_cost_calls'] == 1


@pytest.mark.parametrize('legacy', [False, True])
def test_interrupted_reservation_can_resume_with_remaining_usd(
        legacy, review_inputs, tmp_path, monkeypatch, capsys):
    out, checkpoint = tmp_path / 'out.json', tmp_path / 'private'
    options = ['--checkpoint', checkpoint]
    with llm.use_adapter(llm.FakeAdapter(KeyboardInterrupt())):
        with pytest.raises(KeyboardInterrupt):
            review_cli(monkeypatch, review_inputs, out, *options, '--max-usd', .04)
    journal_path = checkpoint / 'review-checkpoint.json'
    journal = json.loads(journal_path.read_text())
    if legacy:
        journal['attempts'][0].pop('reserved_usd', None)
        journal_path.write_text(json.dumps(journal), encoding='utf-8')
    else:
        # The preceding attempt keeps its original reservation if the price changes.
        monkeypatch.setattr(visibility_review_run, 'list_cost_usd', lambda *_: .015)

    adapter = fake_responder()
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, out, *options, '--resume', '--max-usd', .03) == 3
        assert adapter.requests == []
        blocked = json.loads(capsys.readouterr().out)
        assert 'reached its currency cap' in blocked['limits'][0]['text']
        assert review_cli(monkeypatch, review_inputs, out, *options, '--resume', '--max-usd', .04) == 3
        assert len(adapter.requests) == 1
    resumed = json.loads(capsys.readouterr().out)
    assert resumed['cost']['calls'] == 2 and resumed['cost']['spent_usd'] == .01
    assert not resumed['cost']['priced'] and resumed['data']['review_run']['unknown_cost_calls'] == 1


@pytest.mark.parametrize('question_review', [False, True])
def test_settlement_write_failure_reports_paid_attempt(
        question_review, review_inputs, question_inputs, tmp_path, monkeypatch, capsys):
    runner, files, reply = ((question_cli, question_inputs, QUESTION_VERDICT) if question_review else
                            (review_cli, review_inputs, SCENARIO_VERDICT))
    checkpoint = tmp_path / 'checkpoint'
    output = tmp_path / 'report.json'
    persist = visibility_score.write_text_atomic
    writes = []

    def fail_settlement(path, text, **kwargs):
        writes.append(path)
        if len(writes) == 2:
            raise OSError('disk full')
        persist(path, text, **kwargs)

    monkeypatch.setattr(visibility_score, 'write_text_atomic', fail_settlement)
    adapter = fake_responder(reply)
    with llm.use_adapter(adapter):
        assert runner(monkeypatch, files, output, '--checkpoint', checkpoint, '--max-usd', .04) == 2
    assert len(adapter.requests) == 1 and len(writes) == 2
    captured = capsys.readouterr()
    cost = json.loads(captured.out)['cost']
    assert cost['calls'] == 1 and cost['spent_usd'] == .01 and cost['cap_usd'] == .04
    assert '--checkpoint: cannot write output' in captured.out + captured.err
    assert SECRET not in captured.out + captured.err and not output.exists()
    journal = json.loads((checkpoint / 'review-checkpoint.json').read_text())
    assert journal['attempts'][0]['status'] == 'reserved'


@pytest.mark.parametrize(('question_review', 'flag', 'output_name', 'other_name'), [
    (False, '--checkpoint', 'report', 'report'),
    (False, '--checkpoint', 'report', 'report/nested'),
    (True, '--checkpoint', 'report', 'report'),
    (True, '--checkpoint', 'report', 'report/nested'),
    (True, '--export-decisions', 'report', 'report/decisions.jsonl'),
    (True, '--export-decisions', 'report/report.json', 'report'),
])
def test_review_refuses_file_path_ancestry_before_model_calls(
        question_review, flag, output_name, other_name, review_inputs, question_inputs, tmp_path, monkeypatch, capsys):
    runner, files, reply = ((question_cli, question_inputs, QUESTION_VERDICT) if question_review else
                            (review_cli, review_inputs, SCENARIO_VERDICT))
    adapter = fake_responder(reply)
    with llm.use_adapter(adapter):
        assert runner(monkeypatch, files, tmp_path / output_name, flag, tmp_path / other_name) == 2
    assert adapter.requests == []
    captured = capsys.readouterr()
    assert json.loads(captured.out)['cost']['calls'] == 0 and SECRET not in captured.out + captured.err
    assert not (tmp_path / 'report').exists()


@pytest.mark.parametrize('flag', ['--checkpoint', '--export-decisions'])
def test_bad_question_review_path_names_the_option(flag, question_inputs, tmp_path, monkeypatch, capsys):
    blocked = tmp_path / 'blocked'
    if flag == '--checkpoint':
        blocked.touch()
    else:
        blocked.mkdir()
    adapter = fake_responder(QUESTION_VERDICT)
    with llm.use_adapter(adapter):
        assert question_cli(monkeypatch, question_inputs, tmp_path / 'out.json', flag, blocked) == 2
    captured = capsys.readouterr()
    assert f'{flag}: cannot use output path' in captured.out + captured.err
    assert adapter.requests == []


def test_zero_price_is_usable_with_currency_cap(review_inputs, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(visibility_review_run, 'list_cost_usd', lambda *_: 0)
    adapter = fake_responder(cost=0)
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, tmp_path / 'out.json', '--max-usd', .01) == 0
    assert len(adapter.requests) == 20
    cost = json.loads(capsys.readouterr().out)['cost']
    assert cost['priced'] and cost['calls'] == 20 and cost['spent_usd'] == 0


def test_zero_second_judge_fraction_is_invalid(review_inputs, tmp_path, monkeypatch, capsys):
    output = tmp_path / 'out.json'
    adapter = fake_responder()
    with llm.use_adapter(adapter):
        assert review_cli(monkeypatch, review_inputs, output, '--judge-fraction', 0) == 2
    assert adapter.requests == [] and not output.exists()
    assert json.loads(capsys.readouterr().out)['cost']['calls'] == 0
