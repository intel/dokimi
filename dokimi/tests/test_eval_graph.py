# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval graph``: a need graph built from name + description only, frozen once written (#331)."""

from __future__ import annotations

import errno
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.artifacts import load_artifact
from dokimi.cli import build_parser, main
from dokimi.eval_coverage import Mapping, coverage_report, load_graph
from dokimi.novelty.client import LLMClient, UnparseableReply
from dokimi.novelty.needs import PROMPT_VERSION, build_need_graph
from tests.cli_refusal import refusal

BODY_MARKER = "BODY-ONLY-SECRET-STEP"
REPLY = {
    "nodes": [
        {"id": "n1", "text": "save the workbook", "type": "action", "path_class": "core"},
        {"id": "n2", "text": "recover a corrupt file", "type": "action", "path_class": "rare_critical"},
        {"id": "n3", "text": "plot a chart", "type": "intent", "path_class": "out_of_scope"},
    ],
    "edges": [{"from": "n1", "to": "n2", "kind": "requires"}],
}


def _skill(tmp_path: Path, description: str = "Edit Excel workbooks safely") -> Path:
    skill = tmp_path / "xlsx"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        f"---\nname: xlsx\ndescription: {description}\n---\n\n{BODY_MARKER}\n", encoding="utf-8")
    return skill


def _stub(monkeypatch, reply) -> list[str]:
    prompts: list[str] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        prompts.append(system + prompt)
        return json.dumps(reply), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    return prompts


def _run(capsys, *argv: str) -> SimpleNamespace:
    args = build_parser().parse_args(["eval", "graph", *argv])
    with refusal() as outcome:
        args.func(args)
    out = capsys.readouterr()
    return SimpleNamespace(returncode=outcome.code, stdout=out.out, stderr=out.err)


@pytest.mark.outcome("cjm-eval-graph-build")
def test_graph_is_built_from_name_and_description_only_and_scores_with_coverage(
        tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    out = tmp_path / "graph.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--extract-model", "anthropic/m1")

    assert result.returncode == 0, result.stderr
    assert len(prompts) == 1 and "Edit Excel workbooks safely" in prompts[0]
    assert BODY_MARKER not in prompts[0]
    data = load_artifact("need_graph", out)
    assert data["provenance"] == {"model": "anthropic/m1", "prompt_version": PROMPT_VERSION, "draws": 1,
                                  "removed": {"goal_label": 0}}
    assert {n["confirmed_by"] for n in data["nodes"]} == {"hypothesis"}
    report = coverage_report(load_graph(out), [Mapping("save", "evals.json", ("n1",))], "xlsx",
                             map_info={"file": "coverage-map.json", "entries": 1, "graph_digest": "0" * 64},
                             mapper={"model": "m", "prompt_version": "p", "draws": 1, "mapped": 1, "reused": 0,
                                     "user_confirmed": 0, "stale_confirmations": 0, "removed_entries": 0,
                                     "unknown_nodes": 0, "mean_agreement": None, "split_evals": [], "noise": None})
    assert [g["id"] for g in report["gaps"]] == ["n2"]
    assert "3 nodes (core 1, rare_critical 1, out_of_scope 1)" in result.stdout


