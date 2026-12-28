# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval coverage`: coverage of a need graph by the evals, mapped by dokimi into a sidecar (#331)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.artifacts import ArtifactValidationError, load_artifact
from dokimi.cli import build_parser
from dokimi.eval_coverage import (
    EvalRow,
    Mapping,
    _task_text,
    coverage_report,
    exact_shares,
    graph_digest,
    load_graph,
    read_eval_rows,
    render_markdown,
)
from dokimi.eval_coverage_map import build, covered_nodes, default_map_path, mappings, read_map
from dokimi.files import InputError
from dokimi.novelty.client import LLMClient
from dokimi.novelty.needs import NeedGraph, NeedNode
from dokimi.novelty.needs import load_graph as novelty_load_graph
from tests.cli_refusal import refusal
from tests.tree_digest import tree_bytes

NODES = [
    {"id": "n1", "text": "convert with asnumpy before numpy.save", "path_class": "core"},
    {"id": "n2", "text": "memory-map files larger than RAM", "path_class": "core", "confirmed_by": "user"},
    {"id": "n3", "text": "keep allow_pickle=False for untrusted files", "path_class": "rare_critical"},
    {"id": "n4", "text": "choose HDF5 for chunked data", "path_class": "branch"},
    {"id": "n5", "text": "plot the array", "path_class": "out_of_scope"},
]

ROWS = [
    {"id": "save", "prompt": "save a dpnp array", "expected_output": "uses asnumpy"},
    {"id": "big-file", "prompt": "50 GB file", "expected_output": "memory-maps the file"},
    {"id": "plot", "prompt": "plot it", "expected_output": "plots"},
    {"id": "css", "prompt": "fix my css", "expected_output": "edits css"},
]

# What the stub mapper answers for each eval's prompt; an eval not listed maps to nothing.
ANSWERS = {"save a dpnp array": ["n1"], "50 GB file": ["n2", "n4"], "plot it": ["n5"], "fix my css": []}


def _graph(tmp_path: Path, nodes: list[dict] = NODES) -> Path:
    path = tmp_path / "need_graph.json"
    path.write_text(json.dumps({"artifact_name": "dpnp-io", "nodes": nodes}))
    return path


def _skill(tmp_path: Path, rows: list[dict] = ROWS) -> Path:
    skill = tmp_path / "skill"
    (skill / "evals").mkdir(parents=True)
    (skill / "evals" / "evals.json").write_text(json.dumps({"skill_name": "dpnp-io", "evals": rows}))
    return skill


def _stub(monkeypatch, answers: dict[str, list[str]] = ANSWERS) -> list[str]:
    """Replace the model with a mapper that answers from the eval's prompt; returns the list of prompts it saw."""
    prompts: list[str] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        if self.cap is not None:  # the default transport takes a call slot before each request; so does the stub
            self.cap.before_call(self.model)
        prompts.append(prompt)
        eval_text = prompt.split("\nEVAL\n", 1)[1]
        nodes = next((v for k, v in answers.items() if k in eval_text), [])
        return json.dumps({"nodes": nodes}), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    return prompts


def _run(capsys, *argv: str) -> SimpleNamespace:
    args = build_parser().parse_args(["eval", "coverage", *argv])
    with refusal() as outcome:
        args.func(args)
    out = capsys.readouterr()
    return SimpleNamespace(returncode=outcome.code, stdout=out.out, stderr=out.err)


def test_graph_digest_ignores_order_and_extra_keys_but_not_text(tmp_path):
    graph = load_graph(_graph(tmp_path))
    shuffled = {"artifact_name": "other", "nodes": [{**n, "extra": 1} for n in reversed(NODES)]}
    assert graph_digest(graph) == graph_digest(shuffled)
    edited = {"nodes": [{**NODES[0], "text": "changed"}, *NODES[1:]]}
    assert graph_digest(graph) != graph_digest(edited)


def test_eval_rows_never_read_a_needs_field(tmp_path):
    plain = read_eval_rows(_skill(tmp_path / "a"))
    with_needs = read_eval_rows(_skill(tmp_path / "b", [{**r, "needs": ["n9"]} for r in ROWS]))
    assert [r.digest for r in plain] == [r.digest for r in with_needs]


def test_eval_digest_follows_the_text_and_the_files_it_names(tmp_path):
    skill = _skill(tmp_path, [{"id": "a", "prompt": "p", "expected_output": "o", "files": ["data.csv"]}])
    (skill / "data.csv").write_text("1,2\n")  # files resolve against the skill directory
    before = read_eval_rows(skill)[0].digest
    (skill / "data.csv").write_text("3,4\n")
    assert read_eval_rows(skill)[0].digest != before


