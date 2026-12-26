# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`content novelty analyze` stopped by --max-usd keeps what it paid for, beside the finished file.

The cap is hit in extraction, in the faithfulness check, in the measurement and in the paid
classify stage; each leaves ``<out stem>.partial.json`` with ``status: partial``, the extracted
atoms and, once measured, the probe answers. A finished ``novelty.json`` is never replaced, and
every reader of one refuses the partial file.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from dokimi.artifacts import load_artifact, validate_artifact
from dokimi.cli import build_parser
from dokimi.metrics.usage import UsageRecord
from dokimi.novelty import cost as novelty_cost
from dokimi.novelty.analyze import AnalyzeConfig, analyze, load_artifact_text
from dokimi.novelty.client import LLMClient, SpendCap
from dokimi.files import InputError
from tests.cli_paths import novelty_argv
from tests.test_novelty_analyze import SKILL, _scripted

ROWS = "\n\n".join(f"Setting number {i} defaults to {i * 10}." for i in range(1, 201)) + "\n"


def _priced(cost_of):
    """The scripted model of ``test_novelty_analyze``, each reply billed ``cost_of(prompt)``."""
    base = _scripted("informed")

    def transport(prompt, system=None):
        reply, _usage = base(prompt, system)
        return reply, UsageRecord(cost_usd=cost_of(prompt))

    return transport


def _clients(cost_of, limit=1.0):
    cap = SpendCap(limit_usd=limit)
    transport = _priced(cost_of)
    return tuple(LLMClient(model=f"{role}-m", role=role, transport=transport, cap=cap)
                 for role in ("extractor", "answerer", "judge"))


def _skill(tmp_path):
    path = tmp_path / "accel-tuning" / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SKILL, encoding="utf-8")
    return path


def _run(tmp_path, cost_of, limit=1.0, **options):
    path = _skill(tmp_path)
    kind, name, description, frontmatter, body = load_artifact_text(f"skill:{path}")
    config = AnalyzeConfig(artifact_ref=f"skill:{path}", artifact_kind=kind, name=name,
                           description=description, frontmatter=frontmatter, concurrency=1,
                           **options)
    extractor, answerer, judge = _clients(cost_of, limit)
    return analyze(body, config, extractor=extractor, answerer=answerer, judge=judge)


def _free(prompt):
    return 0.0


def _answers_cost(prompt):
    # Each probe answer is 0.6 USD under a 1.00 cap: two fit, the third is refused.
    return 0.6 if prompt.startswith(("Reference material:", "Question:")) else 0.0


def _after(marker):
    """The call that carries ``marker`` spends the whole cap; the next call, whoever's, is refused."""
    return lambda prompt: 100.0 if marker in prompt else 0.0


def test_a_finished_analyze_has_no_partial_marker(tmp_path):
    result = _run(tmp_path, _free)
    assert result.partial is None
    assert "status" not in result.artifact and "partial" not in result.artifact


def test_a_record_without_status_still_needs_its_summaries(tmp_path):
    from dokimi.artifacts import ArtifactValidationError

    record = dict(_run(tmp_path, _answers_cost).artifact)
    del record["status"], record["partial"]
    with pytest.raises(ArtifactValidationError, match="'paired' is a required property"):
        validate_artifact("novelty", record)


def test_a_cap_in_measurement_keeps_the_atoms_and_the_answers_paid_for(tmp_path):
    result = _run(tmp_path, _answers_cost)
    record = result.artifact
    assert record["status"] == "partial"
    assert record["partial"]["stage"] == "measurement" and record["partial"]["reason"] == "spend_cap"
    assert record["partial"]["calls_done"] == 2 and record["partial"]["calls_planned"] > 2
    # The cap spent on the second answer, so the judge's call for it was refused: kept ungraded.
    assert re.fullmatch(r"--max-usd stopped the probes with 2 of \d+ answers; 1 of them not graded",
                        record["partial"]["message"])
    assert "spend cap reached" in record["partial"]["cause"]
    assert len(record["extracted_atoms"]) == 2 and record["atoms"]["n"] == 2
    assert len(record["runs"]) == 2 and all(run["verdict"] for run in record["runs"])
    assert record["probes"]["n_probes"] > 0 and record["source_spans"]
    # Nothing summarises the uneven arms: no paired figures, no views.
    assert not {"paired", "k0", "arms", "views", "shortening"} & set(record)
    # What the stopped run paid and how it was configured are kept for its rerun to compare.
    assert (record["cost"]["usd"], record["cost"]["llm_calls"]) == (1.2, 9)
    assert record["run_config"]["prompts_sha256"] and record["atoms"]["sampling"] == "full"
    assert record["atoms"]["faithfulness"]
    validate_artifact("novelty", record)