def test_an_existing_out_is_refused_and_left_untouched(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    out = tmp_path / "graph.json"
    out.write_text("frozen", encoding="utf-8")

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 2 and "frozen" in result.stderr
    assert out.read_text(encoding="utf-8") == "frozen" and prompts == []


def test_a_file_with_no_frontmatter_is_refused_before_any_call(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    notes = tmp_path / "notes.md"
    notes.write_text("just text", encoding="utf-8")

    result = _run(capsys, str(notes), "--out", str(tmp_path / "g.json"))

    assert result.returncode == 2 and "cannot load" in result.stderr and prompts == []


def test_an_empty_graph_exits_1_and_writes_nothing(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"nodes": []})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 1 and "nothing was written" in result.stderr
    assert not out.exists()


@pytest.mark.parametrize("price", [None, 0.12500149])
def test_graph_repairs_a_literal_control_character_and_emits_json(tmp_path, monkeypatch, capsys, price):
    from dokimi.metrics.usage import UsageRecord

    def transport(self, prompt, system, *, accept=None, draw=0):
        reply = json.dumps(REPLY).replace("save the workbook", "save\tthe workbook")
        assert accept(reply)
        return reply, UsageRecord(cost_usd=price)

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    out = tmp_path / "g.json"
    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--json", "--max-usd", "5")
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert doc["data"] == load_artifact("need_graph", out)
    assert doc["data"]["nodes"][0]["text"] == "save\tthe workbook"
    assert doc["artifacts"] == {"out": str(out)}
    assert doc["cost"] == {"calls": 1, "spent_usd": 0.0 if price is None else 0.125001, "priced": price is not None,
                           "cap_usd": 5.0, "remaining_usd": None if price is None else 4.874999, "estimate_kind": None}


def test_graph_json_reports_why_the_artifact_was_rejected(tmp_path, monkeypatch, capsys):
    from dokimi.novelty.needs import NeedGraph

    _stub(monkeypatch, REPLY)
    as_dict = NeedGraph.as_dict

    def invalid_graph(self):
        data = as_dict(self)
        data["nodes"][0]["text"] = ""
        return data

    monkeypatch.setattr(NeedGraph, "as_dict", invalid_graph)
    out = tmp_path / "g.json"
    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--json")

    assert result.returncode == 5
    doc = json.loads(result.stdout)
    assert doc["error"]["code"] == "infra" and doc["cost"]["calls"] == 1
    assert "nodes/0/text" in doc["reason"] and doc["reason"] == doc["error"]["message"]
    assert doc["reason"] in result.stderr
    (rejection,) = tmp_path.glob(".eval-graph-*/g.json.rejected")
    assert str(rejection) in doc["reason"] and not out.exists()


def test_prompt_version_is_a_full_sha256():
    assert PROMPT_VERSION.startswith("sha256:") and len(PROMPT_VERSION) == 7 + 64


def test_no_hard_links_is_refused_before_the_paid_call(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    monkeypatch.setattr(os, "link", lambda src, dst: (_ for _ in ()).throw(PermissionError(errno.EPERM, "EPERM")))
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--extract-model", "gemini/x")

    assert result.returncode == 2 and "no hard links" in result.stderr
    assert prompts == [] and not out.exists()  # a paid graph is never built and then dropped


@pytest.mark.parametrize("machine", [False, True])
def test_a_file_written_during_the_call_is_not_replaced(tmp_path, monkeypatch, capsys, machine):
    from dokimi.metrics.usage import UsageRecord

    out = tmp_path / "g.json"

    def racer(self, prompt, system, *, accept=None, draw=0):
        out.write_text("other run", encoding="utf-8")
        return json.dumps(REPLY), UsageRecord(cost_usd=0.125)

    monkeypatch.setattr(LLMClient, "_default_transport", racer)

    options = ["--json"] if machine else []
    monkeypatch.setattr(sys, "argv", ["dokimi", "eval", "graph", str(_skill(tmp_path)),
                                    "--out", str(out), "--max-usd", "5", *options])
    with refusal() as result:
        main()

    assert result.code == 2 and "frozen" in result.err
    assert out.read_text(encoding="utf-8") == "other run"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".eval-graph-")] == []
    if machine:
        doc = json.loads(capsys.readouterr().out)
        assert doc["error"]["code"] == "input"
        assert doc["cost"]["calls"] == 1 and doc["cost"]["spent_usd"] == 0.125
        assert doc["cost"]["cap_usd"] == 5.0


def test_a_bad_model_ref_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["eval", "graph", "x", "--out", "g", "--extract-model", "claude"])
    assert exc.value.code == 2


def test_a_failed_call_says_so_instead_of_reporting_an_empty_graph(tmp_path, monkeypatch, capsys):
    def down(self, prompt, system, *, accept=None, draw=0):
        raise RuntimeError("Not logged in")

    monkeypatch.setattr(LLMClient, "_default_transport", down)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 1 and "call failed: Not logged in" in result.stderr
    assert not out.exists()