@pytest.mark.outcome("cjm-eval-coverage-gaps")
def test_report_counts_gaps_orphans_and_relevance(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    out = tmp_path / "report.json"
    result = _run(capsys, str(_skill(tmp_path)), "--graph", str(_graph(tmp_path)), "--out", str(out))
    assert result.returncode == 0
    report = load_artifact("eval_coverage", out)
    assert [g["id"] for g in report["gaps"]] == ["n3"]
    assert {e["id"]: e["relevance"] for e in report["evals"]} == {
        "save": "relevant_core", "big-file": "relevant_core", "plot": "out_of_scope", "css": "orphan"}
    assert report["orphans"] == ["css"]
    assert report["coverage"]["by_class"]["branch"] == {"covered": 1, "total": 1}
    assert report["coverage"]["weights"]["branch"] == 0.7
    assert report["coverage"]["weighted"] == pytest.approx(2.7 / 3.7, abs=1e-4)
    assert report["coverage"]["core_rare_critical"] == pytest.approx(2 / 3, abs=1e-4)
    assert report["coverage"]["rare_critical"] == 0.0


def test_exact_shares_are_unrounded(tmp_path):
    report = coverage_report(load_graph(_graph(tmp_path)), [], "skill",
                             map_info={"file": "m", "entries": 0, "graph_digest": "0" * 64}, mapper={})
    shares = exact_shares(report)
    assert shares["weighted"] == 0.0 and shares["rare_critical"] == 0.0


def test_first_run_maps_and_rerun_reuses_with_no_call_and_same_report(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _skill(tmp_path), _graph(tmp_path)
    before = tree_bytes(skill)
    first = tmp_path / "first.json"
    assert _run(capsys, str(skill), "--graph", str(graph), "--out", str(first)).returncode == 0
    assert len(prompts) == len(ROWS)
    assert (tmp_path / "coverage-map.json").is_file()
    assert tree_bytes(skill) == before  # no eval file is written or changed

    prompts.clear()
    second = tmp_path / "second.json"
    assert _run(capsys, str(skill), "--graph", str(graph), "--out", str(second)).returncode == 0
    assert prompts == []
    assert json.loads(first.read_text())["coverage"] == json.loads(second.read_text())["coverage"]


def test_a_spend_cap_refusal_maps_nothing_and_reports_a_partial_run(tmp_path, monkeypatch, capsys):
    from dokimi.novelty.client import SpendCap, SpendCapReached

    _stub(monkeypatch)

    def refuse(self, model, **_):
        raise SpendCapReached("cap", reason="call_cap")

    monkeypatch.setattr(SpendCap, "before_call", refuse)
    skill, graph, out = _skill(tmp_path), _graph(tmp_path), tmp_path / "coverage.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--max-calls", "1", "--out", str(out))
    assert result.returncode == 3  # a budget stop that keeps a partial file: exit 3 (docs/quickstart.md)
    assert "the run stopped at the --max-calls cap with 4 eval(s) unmapped" in result.stderr
    assert json.loads(out.read_text())["mapper"]["unmapped"] == 4


def test_a_capped_run_keeps_its_paid_mappings_and_a_rerun_maps_only_the_rest(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph, out = _skill(tmp_path), _graph(tmp_path), tmp_path / "coverage.json"
    capped = _run(capsys, str(skill), "--graph", str(graph), "--max-calls", "2", "--out", str(out))
    assert capped.returncode == 3  # a budget stop that keeps the paid rows exits 3
    assert "the run stopped at the --max-calls cap with 2 eval(s) unmapped" in capped.stderr
    partial = json.loads(out.read_text())["mapper"]
    assert (partial["stopped"], partial["mapped"], partial["unmapped"]) == ("call_cap", 2, 2)
    assert len(prompts) == 2  # save and big-file were asked; the refused call and the rows after it were not
    assert len(read_map(default_map_path(graph))) == 2  # the paid rows are on disk before the stop is reported

    prompts.clear()
    rerun = _run(capsys, str(skill), "--graph", str(graph), "--out", str(out))
    assert rerun.returncode == 0
    assert len(prompts) == 2
    asked = "".join(prompts)
    assert "plot it" in asked and "fix my css" in asked and "save a dpnp array" not in asked
    full = json.loads(out.read_text())["mapper"]
    assert (full["stopped"], full["unmapped"], full["reused"]) == (None, 0, 2)


def test_an_unusable_reply_keeps_the_other_mappings_and_a_rerun_pays_only_for_it(tmp_path, monkeypatch, capsys):
    skill, graph = _skill(tmp_path), _graph(tmp_path)
    prompts: list[str] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        prompts.append(prompt)
        if "prompt: fix my css" in prompt:
            return "I cannot map this", None
        return json.dumps({"nodes": ANSWERS[next(k for k in ANSWERS if f"prompt: {k}" in prompt)]}), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    result = _run(capsys, str(skill), "--graph", str(graph))
    assert result.returncode == 1  # a mapper failure the run went past: exit 1, the rerun is the fix
    assert "could not be mapped" in result.stderr and "'css'" in result.stderr
    assert "Partial:" in result.stdout and "1 eval(s)" in result.stdout
    kept = json.loads((tmp_path / "coverage-map.json").read_text())["entries"]
    assert {e["id"] for e in kept} == {"save", "big-file", "plot"}  # the paid rows survive the refusal

    rerun = _stub(monkeypatch)  # the mapper answers well now
    assert _run(capsys, str(skill), "--graph", str(graph)).returncode == 0
    assert [p for p in rerun if "prompt: fix my css" in p] and len(rerun) == 1  # only the failed eval is mapped again


def test_map_without_evals_is_refused_in_propose(tmp_path, capsys):
    from dokimi.cli import build_parser as parser
    from dokimi.commands.usage_tasks import _propose

    graph = _graph(tmp_path)
    args = parser().parse_args(["eval", "tasks", "propose", "--graph", str(graph), "--map", str(tmp_path / "m.json"),
                                "--out-dir", str(tmp_path / "out")])
    with pytest.raises(InputError, match="--map is read only with --evals"):
        _propose(args)
    assert not (tmp_path / "out").exists()


def test_a_changed_row_is_remapped_alone(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _skill(tmp_path), _graph(tmp_path)
    _run(capsys, str(skill), "--graph", str(graph))
    prompts.clear()
    rows = json.loads((skill / "evals" / "evals.json").read_text())
    rows["evals"][1]["expected_output"] = "streams the file in chunks"
    (skill / "evals" / "evals.json").write_text(json.dumps(rows))
    _run(capsys, str(skill), "--graph", str(graph))
    assert len(prompts) == 1 and "50 GB file" in prompts[0]


def test_a_correction_is_kept_without_a_call_and_reported_stale_when_the_graph_moves(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _skill(tmp_path), _graph(tmp_path)
    assert _run(capsys, str(skill), "--graph", str(graph), "--set", "plot=n3").returncode == 0
    map_file = tmp_path / "coverage-map.json"
    entry = next(e for e in load_artifact("coverage_map", map_file)["entries"] if e["id"] == "plot")
    assert entry["confirmed_by"] == "user" and entry["nodes"] == ["n3"]

    prompts.clear()
    _run(capsys, str(skill), "--graph", str(graph))
    assert prompts == []  # the person's mapping holds

    moved = [{**NODES[0], "text": "convert before saving"}, *NODES[1:]]
    _graph(tmp_path, moved)
    prompts.clear()
    result = _run(capsys, str(skill), "--graph", str(graph), "--out", str(tmp_path / "r.json"))
    assert result.returncode == 0 and len(prompts) == len(ROWS)  # the graph moved, every row is mapped again
    report = load_artifact("eval_coverage", tmp_path / "r.json")
    assert report["mapper"]["stale_confirmations"] == 1


def test_correction_on_an_unknown_node_is_refused(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    result = _run(capsys, str(_skill(tmp_path)), "--graph", str(_graph(tmp_path)), "--set", "plot=n99")
    assert result.returncode == 2 and "no node n99" in result.stderr


def test_draws_take_a_majority_and_report_agreement(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _skill(tmp_path, ROWS[:1]), _graph(tmp_path)
    result = _run(capsys, str(skill), "--graph", str(graph), "--draws", "3", "--out", str(tmp_path / "r.json"))
    assert result.returncode == 0 and len(prompts) == 3
    report = load_artifact("eval_coverage", tmp_path / "r.json")
    assert report["mapper"]["draws"] == 3 and report["mapper"]["mean_agreement"] == 1.0
    assert report["evals"][0]["nodes"] == ["n1"]


def test_draws_outside_one_three_five_are_refused(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["eval", "coverage", "x", "--graph", "g", "--draws", "2"])


def test_map_path_that_would_overwrite_an_input_is_refused(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    graph = _graph(tmp_path)
    result = _run(capsys, str(_skill(tmp_path)), "--graph", str(graph), "--map", str(graph))
    assert result.returncode == 2 and "would overwrite an input" in result.stderr


def test_unreadable_evals_file_is_refused(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    skill = _skill(tmp_path)
    (skill / "evals" / "evals.json").write_text("{not json")
    result = _run(capsys, str(skill), "--graph", str(_graph(tmp_path)))
    assert result.returncode == 2


def test_floor_fails_with_exit_one(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    result = _run(capsys, str(_skill(tmp_path)), "--graph", str(_graph(tmp_path)), "--min", "rare_critical=0.5")
    assert result.returncode == 1 and "rare_critical coverage" in result.stderr


def test_covered_nodes_refuses_an_unmapped_eval(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    graph_path = _graph(tmp_path)
    skill = _skill(tmp_path)
    rows = read_eval_rows(skill, graph_path=graph_path)
    with pytest.raises(InputError, match="not mapped to this graph"):
        covered_nodes(load_graph(graph_path), rows, tmp_path / "coverage-map.json")
    _run(capsys, str(skill), "--graph", str(graph_path))
    assert covered_nodes(load_graph(graph_path), rows, tmp_path / "coverage-map.json") == {"n1", "n2", "n4", "n5"}


def test_markdown_lists_each_eval_and_the_gaps(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    out = tmp_path / "r.json"
    _run(capsys, str(_skill(tmp_path)), "--graph", str(_graph(tmp_path)), "--out", str(out))
    text = render_markdown(load_artifact("eval_coverage", out))
    assert "| save |" in text and "Gaps" in text and "- n3 [rare_critical" in text


def test_correction_dedupes_nodes_and_splits_on_the_last_equals():
    from dokimi.commands.eval_coverage import _correction

    # a repeated node would fail the map's uniqueItems after the paid calls
    assert _correction("ID=n1,n1,n2") == ("ID", ["n1", "n2"])
    # an eval id may contain '='; node ids may not
    assert _correction("eval=1=n1") == ("eval=1", ["n1"])


def test_the_digest_text_covers_the_whole_eval():
    from dokimi.eval_coverage import _text_of

    # an edit past 4000 characters must change the digest, or the stale mapping is reused silently
    assert _text_of({"prompt": "p" * 4100}) != _text_of({"prompt": "p" * 4100 + "!"})


def test_a_failed_remap_keeps_a_person_correction_for_the_next_run():
    graph = {"nodes": [{"id": "n1", "text": "save", "path_class": "core"}]}
    previous = {("evals.json", "save"): {
        "source": "evals.json", "id": "save", "row_digest": "old", "graph_digest": graph_digest(graph),
        "model": None, "prompt_version": None, "draws": None, "nodes": ["n1"], "confirmed_by": "user",
        "agreement": None}}

    class Silent:
        def text(self, prompt, system, *, accept=None, draw=0):
            return "no json here"

    built = build(graph, [EvalRow("save", "evals.json", "new text", "new")], previous, client=Silent(),
                  model="m/x", draws=1, corrections={})
    assert [f["id"] for f in built.failed] == ["save"]
    assert [(e["id"], e["confirmed_by"], e["row_digest"]) for e in built.kept] == [("save", "user", "old")]


class _Scripted:
    """A mapper that answers from a script; a scripted exception is raised instead of a reply."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def text(self, prompt, system=None, accept=None, draw=0):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


_GRAPH_TWO = {"artifact_name": "g", "nodes": [{"id": "n1", "text": "a", "path_class": "core"},
                                              {"id": "n2", "text": "b", "path_class": "core"}]}


def test_a_mapper_transport_error_keeps_the_paid_rows_and_names_the_failed_one():
    rows = [EvalRow(str(i), "evals.json", f"eval {i}", f"d{i}") for i in range(3)]
    client = _Scripted(['{"nodes": ["n1"]}', RuntimeError("HTTP 500"), '{"nodes": ["n1"]}'])
    built = build(_GRAPH_TWO, rows, {}, client=client, model="p/m", draws=1, corrections={})
    assert [e["id"] for e in built.entries] == ["0", "2"]
    assert [(f["id"], f["reason"]) for f in built.failed] == [("1", "RuntimeError: HTTP 500")]  # the type names a bug too
    assert built.mapper["unmapped"] == 1 and built.mapper["stopped"] is None


def test_a_transport_error_on_one_eval_keeps_the_others_and_exits_1(tmp_path, monkeypatch, capsys):
    skill, graph = _skill(tmp_path), _graph(tmp_path)

    def transport(self, prompt, system, *, accept=None, draw=0):
        if "prompt: fix my css" in prompt:
            raise RuntimeError("HTTP 500")
        return json.dumps({"nodes": ANSWERS[next(k for k in ANSWERS if f"prompt: {k}" in prompt)]}), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    result = _run(capsys, str(skill), "--graph", str(graph))
    assert result.returncode == 1, result.stderr
    assert "could not be mapped" in result.stderr and "'css'" in result.stderr and "HTTP 500" in result.stderr
    kept = json.loads((tmp_path / "coverage-map.json").read_text())["entries"]
    assert {e["id"] for e in kept} == {"save", "big-file", "plot"}


def test_a_stale_correction_is_not_covered_when_a_cap_stops_the_run():
    from dokimi.novelty.client import SpendCapReached

    rows = [EvalRow("0", "evals.json", "eval 0", "d0"), EvalRow("1", "evals.json", "eval 1, edited", "d1new")]
    previous = {("evals.json", "1"): {
        "source": "evals.json", "id": "1", "row_digest": "d1old", "graph_digest": graph_digest(_GRAPH_TWO),
        "model": None, "prompt_version": None, "draws": None, "nodes": ["n2"], "confirmed_by": "user",
        "agreement": None}}
    client = _Scripted(['{"nodes": ["n1"]}', SpendCapReached("cap", reason="spend_cap")])
    built = build(_GRAPH_TWO, rows, previous, client=client, model="p/m", draws=1, corrections={})
    assert [e["id"] for e in built.entries] == ["0"]  # the stale correction is not a current mapping
    assert built.mapper["stale_confirmations"] == 1 and built.mapper["unmapped"] == 1
    assert built.mapper["stopped"] == "spend_cap"
    assert [(e["id"], e["row_digest"]) for e in built.kept] == [("1", "d1old")]  # kept on disk, not reported
    report = coverage_report(_GRAPH_TWO, mappings(built.entries), "x", map_info={}, mapper=built.mapper)
    assert report["coverage"]["by_class"]["core"]["covered"] == 1  # n1 only: the stale n2 claim is not counted


def test_a_cap_mid_row_keeps_the_paid_draws_and_a_rerun_pays_only_for_the_rest():
    from dokimi.novelty.client import SpendCapReached

    rows = [EvalRow("0", "evals.json", "eval 0", "d0")]
    first = _Scripted(['{"nodes": ["n1"]}', SpendCapReached("cap", reason="spend_cap")])
    built = build(_GRAPH_TWO, rows, {}, client=first, model="p/m", draws=3, corrections={})
    assert built.entries == [] and built.mapper["unmapped"] == 1
    assert [(p["id"], p["sets"]) for p in built.pending] == [("0", [["n1"]])]

    second = _Scripted(['{"nodes": ["n1"]}', '{"nodes": ["n1"]}'])
    pending = {("evals.json", p["id"]): p for p in built.pending}
    rerun = build(_GRAPH_TWO, rows, {}, client=second, model="p/m", draws=3, corrections={}, pending=pending)
    assert second.calls == 2  # draw 0 was paid for in the first run: only draws 1 and 2 are asked
    assert [(e["nodes"], e["draws"], e["agreement"]) for e in rerun.entries] == [(["n1"], 3, 1.0)]
    assert rerun.pending == []


def test_a_cap_mid_row_on_the_cli_keeps_the_paid_draws_for_the_rerun(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _skill(tmp_path, ROWS[:1]), _graph(tmp_path)
    capped = _run(capsys, str(skill), "--graph", str(graph), "--draws", "3", "--max-calls", "2")
    assert capped.returncode == 3 and len(prompts) == 2
    prompts.clear()
    rerun = _run(capsys, str(skill), "--graph", str(graph), "--draws", "3")
    assert rerun.returncode == 0 and len(prompts) == 1  # the two paid draws are not paid again
    entry = json.loads((tmp_path / "coverage-map.json").read_text())["entries"][0]
    assert (entry["nodes"], entry["draws"]) == (["n1"], 3)


def test_a_json_budget_stop_names_its_cap_under_limits(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    skill, graph = _skill(tmp_path, ROWS[:1]), _graph(tmp_path)
    capped = _run(capsys, str(skill), "--graph", str(graph), "--draws", "3", "--max-calls", "2", "--json")
    document = json.loads(capped.stdout)
    assert capped.returncode == 3 and document["status"] == "budget_stopped"
    assert [limit["code"] for limit in document["limits"]] == ["max_calls"]  # the cap the other exit-3 leaves name


def test_a_terminal_bench_v1_task_is_mapped_by_its_instruction(tmp_path):
    task = tmp_path / "hello-world"
    task.mkdir()
    (task / "run-tests.sh").write_text("pytest\n")
    (task / "task.yaml").write_text("instruction: Write the word hello to /app/out.txt.\nparser_name: pytest\n")
    assert _task_text(task) == "task instruction: Write the word hello to /app/out.txt."


def test_a_harbor_task_whose_task_md_is_an_author_note_is_not_sent_as_the_instruction(tmp_path):
    task = tmp_path / "fix-bug"
    task.mkdir()
    (task / "task.toml").write_text('version = "1.0"\n')  # no instruction.md: the loader has no instruction
    (task / "task.md").write_text("TODO: decide how the grader checks this\n")  # an author note, not the instruction
    assert _task_text(task) == "task: fix-bug"


def test_an_unpriced_stop_is_not_reported_as_a_usd_cap(tmp_path, monkeypatch, capsys):
    from dokimi.novelty.client import SpendCap, SpendCapReached

    _stub(monkeypatch)

    def refuse(self, model, **_):
        raise SpendCapReached("the run stopped on a call with no known price", reason="no_price")

    monkeypatch.setattr(SpendCap, "before_call", refuse)
    skill, graph = _skill(tmp_path), _graph(tmp_path)
    result = _run(capsys, str(skill), "--graph", str(graph), "--max-usd", "1")
    assert result.returncode == 3
    assert "--max-usd cap" not in result.stderr and "no known price" in result.stderr
    (tmp_path / "coverage-map.json").unlink(missing_ok=True)
    unpriced = _run(capsys, str(skill), "--graph", str(graph), "--max-usd", "1", "--json")
    assert json.loads(unpriced.stdout)["limits"] == []  # no cap was named: the call had no price to measure


def test_default_mapper_is_the_model_the_experiments_measured():
    # EXPERIMENTS.md (issue #331) measured amazon-bedrock Sonnet; the judge default is a different model
    args = build_parser().parse_args(["eval", "coverage", "x", "--graph", "g"])
    assert args.extract_model == ("amazon-bedrock", "us.anthropic.claude-sonnet-5-5")


# Restored from the base file. They cover paths the needs field did not touch (--out guards, floors, exit codes,
# task notes, graph loading); each is adapted to the v2 mapper, where the base file read a needs label.
def _mapped_skill(tmp_path: Path, monkeypatch, rows: list[dict]) -> Path:
    """A skill whose stub mapper maps each row to its ``needs`` list (the v2 mapper replaces the label)."""
    _stub(monkeypatch, {f"eval {r['id']}": r.get("needs", []) for r in rows})
    return _skill(tmp_path, [{"id": r["id"], "prompt": f"eval {r['id']}", "expected_output": "x"} for r in rows])


def test_an_unstamped_novelty_graph_loads_as_need_graph(tmp_path):
    path = tmp_path / "g.json"
    node = NeedNode("n1", "a need", path_class="core", confirmed_by="user")
    path.write_text(json.dumps(NeedGraph("x", "d", nodes=[node], provenance={"draws": 3}).as_dict()))

    assert load_graph(path)["nodes"][0]["confirmed_by"] == "user"
    assert novelty_load_graph(path).as_dict() == json.loads(path.read_text())


def test_both_readers_agree_on_the_fixture():
    fixture = Path(__file__).parent / "fixtures" / "artifacts" / "need_graph.v1.json"
    novelty = novelty_load_graph(fixture)

    assert [(n.id, n.path_class, n.confirmed_by) for n in novelty.nodes] == [
        (n["id"], n["path_class"], n.get("confirmed_by", "hypothesis"))
        for n in load_graph(fixture)["nodes"]]


def test_duplicate_node_ids_are_rejected(tmp_path):
    path = tmp_path / "g.json"
    path.write_text(json.dumps({"artifact_name": "x", "nodes": [
        {"id": "n1", "text": "a", "path_class": "core"},
        {"id": "n1", "text": "b", "path_class": "out_of_scope"}]}))

    with pytest.raises(ValueError, match="duplicate node ids"):
        load_graph(path)


def test_graph_with_unknown_path_class_is_rejected(tmp_path):
    path = tmp_path / "g.json"
    path.write_text(json.dumps({"artifact_name": "x", "nodes": [
        {"id": "n1", "text": "t", "path_class": "critical"}]}))

    with pytest.raises(InputError, match="path_class") as exc:  # load_artifact wraps the schema failure
        load_graph(path)
    assert isinstance(exc.value.__cause__, ArtifactValidationError)


def test_cli_writes_artifact_and_fails_under_floor(tmp_path, capsys, monkeypatch):
    _stub(monkeypatch)
    out = tmp_path / "cov.json"
    graph, skill = _graph(tmp_path), _skill(tmp_path, ROWS)

    ok = _run(capsys, str(skill), "--graph", str(graph), "--out", str(out))
    low = _run(capsys, str(skill), "--graph", str(graph), "--min", "0.5",
               "--min", "rare_critical=0.5")

    assert ok.returncode == 0, ok.stderr
    assert "n3 [rare_critical, hypothesis]" in ok.stdout
    assert load_artifact("eval_coverage", out)["gaps"][0]["id"] == "n3"
    assert low.returncode == 1
    assert "FAIL: rare_critical coverage 0.000000 < 0.500000" in low.stderr
    assert load_artifact("eval_coverage", out)["coverage"]["weights"]["branch"] == 0.7


def test_rows_that_are_not_objects_are_ignored_and_an_unparsable_task_refused(tmp_path):
    root = tmp_path / "suite"
    root.mkdir()
    (root / "evals.json").write_text(json.dumps({"evals": ["text row", {"prompt": "p"}]}))
    assert [(e.id, e.source) for e in read_eval_rows(root)] == [("1", "evals.json")]

    bad = root / "broken-task"
    bad.mkdir()
    (bad / "task.toml").write_text("[metadata\n")
    (bad / "instruction.md").write_text("x")
    with pytest.raises(ValueError, match="unreadable task"):
        read_eval_rows(root)


def test_cli_refuses_an_empty_suite_a_non_list_evals_and_out_over_graph(tmp_path, capsys):
    graph, empty = _graph(tmp_path), tmp_path / "empty"
    empty.mkdir()
    (tmp_path / "evals.json").write_text(json.dumps({"evals": {"id": "x"}}))

    none = _run(capsys, str(empty), "--graph", str(graph))
    dict_rows = _run(capsys, str(tmp_path / "evals.json"), "--graph", str(graph))
    clobber = _run(capsys, str(_skill(tmp_path, ROWS)), "--graph", str(graph), "--out", str(graph))

    assert (none.returncode, dict_rows.returncode, clobber.returncode) == (2, 2, 2)
    assert "no evals.json rows or tasks" in none.stderr
    assert '"evals" is not a list' in dict_rows.stderr
    assert "--out would overwrite an input file" in clobber.stderr
    assert json.loads(graph.read_text())["nodes"] == NODES


@pytest.mark.parametrize("target", ["graph", "evals", "task", "instruction"])
def test_out_never_overwrites_an_input_file(tmp_path, capsys, target):
    graph, skill = _graph(tmp_path), _skill(tmp_path, ROWS)
    tasks, task = tmp_path / "tasks", tmp_path / "tasks" / "t1"
    task.mkdir(parents=True)
    (task / "task.toml").write_text('[metadata]\nneeds = ["n1"]\n')
    (task / "instruction.md").write_text("x")
    victim = {"graph": graph, "evals": skill / "evals" / "evals.json", "task": task / "task.toml",
              "instruction": task / "instruction.md"}[target]
    root = tasks if target in ("task", "instruction") else skill
    before = victim.read_bytes()

    res = _run(capsys, str(root), "--graph", str(graph), "--out", str(victim))

    assert res.returncode == 2
    assert "--out would overwrite an input file" in res.stderr
    assert victim.read_bytes() == before


@pytest.mark.parametrize("name", ["task.yaml", "docker-compose.yaml"])
def test_out_never_overwrites_a_terminal_bench_task_file(tmp_path, capsys, name):
    task = tmp_path / "tasks" / "tb1"
    task.mkdir(parents=True)
    (task / "task.yaml").write_text("instruction: write chunks\n")
    (task / "docker-compose.yaml").write_text("services: {}\n")
    victim = task / name
    before = victim.read_bytes()

    res = _run(capsys, str(tmp_path / "tasks"), "--graph", str(_graph(tmp_path)), "--out", str(victim))

    assert res.returncode == 2, res.stderr
    assert "--out would overwrite an input file" in res.stderr
    assert victim.read_bytes() == before


def test_a_task_md_without_frontmatter_is_a_note_not_a_task(tmp_path, capsys, monkeypatch):
    _stub(monkeypatch, {"task: t1": ["n1"]})
    tasks = tmp_path / "tasks"
    notes = tasks / "notes"
    notes.mkdir(parents=True)
    (notes / "task.md").write_text("# planning notes\n")
    real = tasks / "t1"
    real.mkdir()
    (real / "task.toml").write_text('[metadata]\nneeds = ["n1"]\n')

    rows = read_eval_rows(tasks)
    res = _run(capsys, str(tasks), "--graph", str(_graph(tmp_path)))

    assert [e.id for e in rows] == ["t1"]
    assert res.returncode == 0, res.stderr


def test_a_task_md_note_that_is_not_utf_8_is_still_a_note(tmp_path, capsys, monkeypatch):
    _stub(monkeypatch, {"task: t1": ["n1"]})
    graph = _graph(tmp_path)
    runs = {}
    for name, note in (("utf8", b"# planning notes\n"), ("latin1", b"\xff\xfe# planning notes caf\xe9\n")):
        tasks = tmp_path / name
        (tasks / "notes").mkdir(parents=True)
        (tasks / "notes" / "task.md").write_bytes(note)
        (tasks / "t1").mkdir()
        (tasks / "t1" / "task.toml").write_text('[metadata]\nneeds = ["n1"]\n')
        runs[name] = ([e.id for e in read_eval_rows(tasks)], _run(capsys, str(tasks), "--graph", str(graph)))

    (labels, res), (utf8_labels, utf8_res) = runs["latin1"], runs["utf8"]
    assert labels == utf8_labels == ["t1"]
    assert (res.returncode, res.stdout) == (utf8_res.returncode, utf8_res.stdout)  # stderr: the first run maps
    assert res.returncode == 0 and "| t1 | task | n1 | relevant_core |" in res.stdout


def test_exact_shares_are_the_hand_computed_figures():
    # weighted = (core c1 + 3 branch at 0.7) / (core c1, c2 + rare r1 + 3 branch) = 3.1 / 5.1; out_of_scope is outside it
    graph = {"artifact_name": "x", "nodes": [
        {"id": "c1", "text": "t", "path_class": "core"},
        {"id": "c2", "text": "t", "path_class": "core"},
        {"id": "r1", "text": "t", "path_class": "rare_critical"},
        {"id": "b1", "text": "t", "path_class": "branch"},
        {"id": "b2", "text": "t", "path_class": "branch"},
        {"id": "b3", "text": "t", "path_class": "branch"},
        {"id": "o1", "text": "t", "path_class": "out_of_scope"},
    ]}
    mappings = [Mapping("e1", "task", ("c1", "b1", "b2", "b3", "o1"))]

    figures = exact_shares(coverage_report(graph, mappings, "r", map_info={}, mapper={}))

    assert figures["weighted"] == pytest.approx(3.1 / 5.1, abs=1e-12)
    assert figures["core_rare_critical"] == pytest.approx(1 / 3, abs=1e-12)
    assert figures["rare_critical"] == 0.0


def test_a_bare_floor_is_on_the_weighted_figure(tmp_path, capsys, monkeypatch):
    # weighted is 0.6078 and core_rare_critical 0.3333: a bare 0.5 passes only if the default metric is weighted
    graph = tmp_path / "need_graph.json"
    graph.write_text(json.dumps({"artifact_name": "x", "nodes": [
        {"id": "c1", "text": "t", "path_class": "core"},
        {"id": "c2", "text": "t", "path_class": "core"},
        {"id": "r1", "text": "t", "path_class": "rare_critical"},
        {"id": "b1", "text": "t", "path_class": "branch"},
        {"id": "b2", "text": "t", "path_class": "branch"},
        {"id": "b3", "text": "t", "path_class": "branch"},
    ]}))
    skill = _mapped_skill(tmp_path, monkeypatch, [{"id": "e", "needs": ["c1", "b1", "b2", "b3"]}])

    res = _run(capsys, str(skill), "--graph", str(graph), "--min", "0.5")

    assert res.returncode == 0, res.stderr


def test_a_floor_equal_to_the_share_passes(tmp_path, capsys, monkeypatch):
    nodes = [{"id": f"c{i}", "text": "t", "path_class": "core"} for i in range(4)]
    graph = tmp_path / "need_graph.json"
    graph.write_text(json.dumps({"artifact_name": "x", "nodes": nodes}))
    skill = _mapped_skill(tmp_path, monkeypatch, [{"id": "e", "needs": ["c0", "c1"]}])

    res = _run(capsys, str(skill), "--graph", str(graph), "--min", "core_rare_critical=0.5")

    assert res.returncode == 0, res.stderr


def test_an_unreadable_evals_directory_exits_2_not_a_traceback(tmp_path, capsys, monkeypatch):
    skill = _skill(tmp_path, ROWS)
    real_exists = Path.exists

    def exists(self, *args, **kwargs):
        if self == skill / "evals" / "evals.json" or self == skill:
            raise PermissionError(13, "Permission denied", str(self))
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)
    res = _run(capsys, str(skill), "--graph", str(_graph(tmp_path)))

    assert res.returncode == 2
    assert "Permission denied" in res.stderr


def test_out_whose_rejected_sibling_is_the_graph_is_refused(tmp_path, capsys):
    # save_artifact removes <out>.rejected after a valid save: an input at that path must not be deleted
    graph = _graph(tmp_path)
    sibling = graph.with_name("cov.json.rejected")
    graph.rename(sibling)
    before = sibling.read_bytes()

    res = _run(capsys, str(_skill(tmp_path, ROWS)), "--graph", str(sibling), "--out", str(tmp_path / "cov.json"))

    assert res.returncode == 2
    assert "--out would overwrite an input file" in res.stderr
    assert sibling.read_bytes() == before


def test_a_floor_on_a_class_the_graph_lacks_is_n_a_and_fails(tmp_path, capsys, monkeypatch):
    nodes = [{"id": f"c{i}", "text": "t", "path_class": "core"} for i in range(2)]
    graph = tmp_path / "need_graph.json"
    graph.write_text(json.dumps({"artifact_name": "x", "nodes": nodes}))
    skill = _mapped_skill(tmp_path, monkeypatch, [{"id": "e", "needs": ["c0"]}])

    res = _run(capsys, str(skill), "--graph", str(graph), "--min", "rare_critical=0.5")

    assert res.returncode == 1
    assert "FAIL: rare_critical coverage n/a < 0.500000" in res.stderr


def test_out_that_is_a_symlink_loop_exits_2_not_a_traceback(tmp_path, capsys, monkeypatch):
    # Python 3.11/3.12 raise RuntimeError from Path.resolve() on a loop; 3.13+ do not, so raise it here
    monkeypatch.chdir(tmp_path)
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self.name == "loop":
            raise RuntimeError("Symlink loop")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)

    res = _run(capsys, str(_skill(tmp_path, ROWS)), "--graph", str(_graph(tmp_path)), "--out", "loop")

    assert res.returncode == 2
    assert "cannot resolve" in res.stderr


def test_out_as_a_relative_path_to_an_input_is_refused(tmp_path, capsys, monkeypatch):
    skill = _skill(tmp_path, ROWS)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    victim = skill / "evals" / "evals.json"
    before = victim.read_bytes()

    res = _run(capsys, "../skill", "--graph", str(_graph(tmp_path)), "--out", "../skill/evals/evals.json")

    assert res.returncode == 2
    assert "--out would overwrite an input file" in res.stderr
    assert victim.read_bytes() == before


@pytest.mark.parametrize(("covered", "floor", "code"), [(6, "0.85714", 0), (2, "0.66669", 1)])
def test_a_floor_is_judged_on_the_unrounded_share(tmp_path, capsys, monkeypatch, covered, floor, code):
    # 6 of 7 core nodes is 0.857142... (rounds to 0.8571); 2 of 3 is 0.666666... (rounds to 0.6667)
    cores = 7 if covered == 6 else 3
    nodes = [{"id": f"c{i}", "text": "t", "path_class": "core"} for i in range(cores)]
    graph = tmp_path / "need_graph.json"
    graph.write_text(json.dumps({"artifact_name": "x", "nodes": nodes}))
    skill = _mapped_skill(tmp_path, monkeypatch, [{"id": "e", "needs": [f"c{i}" for i in range(covered)]}])

    res = _run(capsys, str(skill), "--graph", str(graph), "--min", f"core_rare_critical={floor}")

    assert res.returncode == code, res.stderr


def test_markdown_table_cells_escape_pipes_and_newlines(tmp_path, capsys, monkeypatch):
    rows = [{"id": "save|load", "needs": ["n1"]}, {"id": "two\nlines", "needs": ["n2", "n3"]}]
    res = _run(capsys, str(_mapped_skill(tmp_path, monkeypatch, rows)), "--graph", str(_graph(tmp_path)))

    assert res.returncode == 0, res.stderr
    assert "| save\\|load | evals.json | n1 | " in res.stdout
    assert "| two lines | evals.json | n2, n3 | " in res.stdout


def test_out_on_a_directory_is_a_controlled_error(tmp_path, capsys, monkeypatch):
    _stub(monkeypatch)
    res = _run(capsys, str(_skill(tmp_path, ROWS)), "--graph", str(_graph(tmp_path)), "--out", str(tmp_path))

    assert res.returncode == 2
    assert "Error: cannot write" in res.stderr and "Traceback" not in res.stderr


def test_same_files_same_report_and_digest_ignores_node_order(tmp_path):
    graph = _graph(tmp_path)
    mappings = [Mapping("save", "evals.json", ("n1",)), Mapping("big-file", "evals.json", ("n2", "n4"))]
    first = coverage_report(load_graph(graph), mappings, "skill", map_info={}, mapper={})
    second = coverage_report(load_graph(graph), mappings, "skill", map_info={}, mapper={})
    reordered = {"artifact_name": "dpnp-io", "nodes": list(reversed(NODES))}

    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert graph_digest(reordered) == first["graph"]["digest"]
    assert graph_digest({"nodes": NODES[:4]}) != first["graph"]["digest"]
    defaults = [{**n, "type": "intent", "confirmed_by": n.get("confirmed_by", "hypothesis"),
                 "note": "x"} for n in NODES]
    assert graph_digest({"nodes": defaults}) == first["graph"]["digest"]
    confirmed = [{**n, "confirmed_by": "user"} for n in NODES]
    assert graph_digest({"nodes": confirmed}) != first["graph"]["digest"]


def test_report_lists_uncovered_critical_nodes_and_classifies_each_eval(tmp_path, capsys, monkeypatch):
    _stub(monkeypatch)
    out = tmp_path / "cov.json"
    res = _run(capsys, str(_skill(tmp_path, ROWS)), "--graph", str(_graph(tmp_path)), "--out", str(out))
    report = load_artifact("eval_coverage", out)

    assert res.returncode == 0, res.stderr
    assert [g["id"] for g in report["gaps"]] == ["n3"]
    assert report["gaps"][0]["confirmed_by"] == "hypothesis"
    assert {e["id"]: e["relevance"] for e in report["evals"]} == {
        "save": "relevant_core", "big-file": "relevant_core", "plot": "out_of_scope", "css": "orphan",
    }
    # in scope: n1 1.0 + n2 1.0 + n3 1.0 + n4 0.7 = 3.7; covered n1, n2, n4 = 2.7
    assert report["coverage"]["weighted"] == pytest.approx(2.7 / 3.7, abs=1e-4)
    assert report["coverage"]["core_rare_critical"] == pytest.approx(2 / 3, abs=1e-4)
    assert report["coverage"]["rare_critical"] == 0.0
    assert (report["graph"]["hypotheses"], report["graph"]["in_scope"]) == (4, 4)


def test_graph_with_only_out_of_scope_nodes_has_no_coverage_figures(tmp_path):
    graph = {"artifact_name": "x", "nodes": [{"id": "n1", "text": "t", "path_class": "out_of_scope"}]}
    report = coverage_report(graph, [], "r", map_info={}, mapper={})

    assert report["coverage"] == {
        "weights": {"core": 1.0, "rare_critical": 1.0, "branch": 0.7, "supporting": 0.4,
                    "out_of_scope": 0.0},
        "weighted": None, "core_rare_critical": None, "rare_critical": None,
        "by_class": {c: {"covered": 0, "total": int(c == "out_of_scope")}
                     for c in ("core", "rare_critical", "branch", "supporting", "out_of_scope")},
    }


def test_markdown_omits_problems_and_says_none_without_gaps(tmp_path, capsys, monkeypatch):
    # v2 has no problems list: an id the mapper invents is dropped and counted in the mapper block
    rows = [{"id": "all", "needs": ["n1", "n2", "n3", "n9"]}]
    res = _run(capsys, str(_mapped_skill(tmp_path, monkeypatch, rows)), "--graph", str(_graph(tmp_path)))

    assert res.returncode == 0, res.stderr
    assert "- none" in res.stdout
    assert "Problems" not in res.stdout


def test_cli_rejects_a_floor_outside_0_1(capsys):
    for value in ("1.5", "high", "recall=0.5"):
        with refusal() as exc:
            build_parser().parse_args(["eval", "coverage", "x", "--graph", "g", "--min", value])
        assert exc.code == 2
    err = capsys.readouterr().err
    assert "must lie in 0-1, got 1.5" in err and "got 'recall'" in err


def test_cli_unknown_need_id_and_bad_inputs_exit_2(tmp_path, capsys, monkeypatch):
    graph = _graph(tmp_path)
    typo = _mapped_skill(tmp_path, monkeypatch, [{"id": "save", "needs": ["n9"]}])
    broken = tmp_path / "evals.json"
    broken.write_text("{not json")

    out = tmp_path / "cov.json"
    unknown = _run(capsys, str(typo), "--graph", str(graph), "--out", str(out))
    bad = _run(capsys, str(broken), "--graph", str(graph))
    missing = _run(capsys, str(tmp_path / "nope"), "--graph", str(graph))
    no_graph = _run(capsys, str(typo), "--graph", str(tmp_path / "none.json"))

    assert unknown.returncode == 0, unknown.stderr
    assert load_artifact("eval_coverage", out)["mapper"]["unknown_nodes"] == 1
    assert (bad.returncode, missing.returncode, no_graph.returncode) == (2, 2, 2)
    assert "not a skill-creator evals.json" in bad.stderr


def test_peripheral_eval_and_task_metadata_needs(tmp_path, capsys, monkeypatch):
    # the task.toml needs entry (n5, out of scope) is not read: the mapper's answer (n4, a branch) is what counts
    _stub(monkeypatch, {"task instruction: write chunks": ["n4"]})
    tasks = tmp_path / "tasks"
    task = tasks / "hdf5-write"
    task.mkdir(parents=True)
    (task / "task.toml").write_text('[metadata]\nneeds = ["n5"]\n')
    (task / "instruction.md").write_text("write chunks")
    out = tmp_path / "cov.json"

    res = _run(capsys, str(tasks), "--graph", str(_graph(tmp_path)), "--out", str(out))
    report = load_artifact("eval_coverage", out)

    assert res.returncode == 0, res.stderr
    assert [(e["id"], e["source"], e["nodes"]) for e in report["evals"]] == [("hdf5-write", "task", ["n4"])]
    assert report["evals"][0]["relevance"] == "relevant_peripheral"
    assert report["coverage"]["by_class"]["branch"] == {"covered": 1, "total": 1}


class NotFoundError(Exception):
    """Named as litellm's: an unknown model fails every later call alike (routing_stop reads the class name)."""


def test_a_run_wide_provider_error_stops_at_that_row_and_keeps_the_paid_mappings():
    rows = [EvalRow(str(i), "evals.json", f"eval {i}", f"d{i}") for i in range(3)]
    client = _Scripted(['{"nodes": ["n1"]}', NotFoundError("model not found"), '{"nodes": ["n1"]}'])
    built = build(_GRAPH_TWO, rows, {}, client=client, model="p/m", draws=1, corrections={})
    assert client.calls == 2  # the row after the refusal is never sent
    assert [e["id"] for e in built.entries] == ["0"]
    assert built.mapper["stopped"] == "permanent_error" and built.mapper["unmapped"] == 2
    assert built.failed == [] and built.stop_error == "model not found"


def test_a_transient_error_still_fails_one_row_and_the_run_goes_on():
    rows = [EvalRow(str(i), "evals.json", f"eval {i}", f"d{i}") for i in range(2)]
    client = _Scripted([RuntimeError("HTTP 500"), '{"nodes": ["n1"]}'])
    built = build(_GRAPH_TWO, rows, {}, client=client, model="p/m", draws=1, corrections={})
    assert client.calls == 2 and built.mapper["stopped"] is None and built.stop_error is None


def test_a_run_wide_error_exits_1_keeps_the_mappings_and_names_the_provider_error(tmp_path, monkeypatch, capsys):
    calls: list[str] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        calls.append(prompt)
        if len(calls) == 2:
            raise NotFoundError("model not found: us.anthropic.no-such-model")
        return json.dumps({"nodes": ["n1"]}), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    skill, graph = _skill(tmp_path), _graph(tmp_path)
    result = _run(capsys, str(skill), "--graph", str(graph))
    assert result.returncode == 1, result.stderr  # the contract's permanent provider error, not a budget stop (3)
    assert len(calls) == 2  # the two evals after the refusal are never sent
    assert "permanent error" in result.stderr and "model not found" in result.stderr
    assert "fix the provider error" in result.stderr
    kept = json.loads((tmp_path / "coverage-map.json").read_text())["entries"]
    assert [e["id"] for e in kept] == ["save"]


def test_a_run_wide_error_json_is_partial_with_no_budget_limit(tmp_path, monkeypatch, capsys):
    def transport(self, prompt, system, *, accept=None, draw=0):
        raise NotFoundError("model not found")

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    result = _run(capsys, str(_skill(tmp_path)), "--graph", str(_graph(tmp_path)), "--json")
    document = json.loads(result.stdout)
    assert result.returncode == 1
    assert document["status"] == "partial" and document["limits"] == []
    assert document["data"]["mapper"]["stopped"] == "permanent_error"
    assert document["data"]["mapper"]["unmapped"] == len(ROWS)  # the first refusal stops the run: no row is sent


def test_an_evals_file_without_an_evals_key_is_named_not_counted_as_zero(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    graph, root = _graph(tmp_path), tmp_path / "tasks"
    root.mkdir()
    (root / "evals.json").write_text(json.dumps({"cases": ROWS}))
    alone = _run(capsys, str(root), "--graph", str(graph))
    assert alone.returncode == 2 and prompts == []
    assert 'has no "evals" list (top-level keys: \'cases\')' in alone.stderr

    (root / "t1").mkdir()
    (root / "t1" / "task.toml").write_text("")
    (root / "t1" / "instruction.md").write_text("save a dpnp array")
    mixed = _run(capsys, str(root), "--graph", str(graph))
    assert mixed.returncode == 0 and "Warning: " in mixed.stderr and "'cases'" in mixed.stderr

    (root / "evals.json").write_text(json.dumps({"evals": []}))
    assert "Warning" not in _run(capsys, str(root), "--graph", str(graph)).stderr


def test_the_report_calls_its_gaps_hints_and_names_the_graph_noise(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    text = _run(capsys, str(_skill(tmp_path)), "--graph", str(_graph(tmp_path))).stdout
    assert "moved weighted coverage by about 0.08" in text
    assert "hints to check by hand, not confirmed gaps" in text
