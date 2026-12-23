# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`skill routing`, `catalog routing` and `skill sensitivity` save versioned artifacts (routing.v1,
skill_sensitivity.v1): `runs` finds them, a record that is not a finished measurement is refused on load,
and `catalog routing-compare` still reads a file saved before the schema."""

from __future__ import annotations

import json

import pytest

from dokimi import llm
from dokimi.artifacts import ArtifactValidationError, load_artifact, run_id, save_artifact
from dokimi.cli import build_parser
from dokimi.files import InputError
from dokimi.metrics.usage import UsageRecord
from dokimi.runs import scan

ENVELOPE = ("schema_version", "run_id", "dokimi_version", "dokimi_commit")


def _skill(root, name, description, body="# B\n\n## Profile a binary with perf\n"):
    path = root / name
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n{body}",
                                   encoding="utf-8")
    return f"skill:{path}"


def _run(*argv):
    args = build_parser().parse_args(list(argv))
    args.func(args)


def _queries(tmp_path, queries, name="queries.json"):
    path = tmp_path / name
    path.write_text(json.dumps(queries), encoding="utf-8")
    return str(path)


def _route(tmp_path, out, queries, *extra):
    gold = _skill(tmp_path / "skills", "perf", "profile a binary with perf record")
    rival = _skill(tmp_path / "skills", "tbb", "parallelize loops with task groups")
    _run("skill", "routing", gold, "--competitors", rival, "--queries", _queries(tmp_path, queries),
         "--out", str(out), *extra)


def test_skill_routing_saves_a_routing_v1_artifact_that_runs_lists(tmp_path):
    out = tmp_path / "runs" / "routing.json"
    _route(tmp_path, out, ["profile a binary with perf"])

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert list(saved)[:4] == list(ENVELOPE)
    assert saved["schema_version"] == "routing.v1" and saved["run_id"] == run_id()
    assert saved["status"] == "ok" and saved["lexical"]["n_queries_scored"] == 1
    (found,) = scan(tmp_path / "runs").artifacts
    assert (found.kind, found.subject) == ("routing", saved["artifact"])
    assert load_artifact("routing", out)["lexical"] == saved["lexical"]


def test_a_no_queries_record_is_a_routing_v1_artifact_load_refuses(tmp_path):
    out = tmp_path / "routing.json"
    with pytest.raises(InputError):
        _route(tmp_path, out, ["the a of"])

    record = json.loads(out.read_text(encoding="utf-8"))
    assert (record["schema_version"], record["status"]) == ("routing.v1", "no_queries")
    with pytest.raises(InputError, match="not a finished routing measurement \\(status no_queries\\)"):
        load_artifact("routing", out)


def test_a_partial_record_is_saved_but_refused_on_load(tmp_path):
    out = tmp_path / "routing.json"
    partial = {"reason": "spend_cap", "calls_done": 1, "calls_planned": 4, "message": "spend cap reached"}
    save_artifact("routing", {"artifact": "skill:x", "status": "partial", "n_candidates": 2,
                              "queries_self_derived": False, "queries_source": None,
                              "field": {"competitors": ["y"], "left_out": []}, "lexical": {},
                              "partial": partial}, out)

    with pytest.raises(InputError, match="status partial"):
        load_artifact("routing", out)


def test_the_schema_refuses_a_finished_record_that_carries_a_partial_block(tmp_path):
    with pytest.raises(ArtifactValidationError):
        save_artifact("routing", {"artifact": "skill:x", "status": "ok", "n_candidates": 2,
                                  "queries_self_derived": False, "queries_source": None,
                                  "field": {"competitors": ["y"], "left_out": []}, "lexical": {},
                                  "partial": {"reason": "spend_cap", "calls_done": 1, "calls_planned": 4,
                                              "message": "m"}}, tmp_path / "routing.json")


@pytest.mark.parametrize("validate", [True, False])
@pytest.mark.parametrize("status", [{}, {"status": "ok"}])
def test_a_record_with_a_partial_block_is_refused_whatever_its_status_says(tmp_path, validate, status):
    path = tmp_path / "routing.json"
    record = {"schema_version": "routing.v1", "mode": "all_vs_all", "queries_by_skill": "q.json",
              "n_candidates": 2, "result": {}, **status,
              "partial": {"reason": "spend_cap", "message": "stopped", "calls_done": 1, "calls_planned": 4}}
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(InputError, match="not a finished routing measurement \\(status partial\\)"):
        load_artifact("routing", path, validate=validate)


def _catalog(tmp_path, out, *extra):
    root = tmp_path / "catalog"
    _skill(root, "perf", "profile a binary with perf record")
    _skill(root, "tbb", "parallelize loops with task groups")
    by_skill = _queries(tmp_path, {"perf": ["profile a binary with perf"], "tbb": ["parallelize my loops"]},
                        name="by_skill.json")
    _run("catalog", "routing", str(root), "--queries-by-skill", by_skill, "--out", str(out), *extra)


def test_catalog_routing_saves_routing_v1_that_compares_with_a_file_saved_before_it(tmp_path, capsys):
    new = tmp_path / "new.json"
    _catalog(tmp_path, new)
    saved = json.loads(new.read_text(encoding="utf-8"))
    assert (saved["schema_version"], saved["mode"]) == ("routing.v1", "all_vs_all")
    assert load_artifact("routing", new)["result"] == saved["result"]
    old = tmp_path / "old.json"  # as `catalog routing --out` wrote it before routing.v1
    old.write_text(json.dumps({k: v for k, v in saved.items() if k not in ENVELOPE}), encoding="utf-8")
    capsys.readouterr()

    _run("catalog", "routing-compare", str(old), str(new))

    assert "2 paired queries" in capsys.readouterr().out


def test_an_all_vs_all_run_with_a_failed_model_call_is_saved_partial_and_refused_on_load(tmp_path, monkeypatch):
    calls = iter([None, RuntimeError("upstream said no")])

    def reply(*_a, **_k):
        if isinstance(error := next(calls, None), Exception):
            raise error
        return '{"pick": 1}', UsageRecord(cost_usd=0.001)

    monkeypatch.setattr(llm, "llm_call_with_usage", reply)
    out = tmp_path / "routing.json"
    with pytest.raises(SystemExit) as stop:
        _catalog(tmp_path, out, "--model", "selector-m")

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert stop.value.code == 1 and saved["result"]["model"]["n_failed"] == 1
    assert saved["status"] == "partial" and "partial" not in saved
    with pytest.raises(InputError, match="status partial"):
        load_artifact("routing", out)


def test_a_rerun_with_a_failed_model_call_keeps_the_finished_result_at_out(tmp_path, monkeypatch):
    out = tmp_path / "routing.json"
    (tmp_path / "earlier").mkdir()
    _catalog(tmp_path / "earlier", out)
    finished = out.read_bytes()
    calls = iter([None, RuntimeError("upstream said no")])

    def reply(*_a, **_k):
        if isinstance(error := next(calls, None), Exception):
            raise error
        return '{"pick": 1}', UsageRecord(cost_usd=0.001)

    monkeypatch.setattr(llm, "llm_call_with_usage", reply)
    with pytest.raises(SystemExit):
        _catalog(tmp_path, out, "--model", "selector-m")

    assert out.read_bytes() == finished
    side = json.loads((tmp_path / "routing.partial.json").read_text(encoding="utf-8"))
    assert (side["status"], side["result"]["model"]["n_failed"]) == ("partial", 1)


def _sensitivity(tmp_path, out, *extra):
    gold = _skill(tmp_path / "skills", "perf", "Profile a binary with perf record. Use it for hot loops.")
    rival = _skill(tmp_path / "skills", "tbb", "Parallelize loops with task groups.")
    _run("skill", "sensitivity", gold, "--competitors", rival,
         "--queries", _queries(tmp_path, ["profile a binary with perf"]), "--model", "selector-m",
         "--out", str(out), *extra)


def test_skill_sensitivity_saves_a_skill_sensitivity_v1_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "llm_call_with_usage", lambda *_a, **_k: ('{"pick": 1}', UsageRecord(cost_usd=0.001)))
    out = tmp_path / "runs" / "sensitivity.json"
    _sensitivity(tmp_path, out)

    saved = json.loads(out.read_text(encoding="utf-8"))
    assert list(saved)[:4] == list(ENVELOPE) and saved["schema_version"] == "skill_sensitivity.v1"
    assert saved["status"] == "ok" and saved["sensitivity"]["n_sentences"] == 2
    (found,) = scan(tmp_path / "runs").artifacts
    assert (found.kind, found.model) == ("skill_sensitivity", "selector-m")
    assert load_artifact("skill_sensitivity", out)["sensitivity"] == saved["sensitivity"]


def test_a_sensitivity_run_whose_every_call_failed_is_saved_failed_and_refused_on_load(tmp_path, monkeypatch):
    def fail(*_a, **_k):
        raise RuntimeError("upstream said no")

    monkeypatch.setattr(llm, "llm_call_with_usage", fail)
    out = tmp_path / "sensitivity.json"
    with pytest.raises(SystemExit):
        _sensitivity(tmp_path, out)

    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "failed"
    with pytest.raises(InputError, match="status failed"):
        load_artifact("skill_sensitivity", out)


@pytest.mark.parametrize("status", [["ok"], {"ok": True}, 3])
def test_a_status_that_is_not_a_string_is_an_input_error_naming_the_file(tmp_path, status):
    path = tmp_path / "routing.json"
    path.write_text(json.dumps({"schema_version": "routing.v1", "artifact": "x", "status": status,
                                "n_candidates": 2}), encoding="utf-8")

    with pytest.raises(InputError, match=f"{path.name} is not a finished routing measurement"):
        load_artifact("routing", path)


def test_a_sensitivity_rerun_whose_every_call_failed_keeps_the_finished_result_at_out(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "llm_call_with_usage", lambda *_a, **_k: ('{"pick": 1}', UsageRecord(cost_usd=0.001)))
    out = tmp_path / "sensitivity.json"
    (tmp_path / "earlier").mkdir()
    _sensitivity(tmp_path / "earlier", out)
    finished = out.read_bytes()

    def fail(*_a, **_k):
        raise RuntimeError("upstream said no")

    monkeypatch.setattr(llm, "llm_call_with_usage", fail)
    with pytest.raises(SystemExit, match="sensitivity.partial.json"):
        _sensitivity(tmp_path, out)

    assert out.read_bytes() == finished
    assert json.loads((tmp_path / "sensitivity.partial.json").read_text(encoding="utf-8"))["status"] == "failed"


def test_a_sensitivity_rerun_with_a_failed_call_is_saved_partial_beside_the_finished_result(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "llm_call_with_usage", lambda *_a, **_k: ('{"pick": 1}', UsageRecord(cost_usd=0.001)))
    out = tmp_path / "sensitivity.json"
    (tmp_path / "earlier").mkdir()
    _sensitivity(tmp_path / "earlier", out, "--reps", "2")
    finished = out.read_bytes()
    calls = iter([None, RuntimeError("upstream said no")])

    def reply(*_a, **_k):
        if isinstance(error := next(calls, None), Exception):
            raise error
        return '{"pick": 1}', UsageRecord(cost_usd=0.001)

    monkeypatch.setattr(llm, "llm_call_with_usage", reply)
    with pytest.raises(SystemExit, match="1 of 6 model call.s. failed"):
        _sensitivity(tmp_path, out, "--reps", "2")

    assert out.read_bytes() == finished
    side = tmp_path / "sensitivity.partial.json"
    saved = json.loads(side.read_text(encoding="utf-8"))
    assert (saved["status"], saved["sensitivity"]["baseline"]["n_failed"]) == ("partial", 1)
    assert "partial" not in saved  # no cap stopped it
    with pytest.raises(InputError, match="status partial"):
        load_artifact("skill_sensitivity", side)