def test_repeated_ids_and_odd_casing_still_build_one_scorable_graph(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"nodes": [
        {"id": "n1", "text": "save", "path_class": "Core"},
        {"id": "n1", "text": "recover", "path_class": "Rare-Critical"},
        {"text": "plot", "path_class": "out of scope"},
    ]})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    nodes = load_artifact("need_graph", out)["nodes"]
    assert [n["id"] for n in nodes] == ["n1", "n2-1", "n3"]
    assert [n["path_class"] for n in nodes] == ["core", "rare_critical", "out_of_scope"]
    load_graph(out)  # eval coverage accepts it: no duplicate id


def test_a_symlink_at_out_is_refused(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    out = tmp_path / "g.json"
    out.symlink_to(tmp_path / "missing.json")

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 2 and "frozen" in result.stderr and prompts == []


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions as non-root")
def test_a_missing_out_dir_is_made_and_an_unwritable_one_refused_before_the_call(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    skill = _skill(tmp_path)

    made = _run(capsys, str(skill), "--out", str(tmp_path / "new" / "g.json"))
    assert made.returncode == 0 and (tmp_path / "new" / "g.json").is_file()

    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        refused = _run(capsys, str(skill), "--out", str(locked / "g.json"))
    finally:
        locked.chmod(0o700)
    assert refused.returncode == 2 and "cannot write to" in refused.stderr and len(prompts) == 1



def test_prompt_version_changes_with_the_node_types_and_path_classes(monkeypatch):
    from dokimi.novelty import needs
    from dokimi.novelty.needs import _prompt_version

    assert PROMPT_VERSION == needs.prompt_version()
    assert _prompt_version("a", "bc") != _prompt_version("ab", "c")
    monkeypatch.setattr(needs, "PATH_CLASSES", (*needs.PATH_CLASSES, "extra"))  # the prompt the author sees changes
    assert needs.prompt_version() != PROMPT_VERSION


def test_no_hard_links_refuses_and_never_creates_out(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, REPLY)

    def no_links(src, dst):
        raise PermissionError(1, "Operation not permitted")  # vfat, SMB

    monkeypatch.setattr(os, "link", no_links)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--extract-model", "gemini/x")

    assert result.returncode == 2 and "no hard links" in result.stderr
    assert not out.exists()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".eval-graph-")] == []


def test_a_full_disk_at_publish_is_not_reported_as_no_hard_links(tmp_path, monkeypatch, capsys):
    from dokimi.commands import eval_graph

    _stub(monkeypatch, REPLY)
    monkeypatch.setattr(eval_graph, "_check_hard_links", lambda out: None)  # the filesystem passed the probe

    def full(src, dst):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "link", full)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--extract-model", "gemini/x")

    assert result.returncode == 2 and "no hard links" not in result.stderr
    assert "cannot write" in result.stderr and "No space left" in result.stderr
    assert not out.exists()


def test_a_failed_write_exits_2_and_leaves_no_staged_file(tmp_path, monkeypatch, capsys):
    from dokimi import artifacts

    _stub(monkeypatch, REPLY)

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(artifacts, "save_artifact", full)

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(tmp_path / "g.json"))

    assert result.returncode == 2 and "cannot write" in result.stderr and "No space" in result.stderr
    assert not (tmp_path / "g.json").exists()


def test_a_refused_skill_makes_no_out_directory(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, REPLY)
    notes = tmp_path / "notes.md"
    notes.write_text("just text", encoding="utf-8")

    result = _run(capsys, str(notes), "--out", str(tmp_path / "new" / "g.json"))

    assert result.returncode == 2 and not (tmp_path / "new").exists()


