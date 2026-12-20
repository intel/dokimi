# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval coverage --draft-evals``: draft evals for the uncovered core and rare_critical nodes (#331).

The drafts are paid, written to their own file, labelled as drafts in its envelope, and kept only when the
mapper maps each one back to its target node. The user's evals.json is never written.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

from dokimi.cli import build_parser
from dokimi.eval_coverage_map import read_map
from dokimi.novelty.client import LLMClient
from tests.cli_refusal import refusal
from tests.tree_digest import tree_bytes

DRAFT_ROW_KEYS = {"id", "prompt", "expected_output", "expectations"}

# n1 is covered by `save`; n2 (core) and n3 (rare_critical) and n4 (core) are not; n5 is a branch node; n6 out of scope.
GRAPH_NODES = [
    {"id": "n1", "text": "convert with asnumpy before numpy.save", "path_class": "core"},
    {"id": "n2", "text": "memory-map files larger than RAM", "path_class": "core"},
    {"id": "n3", "text": "keep allow_pickle=False for untrusted files", "path_class": "rare_critical"},
    {"id": "n4", "text": "reuse the cached plan", "path_class": "core"},
    {"id": "n5", "text": "choose HDF5 for chunked data", "path_class": "branch"},
    {"id": "n6", "text": "plot the array", "path_class": "out_of_scope"},
]
ROWS = [{"id": "save", "prompt": "save a dpnp array", "expected_output": "uses asnumpy"}]
ANSWERS = {"save a dpnp array": ["n1"]}


class NotFoundError(Exception):
    """Named as litellm's: an unknown model fails every later call alike."""


def _write_skill(tmp_path: Path) -> tuple[Path, Path]:
    skill = tmp_path / "skill"
    (skill / "evals").mkdir(parents=True)
    (skill / "evals" / "evals.json").write_text(json.dumps({"skill_name": "dpnp-io", "evals": ROWS}))
    graph = tmp_path / "need_graph.json"
    graph.write_text(json.dumps({"artifact_name": "dpnp-io", "nodes": GRAPH_NODES}))
    return skill, graph


def _draft_reply(target: str, mapped_to: str | None, *, broken: bool = False) -> str:
    """The generator's reply: a draft whose text names ``mapped_to`` (the stub mapper answers from that marker)."""
    if broken:
        return "I cannot write that eval."
    marker = f"TARGET:{mapped_to or target}"
    return json.dumps({"prompt": f"Process a file for {target} ({marker})",
                       "expected_output": f"The agent handles {target} ({marker})",
                       "expectations": [f"the agent handles {target}"]})


def _stub(monkeypatch, behaviour: dict[str, dict] | None = None, *, fail_on: str | None = None):
    """A model that writes drafts (``behaviour[target]``: ``mapped_to`` or ``broken``) and maps evals.

    The mapper answers from a ``TARGET:nX`` marker in the eval text, else from ``ANSWERS``. ``fail_on`` raises
    that exception class on the first call that carries the given marker in its prompt.
    """
    behaviour = behaviour or {}
    prompts: list[str] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        if self.cap is not None:
            self.cap.before_call(self.model)
        prompts.append(prompt)
        if fail_on is not None and fail_on in prompt:
            raise NotFoundError("model not found")
        if "\nEVAL\n" in prompt:  # the mapper
            eval_text = prompt.split("\nEVAL\n", 1)[1]
            nodes = re.findall(r"TARGET:(n\d+)", eval_text)
            if not nodes:
                nodes = next((v for k, v in ANSWERS.items() if k in eval_text), [])
            return json.dumps({"nodes": nodes}), None
        target = re.search(r"TARGET NODE \((n\d+)\)", prompt).group(1)
        spec = behaviour.get(target, {})
        return _draft_reply(target, spec.get("mapped_to"), broken=spec.get("broken", False)), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    return prompts


def _run(capsys, *argv: str) -> SimpleNamespace:
    args = build_parser().parse_args(["eval", "coverage", *argv])
    with refusal() as outcome:
        args.func(args)
    out = capsys.readouterr()
    return SimpleNamespace(returncode=outcome.code, stdout=out.out, stderr=out.err)


def _targets_asked(prompts: list[str]) -> list[str]:
    return [re.search(r"TARGET NODE \((n\d+)\)", p).group(1) for p in prompts if "TARGET NODE (" in p]


def test_targets_are_the_uncovered_core_and_rare_critical_nodes_rare_first(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out))
    assert result.returncode == 0, result.stderr
    assert _targets_asked(prompts) == ["n3", "n2", "n4"]  # not n5 (branch), not n6 (out of scope), not n1 (covered)


def test_a_draft_that_maps_back_to_its_target_is_kept_and_a_miss_is_dropped(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n5"}, "n4": {"broken": True}})
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out))
    assert result.returncode == 1, result.stderr  # the generator failed on n4: a failed model call exits 1
    document = json.loads(out.read_text())
    assert [row["id"] for row in document["evals"]] == ["draft-n2"]
    by_node = {t["node"]: t for t in document["targets"]}
    assert by_node["n2"]["outcome"] == "kept"
    assert by_node["n3"]["outcome"] == "missed" and by_node["n3"]["mapped"] == ["n5"]
    assert by_node["n4"]["outcome"] == "failed"
    assert document["self_check"] == {"checked": 2, "kept": 1, "missed": 1, "hit_rate": 0.5}