def test_a_capped_run_stopped_in_measurement_counts_the_probed_sample_as_a_finished_one_does(tmp_path):
    stopped = _run(tmp_path, _answers_cost, max_atoms=1).artifact
    finished = _run(tmp_path, _free, max_atoms=1).artifact
    assert stopped["partial"]["stage"] == "measurement"
    assert len(stopped["extracted_atoms"]) == 2
    assert stopped["atoms"]["sampling"] == finished["atoms"]["sampling"] == "cap-spread:1"
    assert stopped["atoms"]["n"] == finished["atoms"]["n"] == 1
    assert stopped["atoms"]["n_probed"] == 1


def test_a_cap_in_the_need_graph_counts_the_sample_not_the_extraction(tmp_path):
    record = _run(tmp_path, lambda prompt: None if "TASK NAME:" in prompt else 0.0,
                  max_atoms=1).artifact
    assert record["partial"]["stage"] == "need_graph"
    assert (record["atoms"]["n"], len(record["extracted_atoms"])) == (1, 2)


def test_a_cap_after_the_wordings_keeps_every_probe_before_the_first_answer(tmp_path):
    record = _run(tmp_path, _after("Rewrite each statement below")).artifact
    assert record["partial"]["stage"] == "measurement" and record["partial"]["calls_done"] == 0
    assert record["runs"] == []
    items = record["probes"]["items"]
    assert len(items) == record["probes"]["n_probes"] > 0
    assert all(item["question"] and item["expected"] and item["atom_id"] for item in items)
    assert {"paraphrase", "reversal"} <= {item["kind"] for item in items}
    validate_artifact("novelty", record)


def test_a_cap_between_the_two_wording_calls_keeps_the_paraphrases_already_paid_for(tmp_path):
    record = _run(tmp_path, _after("Reword each question")).artifact
    assert record["partial"]["stage"] == "probes" and record["partial"]["reason"] == "spend_cap"
    items = record["probes"]["items"]
    kinds = {item["kind"] for item in items}
    assert kinds == {"direct", "paraphrase"}
    assert len(items) == record["probes"]["n_probes"]
    assert record["probes"]["by_kind"]["paraphrase"]["kept"] > 0
    assert "reversal" not in record["probes"]["by_kind"]
    validate_artifact("novelty", record)


@pytest.mark.parametrize("marker, kind", [("Reword each question", "paraphrase"),
                                          ("Rewrite each statement below", "reversal")])
def test_a_no_price_wording_call_keeps_the_wordings_its_reply_carried(tmp_path, marker, kind):
    record = _run(tmp_path, lambda prompt: None if marker in prompt else 0.0).artifact
    assert record["partial"]["stage"] == "probes" and record["partial"]["reason"] == "no_price"
    items = record["probes"]["items"]
    assert kind in {item["kind"] for item in items}
    assert record["probes"]["by_kind"][kind]["kept"] > 0
    assert len(items) == record["probes"]["n_probes"]
    validate_artifact("novelty", record)


@pytest.mark.parametrize("marker, kind", [("Reword each question", "paraphrase"),
                                          ("Rewrite each statement below", "reversal")])