def test_a_planted_staging_symlink_cannot_redirect_the_write(tmp_path, monkeypatch, capsys):
    victim = tmp_path / "victim.txt"
    victim.write_text("PRECIOUS", encoding="utf-8")
    out = tmp_path / "g.json"
    predictable = tmp_path / f".{out.name}.{os.getpid()}.staged"

    def transport(self, prompt, system, *, accept=None, draw=0):
        predictable.symlink_to(victim)  # the staging name the old code used, planted during the call
        return json.dumps(REPLY), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    assert victim.read_text(encoding="utf-8") == "PRECIOUS"
    assert not out.is_symlink() and load_artifact("need_graph", out)["nodes"]
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".eval-graph-")] == []


def test_a_null_text_is_no_node_and_a_null_only_reply_writes_nothing(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"nodes": [{"id": "n1", "text": None, "path_class": "core"}]})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 1 and "nothing was written" in result.stderr
    assert not out.exists()


@pytest.mark.parametrize("text", [5, ["x"]])
def test_a_non_string_text_is_no_node(tmp_path, monkeypatch, capsys, text):
    _stub(monkeypatch, {"nodes": [{"id": "n1", "text": text, "path_class": "core"}]})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 1 and "nothing was written" in result.stderr
    assert not out.exists()


def test_a_repaired_id_never_takes_a_later_explicit_id_or_its_edge(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {
        "nodes": [
            {"id": "a", "text": "save", "path_class": "core"},
            {"id": "a", "text": "recover", "path_class": "core"},
            {"id": "n2-1", "text": "plot", "path_class": "core"},
        ],
        "edges": [{"from": "a", "to": "n2-1", "kind": "requires"}],
    })
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    graph = load_artifact("need_graph", out)
    by_id = {n["id"]: n["text"] for n in graph["nodes"]}
    assert by_id["n2-1"] == "plot" and by_id["a"] == "save"
    assert graph["edges"] == [{"from": "a", "to": "n2-1", "kind": "requires"}]
    load_graph(out)


def test_a_rejected_row_keeps_its_id_reserved_so_its_edge_is_dropped(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {
        "nodes": [
            {"id": "a", "text": "save", "path_class": "core"},
            {"id": "a", "text": "recover", "path_class": "core"},
            {"id": "n2-1", "text": None, "path_class": "core"},
        ],
        "edges": [{"from": "a", "to": "n2-1", "kind": "requires"}],
    })
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    graph = load_artifact("need_graph", out)
    assert {n["id"]: n["text"] for n in graph["nodes"]} == {"a": "save", "n2-2": "recover"}
    assert graph["edges"] == []
    load_graph(out)


def test_a_row_with_no_id_never_takes_a_later_explicit_id_or_its_edge(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {
        "nodes": [
            {"text": "save", "path_class": "core"},
            {"id": "x", "text": "recover", "path_class": "core"},
            {"id": "n1", "text": "plot", "path_class": "core"},
            {"text": "undo", "path_class": "core"},
        ],
        "edges": [{"from": "x", "to": "n1", "kind": "requires"}],
    })
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    graph = load_artifact("need_graph", out)
    assert {n["id"]: n["text"] for n in graph["nodes"]} == {
        "n1-1": "save", "x": "recover", "n1": "plot", "n4": "undo"}
    assert graph["edges"] == [{"from": "x", "to": "n1", "kind": "requires"}]
    load_graph(out)


def test_a_call_with_no_known_price_keeps_its_paid_reply_as_the_graph(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--max-usd", "5")

    assert len(prompts) == 1 and result.returncode == 0  # one paid call, and its reply is kept
    assert out.exists() and "could not be metered" in result.stderr


def test_a_blank_description_is_refused_before_the_call(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, REPLY)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path, description="   ")), "--out", str(out))

    assert result.returncode == 2 and "cannot load skill" in result.stderr and "--artifact" not in result.stderr
    assert prompts == [] and not out.exists()


def test_the_default_graph_author_is_the_bedrock_extract_model_not_the_judge(tmp_path, monkeypatch, capsys):
    from dokimi.defaults import DEFAULT_EXTRACT_MODEL_REF

    _stub(monkeypatch, REPLY)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    assert load_artifact("need_graph", out)["provenance"]["model"] == DEFAULT_EXTRACT_MODEL_REF
    assert DEFAULT_EXTRACT_MODEL_REF == "amazon-bedrock/us.anthropic.claude-sonnet-5-5"