def test_draft_rows_have_the_user_row_shape_and_the_envelope_says_draft(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}})
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    assert _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out)).returncode == 0
    document = json.loads(out.read_text())
    assert document["artifact_name"] == "eval_drafts" and document["draft"] is True
    assert all(set(row) == DRAFT_ROW_KEYS for row in document["evals"])  # no label, no target inside a row
    assert all(isinstance(row["expectations"], list) and row["expectations"] for row in document["evals"])


def test_drafts_never_touch_the_users_evals_or_the_map_of_their_rows(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}})
    skill, graph = _write_skill(tmp_path)
    before = tree_bytes(skill)
    out = tmp_path / "drafts.json"
    assert _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out)).returncode == 0
    assert tree_bytes(skill) == before
    assert {k[1] for k in read_map(tmp_path / "coverage-map.json")} == {"save"}  # drafts are not mapped as evals


def test_a_draft_id_never_collides_with_an_existing_eval_id(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}})
    skill, graph = _write_skill(tmp_path)
    rows = [*ROWS, {"id": "draft-n2", "prompt": "a user's own eval", "expected_output": "x"}]
    (skill / "evals" / "evals.json").write_text(json.dumps({"skill_name": "dpnp-io", "evals": rows}))
    out = tmp_path / "drafts.json"
    assert _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out)).returncode == 0
    ids = [row["id"] for row in json.loads(out.read_text())["evals"]]
    assert "draft-n2" not in ids and len(ids) == len(set(ids)) == 3


def test_a_partial_map_writes_no_drafts_and_exits_by_the_map(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, fail_on="prompt: save a dpnp array")  # the one eval cannot be mapped: a permanent error
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out))
    assert result.returncode == 1 and not out.exists()
    assert "drafts not written" in result.stderr


def test_a_run_wide_error_while_drafting_keeps_the_kept_drafts_and_exits_1(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch, {"n2": {"mapped_to": "n2"}}, fail_on="TARGET NODE (n3)")
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out))
    assert result.returncode == 1, result.stderr
    assert _targets_asked(prompts) == ["n3"]  # the refusal on the first target stops the drafting
    document = json.loads(out.read_text())
    assert document["status"] == "partial" and document["stopped"] == "permanent_error"
    assert document["evals"] == [] and document["not_attempted"] == 2  # n3 stopped; n2 and n4 never asked


def test_a_cap_while_drafting_keeps_the_finished_drafts_and_exits_3(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch, {"n3": {"mapped_to": "n3"}, "n2": {"mapped_to": "n2"}})
    skill, graph = _write_skill(tmp_path)
    assert _run(capsys, str(skill), "--graph", str(graph)).returncode == 0  # the map, paid for once
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out), "--max-calls", "3")
    assert result.returncode == 3, result.stderr
    document = json.loads(out.read_text())
    assert document["status"] == "partial" and document["stopped"] == "call_cap"
    assert [row["id"] for row in document["evals"]] == ["draft-n3"]  # n3: generated and checked; n2 stopped unchecked
    assert {t["node"]: t["outcome"] for t in document["targets"]} == {"n3": "kept", "n2": "stopped"}
    assert document["not_attempted"] == 1  # n4


def test_drafts_output_that_would_overwrite_the_users_evals_is_refused(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    skill, graph = _write_skill(tmp_path)
    evals = skill / "evals" / "evals.json"
    before = evals.read_bytes()
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(evals))
    assert result.returncode == 2 and evals.read_bytes() == before
    assert "would overwrite an input file" in result.stderr


def test_drafts_output_that_is_the_map_is_refused(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    skill, graph = _write_skill(tmp_path)
    result = _run(capsys, str(skill), "--graph", str(graph), "--map", str(tmp_path / "m.json"),
                  "--draft-evals", str(tmp_path / "m.json"))
    assert result.returncode == 2 and not (tmp_path / "m.json").exists()


def test_a_floor_failure_on_a_whole_map_is_judged_even_when_a_draft_call_fails(tmp_path, monkeypatch, capsys):
    """The floor is judged on the map alone: one unparseable draft reply must not hide the fail verdict."""
    _stub(monkeypatch, {"n2": {"broken": True}})
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out), "--min", "0.9", "--json")
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["verdict"] == "fail"
    assert "FAIL: " in result.stderr


def test_a_floor_failure_outranks_a_draft_cap_stop_and_keeps_its_exit_1(tmp_path, monkeypatch, capsys):
    _stub(monkeypatch)
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out), "--max-calls", "3",
                  "--min", "0.9", "--json")
    assert result.returncode == 1, result.stderr  # not 3: the map is whole and the floor failed
    document = json.loads(result.stdout)
    assert document["verdict"] == "fail" and document["status"] == "budget_stopped"
    assert "FAIL: " in result.stderr


def test_a_drafting_cap_stop_says_a_rerun_drafts_every_target_again(tmp_path, monkeypatch, capsys):
    """A rerun starts from the first target and replaces the file, so the message must not promise a resume."""
    _stub(monkeypatch)
    skill, graph = _write_skill(tmp_path)
    out = tmp_path / "drafts.json"
    result = _run(capsys, str(skill), "--graph", str(graph), "--draft-evals", str(out), "--max-calls", "3")
    assert result.returncode == 3, result.stderr
    assert "a rerun drafts every target again and replaces the drafts file" in result.stderr
    assert "draft the rest" not in result.stderr