def test_a_no_price_wording_reply_that_is_not_json_keeps_no_wording_and_still_stops(tmp_path, marker, kind):
    base = _scripted("informed")

    def transport(prompt, system=None):
        if marker in prompt:
            return "Sorry, I cannot do that.", UsageRecord(cost_usd=None)
        reply, _usage = base(prompt, system)
        return reply, UsageRecord(cost_usd=0.0)

    cap = SpendCap(limit_usd=1.0)
    path = _skill(tmp_path)
    art_kind, name, description, frontmatter, body = load_artifact_text(f"skill:{path}")
    config = AnalyzeConfig(artifact_ref=f"skill:{path}", artifact_kind=art_kind, name=name,
                           description=description, frontmatter=frontmatter, concurrency=1)
    extractor, answerer, judge = (LLMClient(model=f"{role}-m", role=role, transport=transport, cap=cap)
                                  for role in ("extractor", "answerer", "judge"))
    record = analyze(body, config, extractor=extractor, answerer=answerer, judge=judge).artifact
    assert record["partial"]["stage"] == "probes" and record["partial"]["reason"] == "no_price"
    # The reply carried no array: the stop is still raised, no wording of that kind is kept, and
    # each atom asked for is tallied as a rejected (empty) wording.
    assert kind not in {item["kind"] for item in record["probes"]["items"]}
    tally = record["probes"]["by_kind"][kind]
    assert tally["kept"] == 0 and tally["generated"] == tally["rejected"] > 0
    assert tally["reasons"] == {"empty": tally["rejected"]}
    validate_artifact("novelty", record)


def test_a_cap_in_the_paid_classify_stage_keeps_the_complete_measurement(tmp_path):
    result = _run(tmp_path, _after("judge how it functions"))
    partial = result.artifact["partial"]
    assert partial["stage"] == "classify"
    assert partial["calls_done"] == partial["calls_planned"] == len(result.artifact["runs"]) > 0
    validate_artifact("novelty", result.artifact)


def test_a_cap_in_the_retention_oracle_is_named_attribution(tmp_path):
    # Carrier confirmation and shortening pay the retention oracle; a stop there is the attribution stage.
    result = _run(tmp_path, _after("Can the STATEMENT be recovered"))
    partial = result.artifact["partial"]
    assert partial["stage"] == "attribution" and partial["reason"] == "spend_cap"
    validate_artifact("novelty", result.artifact)


def test_a_cap_in_the_faithfulness_check_keeps_the_extracted_atoms(tmp_path):
    result = _run(tmp_path, _after("Does the source text below support"))
    record = result.artifact
    assert record["partial"]["stage"] == "verify"
    assert len(record["extracted_atoms"]) == 2 and "runs" not in record and "probes" not in record
    # The answerer and the judge made no call, which leaves the paid extraction's total known (#229).
    assert record["cost"]["usd"] == 100.0
    validate_artifact("novelty", record)


def test_a_cap_in_extraction_keeps_the_atoms_read_and_marks_the_rest_unread():
    def one_atom_per_span(prompt, system=None):
        rows = [{"statement": f"{sid} holds a default.", "question": f"What of {sid}?",
                 "answer": "a value", "kind": "proposition", "tags": [], "span_ids": [sid]}
                for sid in re.findall(r"^\[(s\d+)\]", prompt, flags=re.M)]
        return json.dumps(rows), UsageRecord(cost_usd=0.6)

    cap = SpendCap(limit_usd=1.0)
    extractor = LLMClient(model="e", role="extractor", transport=one_atom_per_span, cap=cap)
    idle = LLMClient(model="a", role="answerer", transport=one_atom_per_span, cap=cap)
    judge = LLMClient(model="j", role="judge", transport=one_atom_per_span, cap=cap)
    config = AnalyzeConfig(artifact_ref="text:rows", artifact_kind="text", concurrency=1,
                           seed=7, max_atoms=30)
    record = analyze(ROWS, config, extractor=extractor, answerer=idle, judge=judge).artifact
    assert record["partial"]["stage"] == "extraction"
    # The settings of the run are kept; the sample is not chosen yet, so `atoms` counts the
    # extracted atoms and says `none`.
    assert (record["run_config"]["seed"], record["run_config"]["max_atoms"]) == (7, 30)
    assert record["run_config"]["prompts_sha256"] and record["run_config"]["arms"]
    assert (record["atoms"]["n"], record["atoms"]["sampling"]) == (50, "none")
    assert (record["partial"]["spans_read"], record["partial"]["spans_total"]) == (50, 200)
    assert record["partial"]["cause"].startswith("spend cap reached: $1.20 of $1.00")
    assert len(record["extracted_atoms"]) == 50 and "runs" not in record
    assert len(record["extraction"]["unread_span_ids"]) == 150
    assert len(record["source_spans"]) == 200
    validate_artifact("novelty", record)