def test_a_reply_whose_nodes_or_edges_are_not_lists_is_refused_not_crashed(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"nodes": 5})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--max-usd", "5")

    assert result.returncode == 1 and "TypeError" not in result.stderr
    assert "nothing was written" in result.stderr and not out.exists()


def test_a_reply_with_non_list_edges_keeps_its_nodes_and_drops_the_edges(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"nodes": [{"id": "n1", "text": "save the workbook"}], "edges": 5})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0 and out.exists()
    assert json.loads(out.read_text(encoding="utf-8"))["edges"] == []


def test_priced_cut_off_reply_reports_a_ceiling_without_an_unavailable_flag(tmp_path, monkeypatch, capsys):
    from dokimi.metrics.usage import UsageRecord

    cut = UsageRecord(completion_tokens=3, cost_usd=0.01, truncated=True)
    monkeypatch.setattr(LLMClient, "_default_transport",
                        lambda self, prompt, system, *, accept=None, draw=0: ("partial", cut))
    out = tmp_path / "g.json"
    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))
    assert result.returncode == 1 and "output ceiling" in result.stderr and not out.exists()
    assert "--max-output-tokens" not in result.stderr


@pytest.mark.parametrize("machine", [False, True])
def test_a_cut_off_unmetered_reply_is_not_published_as_a_graph(tmp_path, monkeypatch, capsys, machine):
    from dokimi.metrics.usage import UsageRecord

    truncated = UsageRecord(prompt_tokens=11, completion_tokens=3, total_tokens=14, truncated=True)
    monkeypatch.setattr(LLMClient, "_default_transport",
                        lambda self, prompt, system, *, accept=None, draw=0:
                        (json.dumps(REPLY), truncated))
    out = tmp_path / "g.json"

    options = ["--json"] if machine else []
    monkeypatch.setattr(sys, "argv", ["dokimi", "eval", "graph", str(_skill(tmp_path)),
                                    "--out", str(out), "--max-usd", "5", *options])
    with refusal() as result:
        main()
    assert result.code == 1 and "nothing was written" in result.err and not out.exists()
    if machine:
        doc = json.loads(capsys.readouterr().out)
        assert doc["status"] == "budget_stopped" and doc["data"] is None
        assert doc["reason"] == result.err.strip()
        assert doc["cost"]["calls"] == 1 and doc["cost"]["priced"] is False
    else:
        assert result.out == ""


@pytest.mark.parametrize("nodes", [[], [{"id": "goal", "text": "Goal: edit workbooks", "path_class": "core"}]])
def test_an_unusable_unmetered_reply_fails_without_a_retry(tmp_path, capsys, nodes):
    from dokimi.llm import FakeAdapter, use_adapter

    out = tmp_path / "g.json"
    with use_adapter(FakeAdapter(json.dumps({"nodes": nodes}))) as model:
        result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--max-usd", "5", "--json")

    doc = json.loads(result.stdout)
    assert doc["status"] == "failed" and doc["cost"]["calls"] == 1
    assert len(model.requests) == 1
    assert result.returncode == 1 and "no usable need node" in result.stderr
    assert "asking once more" not in result.stderr and not out.exists()


def test_a_full_disk_while_probing_hard_links_is_refused_not_a_traceback(tmp_path, monkeypatch, capsys):
    import tempfile

    prompts = _stub(monkeypatch, REPLY)
    real_mkdtemp = tempfile.mkdtemp

    def full_disk(*args, **kwargs):
        if kwargs.get("prefix") == ".eval-graph-probe-":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkdtemp", full_disk)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--extract-model", "gemini/x")

    assert result.returncode == 2 and "No space left" in result.stderr
    assert prompts == [] and not out.exists()


def _replies(monkeypatch, *replies) -> list[str]:
    """Each model call gets the next reply (the last one repeats); a string is sent as-is, anything else as JSON."""
    sent: list[str] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        if self.cap is not None:  # the real transport reserves a slot per provider request, as its adapter does
            self.cap.before_call(self.model)
        reply = replies[min(len(sent), len(replies) - 1)]
        sent.append(prompt)
        return reply if isinstance(reply, str) else json.dumps(reply), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    return sent


