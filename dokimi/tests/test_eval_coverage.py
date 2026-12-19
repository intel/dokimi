# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval coverage`: coverage of a need graph by the evals, mapped by dokimi into a sidecar (#331)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.artifacts import load_artifact
from dokimi.cli import build_parser
from dokimi.eval_coverage import (
    EvalRow,
    _task_text,
    coverage_report,
    exact_shares,
    graph_digest,
    load_graph,
    read_eval_rows,
    render_markdown,
)
from dokimi.eval_coverage_map import build, covered_nodes
from dokimi.files import InputError
from dokimi.novelty.client import LLMClient
from tests.cli_refusal import refusal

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
        prompts.append(prompt)
        eval_text = prompt.split("\nEVAL\n", 1)[1]
        nodes = next((v for k, v in answers.items() if f"prompt: {k}" in eval_text), [])
        return json.dumps({"nodes": nodes}), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    return prompts


def _run(capsys, *argv: str) -> SimpleNamespace:
    args = build_parser().parse_args(["eval", "coverage", *argv])
    with refusal() as outcome:
        args.func(args)
    out = capsys.readouterr()
    return SimpleNamespace(returncode=outcome.code, stdout=out.out, stderr=out.err)


def _tree_bytes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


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
    before = _tree_bytes(skill)
    first = tmp_path / "first.json"
    assert _run(capsys, str(skill), "--graph", str(graph), "--out", str(first)).returncode == 0
    assert len(prompts) == len(ROWS)
    assert (tmp_path / "coverage-map.json").is_file()
    assert _tree_bytes(skill) == before  # no eval file is written or changed

    prompts.clear()
    second = tmp_path / "second.json"
    assert _run(capsys, str(skill), "--graph", str(graph), "--out", str(second)).returncode == 0
    assert prompts == []
    assert json.loads(first.read_text())["coverage"] == json.loads(second.read_text())["coverage"]


def test_a_spend_cap_refusal_writes_no_map(tmp_path, monkeypatch, capsys):
    from dokimi.novelty.client import SpendCap, SpendCapReached

    _stub(monkeypatch)

    def refuse(self, model, **_):
        raise SpendCapReached("cap")

    monkeypatch.setattr(SpendCap, "before_call", refuse)
    skill, graph = _skill(tmp_path), _graph(tmp_path)
    result = _run(capsys, str(skill), "--graph", str(graph), "--max-calls", "1")
    assert result.returncode == 1 and "cap was reached" in result.stderr
    assert not (tmp_path / "coverage-map.json").exists()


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
    assert result.returncode == 2  # an InputError: the rerun is the fix
    assert "could not be mapped" in result.stderr and "'css'" in result.stderr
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
    rows = read_eval_rows(skill)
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
    assert [(e["id"], e["confirmed_by"], e["row_digest"]) for e in built.entries] == [("save", "user", "old")]


def test_a_terminal_bench_v1_task_is_mapped_by_its_instruction(tmp_path):
    task = tmp_path / "hello-world"
    task.mkdir()
    (task / "run-tests.sh").write_text("pytest\n")
    (task / "task.yaml").write_text("instruction: Write the word hello to /app/out.txt.\nparser_name: pytest\n")
    assert _task_text(task) == "task instruction: Write the word hello to /app/out.txt."


def test_an_unpriced_stop_is_not_reported_as_a_usd_cap(tmp_path, monkeypatch, capsys):
    from dokimi.novelty.client import SpendCap, SpendCapReached

    _stub(monkeypatch)

    def refuse(self, model, **_):
        raise SpendCapReached("the run stopped on a call with no known price", reason="no_price")

    monkeypatch.setattr(SpendCap, "before_call", refuse)
    result = _run(capsys, str(_skill(tmp_path)), "--graph", str(_graph(tmp_path)), "--max-usd", "1")
    assert result.returncode == 1
    assert "--max-usd cap" not in result.stderr and "no known price" in result.stderr


def test_default_mapper_is_the_model_the_experiments_measured():
    # EXPERIMENTS.md (issue #331) measured amazon-bedrock Sonnet; the judge default is a different model
    args = build_parser().parse_args(["eval", "coverage", "x", "--graph", "g"])
    assert args.extract_model == ("amazon-bedrock", "us.anthropic.claude-sonnet-5-5")