def test_a_call_with_no_price_stops_analyze_and_is_named_as_such(tmp_path):
    result = _run(tmp_path, lambda prompt: None)
    partial = result.artifact["partial"]
    assert partial["reason"] == "no_price" and "cause" not in partial
    assert partial["stage"] == "extraction"
    assert "no price is known" in partial["message"]
    validate_artifact("novelty", result.artifact)


def test_a_stop_in_the_need_graph_is_named_as_that_stage(tmp_path):
    record = _run(tmp_path, lambda prompt: None if "TASK NAME:" in prompt else 0.0).artifact
    assert record["partial"]["stage"] == "need_graph"
    assert record["partial"]["message"].startswith("analyze stopped at the need graph: ")
    validate_artifact("novelty", record)


# --- the command ---------------------------------------------------------------------------

def _command(tmp_path, monkeypatch, cost_of, *extra):
    """The command writing to ``run/novelty.json`` (--out): with --out-dir the run directory keeps the partial
    file (tests/test_novelty_analyze_run_directory.py)."""
    path = _skill(tmp_path)
    clients = _clients(cost_of)
    monkeypatch.setattr(novelty_cost, "clients", lambda args: clients)
    out_dir = tmp_path / "run"
    args = build_parser().parse_args([*novelty_argv("analyze"), "--artifact", f"skill:{path}",
                                      "--model", "m", "--out", str(out_dir / "novelty.json"), "--max-usd", "1",
                                      "--concurrency", "1", *extra])
    return args, out_dir


def test_the_command_writes_the_partial_file_beside_novelty_json_and_names_it(tmp_path, monkeypatch):
    monkeypatch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)
    args, out_dir = _command(tmp_path, monkeypatch, _answers_cost)
    with pytest.raises(SystemExit) as stop:
        args.func(args)
    assert stop.value.code == 3
    message = str(stop.value)
    partial = out_dir / "novelty.partial.json"
    assert f"the partial result is in {partial}" in message
    assert message.startswith("--max-usd stopped the probes with 2 of ")
    assert "spend cap reached" in message  # what was spent, from the cap itself
    assert "DOKIMI_RESPONSE_CACHE was not set on this run" in message
    assert sorted(path.name for path in out_dir.iterdir()) == ["novelty.partial.json"]
    record = json.loads(partial.read_text(encoding="utf-8"))
    assert record["status"] == "partial" and record["partial"]["stage"] == "measurement"
    validate_artifact("novelty", record)


def test_the_message_says_a_rerun_replays_the_paid_calls_when_the_cache_was_set(tmp_path,
                                                                              monkeypatch):
    (tmp_path / "cache").mkdir()  # the scripted transport bypasses the cache
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "cache"))
    args, _out_dir = _command(tmp_path, monkeypatch, _answers_cost)
    with pytest.raises(SystemExit, match="same DOKIMI_RESPONSE_CACHE: the calls already paid for "
                                         "replay at \\$0") as stop:
        args.func(args)
    assert stop.value.code == 3


def test_a_no_price_stop_does_not_advise_a_higher_cap(tmp_path, monkeypatch):
    (tmp_path / "cache").mkdir()  # the scripted transport bypasses the cache
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "cache"))
    args, _out_dir = _command(tmp_path, monkeypatch, lambda prompt: None)
    with pytest.raises(SystemExit) as stop:
        args.func(args)
    assert stop.value.code == 3
    message = str(stop.value)
    assert "Rerun with the model priced, or without --max-usd, and the same DOKIMI_RESPONSE_CACHE" \
        in message
    assert "higher --max-usd" not in message