def test_a_goal_restatement_node_is_dropped_with_its_edges_and_counted(tmp_path, monkeypatch, capsys):
    goal = {"id": "n0", "text": "Goal: edit Excel workbooks safely", "type": "intent", "path_class": "core"}
    _stub(monkeypatch, {"nodes": [goal, *REPLY["nodes"]],
                        "edges": [{"from": "n0", "to": "n1", "kind": "requires"},
                                  {"from": "n1", "to": "n0", "kind": "requires"}, *REPLY["edges"]]})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    data = load_artifact("need_graph", out)
    assert [n["text"] for n in data["nodes"]] == [n["text"] for n in REPLY["nodes"]]
    assert all("n0" not in (e["from"], e["to"]) for e in data["edges"])
    assert data["provenance"]["removed"] == {"goal_label": 1}


def test_a_caller_that_names_no_draw_asks_for_draw_0(monkeypatch):
    # Draw 0 keeps the response cache entries of the novelty command, which passes no draw.
    draws: list[int] = []

    def transport(self, prompt, system, *, accept=None, draw=None):
        draws.append(draw)
        return json.dumps(REPLY), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    client = LLMClient(model="m")

    build_need_graph("xlsx", "Edit Excel workbooks safely", client=client)
    client.json_object("a prompt")

    assert draws == [0, 0]


def test_json_object_refuses_a_raw_control_character_unless_the_caller_allows_it():
    reply = '{"a": "x\ty"}'  # a literal tab inside a JSON string
    client = LLMClient(model="m", transport=lambda prompt, system: (reply, None))

    with pytest.raises(UnparseableReply, match="control character"):
        client.json_object("a prompt")
    assert client.json_object("a prompt", strict=False) == {"a": "x\ty"}


def test_a_malformed_reply_is_asked_once_more_and_the_second_reply_is_the_graph(tmp_path, monkeypatch, capsys):
    sent = _replies(monkeypatch, "not json at all", REPLY)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    assert len(sent) == 2 and "asking once more" in result.stderr
    assert load_artifact("need_graph", out)["nodes"]


def test_a_second_malformed_reply_fails_and_writes_nothing(tmp_path, monkeypatch, capsys):
    sent = _replies(monkeypatch, "not json at all", "still not json")
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 1 and len(sent) == 2 and not out.exists()


def test_an_empty_reply_is_asked_once_more_before_the_run_fails(tmp_path, monkeypatch, capsys):
    sent = _replies(monkeypatch, {"nodes": []}, REPLY)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    assert len(sent) == 2 and "no usable need node" in result.stderr


def test_the_retry_is_billed_to_the_run_cap(tmp_path, monkeypatch, capsys):
    sent = _replies(monkeypatch, "not json at all", REPLY)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out), "--max-calls", "1")

    assert result.returncode == 1 and len(sent) == 1 and not out.exists()


def test_a_goal_only_reply_is_asked_once_more_and_not_published(tmp_path, monkeypatch, capsys):
    goal = {"nodes": [{"id": "n1", "text": "Goal: edit Excel workbooks safely", "type": "intent",
                       "path_class": "core"}]}
    sent = _replies(monkeypatch, goal, REPLY)
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 0, result.stderr
    assert len(sent) == 2 and "asking once more" in result.stderr
    data = load_artifact("need_graph", out)
    assert data["provenance"]["removed"] == {"goal_label": 0}


def test_a_second_reply_with_no_node_says_the_model_returned_none(tmp_path, monkeypatch, capsys):
    sent = _replies(monkeypatch, {"nodes": []}, {"nodes": []})
    out = tmp_path / "g.json"

    result = _run(capsys, str(_skill(tmp_path)), "--out", str(out))

    assert result.returncode == 1 and len(sent) == 2 and not out.exists()
    assert "the model returned no usable need node" in result.stderr
    assert "call failed" not in result.stderr