def test_the_message_does_not_claim_a_replay_when_the_cache_variable_names_a_file(tmp_path,
                                                                               monkeypatch):
    not_a_directory = tmp_path / "cache-file"
    not_a_directory.write_text("x", encoding="utf-8")
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(not_a_directory))
    args, _out_dir = _command(tmp_path, monkeypatch, _answers_cost)
    with pytest.raises(SystemExit) as stop:
        args.func(args)
    assert stop.value.code == 3
    message = str(stop.value)
    assert "DOKIMI_RESPONSE_CACHE was not set on this run" in message
    assert "a rerun pays for these calls again" in message
    assert "already paid for replay" not in message


def _replay_hint(monkeypatch, cache):
    from dokimi.commands.novelty_budget import replay_hint

    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(cache))
    return replay_hint("spend_cap")


def test_no_replay_is_promised_when_the_cache_path_lies_under_a_file(tmp_path, monkeypatch):
    (tmp_path / "afile").write_text("x", encoding="utf-8")
    hint = _replay_hint(monkeypatch, tmp_path / "afile" / "cache")
    assert "already paid for replay" not in hint
    assert "could not be written, so a rerun pays for these calls again" in hint


@pytest.mark.skipif(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="a read-only directory is still writable here")
def test_no_replay_is_promised_when_the_cache_dir_is_read_only(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    cache.chmod(0o555)
    try:
        hint = _replay_hint(monkeypatch, cache)
    finally:
        cache.chmod(0o755)
    assert "already paid for replay" not in hint
    assert "a rerun pays for these calls again" in hint


def test_no_replay_is_promised_when_a_cache_write_failed_on_a_full_disk(tmp_path, monkeypatch):
    from dokimi import caching

    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(cache))

    def disk_full(fd, *args, **kwargs):  # the atomic write opens its tmp file with os.fdopen
        os.close(fd)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fdopen", disk_full)
    caching.store_response("k", "text", UsageRecord(cost_usd=0.5))
    monkeypatch.undo()
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(cache))
    assert os.access(cache, os.W_OK) and not list(cache.iterdir())  # the directory looks fine
    hint = _replay_hint(monkeypatch, cache)
    assert "already paid for replay" not in hint
    assert "a rerun pays for these calls again" in hint


def _through_the_cache(cost_of, limit, sent):
    """Three clients on the real ``LLM`` path (response cache included) over the scripted model;
    every prompt that reaches the model is appended to ``sent``."""
    from dokimi import llm

    base = _scripted("informed")

    def adapter(request):
        content = request.messages[-1]["content"]
        prompt = content if isinstance(content, str) else "".join(part["text"] for part in content)
        sent.append(prompt)
        reply, _usage = base(prompt, None)
        return llm.Reply(text=reply, usage=UsageRecord(cost_usd=cost_of(prompt)))

    cap = SpendCap(limit_usd=limit)
    clients = tuple(LLMClient(model=f"{role}-m", role=role, cap=cap)
                    for role in ("extractor", "answerer", "judge"))
    return cap, clients, llm.use_adapter(adapter)


def test_a_rerun_with_a_higher_cap_and_the_same_cache_replays_the_paid_calls_at_zero(
        tmp_path, monkeypatch):
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    path = _skill(tmp_path)
    kind, name, description, frontmatter, body = load_artifact_text(f"skill:{path}")
    config = AnalyzeConfig(artifact_ref=f"skill:{path}", artifact_kind=kind, name=name,
                           description=description, frontmatter=frontmatter, concurrency=1)

    first_sent: list[str] = []
    cap, (extractor, answerer, judge), adapter = _through_the_cache(_answers_cost, 1.0, first_sent)
    with adapter:
        stopped = analyze(body, config, extractor=extractor, answerer=answerer, judge=judge)
    assert stopped.partial and stopped.partial["reason"] == "spend_cap"
    assert first_sent and cap.spent_usd == pytest.approx(1.2)

    second_sent: list[str] = []
    cap, (extractor, answerer, judge), adapter = _through_the_cache(_answers_cost, 100.0, second_sent)
    with adapter:
        finished = analyze(body, config, extractor=extractor, answerer=answerer, judge=judge)
    assert finished.partial is None and "status" not in finished.artifact
    assert not set(first_sent) & set(second_sent)  # nothing paid for is asked again
    assert cap.spent_usd == pytest.approx(0.6 * sum(_answers_cost(p) > 0 for p in second_sent))
    assert finished.artifact["atoms"]["n"] == len(stopped.artifact["extracted_atoms"]) == 2


def test_a_partial_result_never_replaces_a_finished_novelty_json(tmp_path, monkeypatch):
    args, out_dir = _command(tmp_path, monkeypatch, _answers_cost)
    out_dir.mkdir()
    finished = out_dir / "novelty.json"
    finished.write_text('{"schema_version": "novelty.v1", "finished": true}', encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        args.func(args)
    assert stop.value.code == 3
    assert json.loads(finished.read_text(encoding="utf-8"))["finished"] is True
    assert json.loads((out_dir / "novelty.partial.json").read_text(encoding="utf-8"))["status"] \
        == "partial"
    assert not (out_dir / "novelty.md").exists()


def test_a_partial_analyze_file_is_refused_by_the_readers_of_a_finished_one(tmp_path,
                                                                           monkeypatch):
    from dokimi.commands.novelty_view_inputs import load_view_inputs
    from dokimi.subjects.novelty_track import load_novelty_artifacts

    args, out_dir = _command(tmp_path, monkeypatch, _answers_cost)
    with pytest.raises(SystemExit) as stop:
        args.func(args)
    assert stop.value.code == 3
    partial = out_dir / "novelty.partial.json"
    record = json.loads(partial.read_text(encoding="utf-8"))
    del record["partial"]  # the schema lets `status` stand alone
    status_only = tmp_path / "status-only.json"
    status_only.write_text(json.dumps(record), encoding="utf-8")
    for source in (partial, status_only):
        for validate in (True, False):
            with pytest.raises(InputError, match="partial novelty artifact"):
                load_artifact("novelty", source, validate=validate)
    for read in (lambda: load_artifact("novelty", partial),
                 lambda: load_artifact("novelty", partial, validate=False),
                 lambda: load_view_inputs(str(partial), str(tmp_path / "atoms.json")),
                 lambda: load_novelty_artifacts([partial])):
        with pytest.raises(InputError, match="partial novelty artifact") as refused:
            read()
        assert str(partial) in str(refused.value)


@pytest.mark.parametrize("marker", ["both", "status", "partial"])
def test_save_artifact_refuses_a_partial_novelty_record_and_writes_nothing(tmp_path, marker):
    from dokimi.artifacts import save_artifact

    record = dict(_run(tmp_path, _answers_cost).artifact)
    if marker == "status":
        del record["partial"]
    elif marker == "partial":
        del record["status"]
    out = tmp_path / "novelty.json"
    with pytest.raises(InputError, match="partial novelty record") as refused:
        save_artifact("novelty", record, out)
    assert str(out) in str(refused.value)
    assert not out.exists() and not list(tmp_path.glob("novelty.json.*"))


def test_save_artifact_still_saves_a_finished_novelty_record(tmp_path):
    from dokimi.artifacts import save_artifact

    out = tmp_path / "novelty.json"
    saved = save_artifact("novelty", _run(tmp_path, _free).artifact, out)
    assert json.loads(out.read_text(encoding="utf-8"))["schema_version"] == saved["schema_version"]


def test_a_partial_analyze_file_is_not_listed_as_a_finished_run(tmp_path, monkeypatch):
    from dokimi.runs.scan import scan

    args, out_dir = _command(tmp_path, monkeypatch, _answers_cost)
    with pytest.raises(SystemExit) as stop:
        args.func(args)
    assert stop.value.code == 3
    result = scan(out_dir)
    assert result.artifacts == [] and result.skipped["no_leading_schema_version"] == 1
