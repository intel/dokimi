# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval draft-evals``: draft evals for the uncovered core and rare_critical nodes (#331).

A separate paid leaf. It reads the graph and the coverage map that ``eval coverage`` wrote, maps nothing itself,
and writes only its own draft file. Each draft names its target, graph digest, model and prompt version, and is
kept only when the mapper maps it back to its node. The user's evals and the map are never written.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from dokimi.cli import build_parser
from dokimi.eval_coverage import graph_digest
from dokimi.eval_coverage_map import read_map
from dokimi.novelty.client import LLMClient
from tests.cli_refusal import refusal
from tests.tree_digest import tree_bytes

MODEL = "amazon-bedrock/us.anthropic.claude-sonnet-5-5"
SECRET = "sk-live-" + "a" * 16  # low entropy: gitleaks' generic-api-key rule flags a random-looking literal

# n1 is covered by `save`; n2 (core) and n3 (rare_critical) and n4 (core) are not; n5 is a branch node; n6 out of scope.
GRAPH_NODES = [
    {"id": "n1", "text": "convert with asnumpy before numpy.save", "path_class": "core"},
    {"id": "n2", "text": "memory-map files larger than RAM", "path_class": "core"},
    {"id": "n3", "text": "keep allow_pickle=False for untrusted files", "path_class": "rare_critical"},
    {"id": "n4", "text": "reuse the cached plan", "path_class": "core"},
    {"id": "n5", "text": "choose HDF5 for chunked data", "path_class": "branch"},
    {"id": "n6", "text": "plot the array", "path_class": "out_of_scope"},
]
ROWS = [{"id": "save", "prompt": "save a dpnp array", "expected_output": "uses asnumpy", "checks": ["uses asnumpy"]}]
ANSWERS = {"save a dpnp array": ["n1"]}


class NotFoundError(Exception):
    """Named as litellm's: an unknown model fails every later call alike."""


def _write_skill(tmp_path: Path, rows: list[dict] = ROWS) -> tuple[Path, Path]:
    skill = tmp_path / "skill"
    (skill / "evals").mkdir(parents=True)
    (skill / "evals" / "evals.json").write_text(json.dumps({"skill_name": "dpnp-io", "evals": rows}))
    graph = tmp_path / "need_graph.json"
    graph.write_text(json.dumps({"artifact_name": "dpnp-io", "nodes": GRAPH_NODES}))
    return skill, graph


def _draft_reply(prompt: str, target: str, mapped_to: str | None, *, broken: bool = False) -> str:
    """The drafter's reply, in the list key the prompt asks for; the marker names the node the mapper maps it to."""
    if broken:
        return "I cannot write that eval."
    key = re.search(r'"expected_output": "\.\.\.", "(\w+)"', prompt).group(1)
    marker = f"TARGET:{mapped_to or target}"
    return json.dumps({"prompt": f"Process a file for {target} ({marker})",
                       "expected_output": f"The agent handles {target} ({marker})",
                       key: [f"the agent handles {target}"]})


def _stub(monkeypatch, behaviour: dict[str, dict] | None = None, *, fail_on: str | None = None,
          fail_with: Exception | None = None):
    """A model that writes drafts (``behaviour[target]``: ``mapped_to`` or ``broken``) and maps evals.

    The mapper answers from a ``TARGET:nX`` marker in the eval text, else from ``ANSWERS``. ``fail_on`` raises
    ``fail_with`` on the first call whose prompt carries that marker.
    """
    behaviour = behaviour or {}
    prompts: list[str] = []

    def transport(self, prompt, system, *, accept=None, draw=0):
        if self.cap is not None:
            self.cap.before_call(self.model)
        prompts.append(prompt)
        if fail_on is not None and fail_on in prompt:
            raise fail_with
        if "\nEVAL\n" in prompt:  # the mapper
            eval_text = prompt.split("\nEVAL\n", 1)[1]
            nodes = re.findall(r"TARGET:(n\d+)", eval_text)
            if not nodes:
                nodes = next((v for k, v in ANSWERS.items() if k in eval_text), [])
            return json.dumps({"nodes": nodes}), None
        target = re.search(r"TARGET NODE \((n\d+)\)", prompt).group(1)
        spec = behaviour.get(target, {})
        return _draft_reply(prompt, target, spec.get("mapped_to"), broken=spec.get("broken", False)), None

    monkeypatch.setattr(LLMClient, "_default_transport", transport)
    return prompts


def _run(capsys, *argv: str) -> SimpleNamespace:
    args = build_parser().parse_args(["eval", *argv])
    with refusal() as outcome:
        args.func(args)
    out = capsys.readouterr()
    return SimpleNamespace(returncode=outcome.code, stdout=out.out, stderr=out.err)


def _map(capsys, skill: Path, graph: Path, *extra: str) -> SimpleNamespace:
    return _run(capsys, "coverage", str(skill), "--graph", str(graph), *extra)


def _draft(capsys, skill: Path, graph: Path, out: Path, *extra: str) -> SimpleNamespace:
    return _run(capsys, "draft-evals", str(skill), "--graph", str(graph), "--draft-evals", str(out), *extra)


def _draft_targets(prompts: list[str]) -> list[str]:
    return [re.search(r"TARGET NODE \((n\d+)\)", p).group(1) for p in prompts if "TARGET NODE (" in p]


def _mapped(tmp_path: Path, capsys, monkeypatch, behaviour=None, rows: list[dict] = ROWS):
    """Map the evals (paid once) and return the prompts list, the skill, the graph and the drafts path."""
    prompts = _stub(monkeypatch, behaviour)
    skill, graph = _write_skill(tmp_path, rows)
    assert _map(capsys, skill, graph).returncode == 0
    return prompts, skill, graph, tmp_path / "drafts.json"


def test_targets_are_the_uncovered_core_and_rare_critical_nodes_rare_first(tmp_path, monkeypatch, capsys):
    prompts, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch)
    start = len(prompts)
    assert _draft(capsys, skill, graph, out).returncode == 0
    assert _draft_targets(prompts[start:]) == ["n3", "n2", "n4"]  # not n5 (branch), not n6 (out of scope), not n1


def test_a_draft_that_maps_back_to_its_target_is_kept_and_a_miss_is_dropped(tmp_path, monkeypatch, capsys):
    prompts, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch,
                                         {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n5"},
                                          "n4": {"broken": True}})
    result = _draft(capsys, skill, graph, out)
    assert result.returncode == 1, result.stderr  # the drafter failed on n4: a failed model call exits 1
    document = json.loads(out.read_text())
    assert [e["target"] for e in document["evals"]] == ["n2"]
    by_node = {t["node"]: t for t in document["targets"]}
    assert by_node["n2"]["outcome"] == "kept"
    assert by_node["n3"]["outcome"] == "missed" and by_node["n3"]["mapped"] == ["n5"]
    assert by_node["n4"]["outcome"] == "failed"
    assert document["self_check"] == {"checked": 2, "kept": 1, "missed": 1, "hit_rate": 0.5}


@pytest.mark.outcome("cjm-eval-draft-evals")
def test_each_kept_draft_names_its_target_graph_digest_model_and_prompt_version(tmp_path, monkeypatch, capsys):
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch,
                                   {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}})
    assert _draft(capsys, skill, graph, out).returncode == 0
    document = json.loads(out.read_text())
    assert document["artifact_name"] == "eval_drafts" and document["draft"] is True
    assert document["graph"]["digest"] == graph_digest(json.loads(graph.read_text()))
    for entry in document["evals"]:
        assert entry["graph_digest"] == document["graph"]["digest"]
        assert entry["model"] == MODEL and entry["prompt_version"] == "eval-drafts.v1"
        assert entry["target"] in {"n2", "n3", "n4"}
        assert entry["row"]["id"] == f"draft-{entry['target']}"


@pytest.mark.parametrize("key", ["checks", "assertions", "expectations"])
def test_draft_rows_mirror_the_expectation_key_the_user_rows_use(tmp_path, monkeypatch, capsys, key):
    rows = [{"id": "save", "prompt": "save a dpnp array", "expected_output": "uses asnumpy", key: ["uses asnumpy"]}]
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch,
                                   {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}},
                                   rows=rows)
    assert _draft(capsys, skill, graph, out).returncode == 0
    document = json.loads(out.read_text())
    assert document["expectation_key"] == key
    for entry in document["evals"]:
        assert set(entry["row"]) == {"id", "prompt", "expected_output", key}  # the user's shape, no other key
        assert isinstance(entry["row"][key], list) and entry["row"][key]


def test_draft_rows_fall_back_to_the_skill_creator_shape_when_no_row_has_an_expectation_key(tmp_path, monkeypatch, capsys):
    rows = [{"id": "save", "prompt": "save a dpnp array", "expected_output": "uses asnumpy"}]
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch,
                                   {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}},
                                   rows=rows)
    assert _draft(capsys, skill, graph, out).returncode == 0
    document = json.loads(out.read_text())
    assert document["expectation_key"] == "expectations"
    assert all(set(e["row"]) == {"id", "prompt", "expected_output", "expectations"} for e in document["evals"])


def test_drafts_never_touch_the_users_evals_or_the_map(tmp_path, monkeypatch, capsys):
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch,
                                   {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}})
    before_skill, before_map = tree_bytes(skill), (tmp_path / "coverage-map.json").read_bytes()
    assert _draft(capsys, skill, graph, out).returncode == 0
    assert tree_bytes(skill) == before_skill
    assert (tmp_path / "coverage-map.json").read_bytes() == before_map
    assert {k[1] for k in read_map(tmp_path / "coverage-map.json")} == {"save"}


def test_a_draft_id_never_collides_with_an_existing_eval_id(tmp_path, monkeypatch, capsys):
    rows = [*ROWS, {"id": "draft-n2", "prompt": "a user's own eval", "expected_output": "x", "checks": ["x"]}]
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch,
                                   {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}},
                                   rows=rows)
    assert _draft(capsys, skill, graph, out).returncode == 0
    ids = [e["row"]["id"] for e in json.loads(out.read_text())["evals"]]
    assert "draft-n2" not in ids and len(ids) == len(set(ids)) == 3


def test_an_eval_with_no_map_entry_is_an_input_error_before_any_model_call(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _write_skill(tmp_path)  # no `eval coverage` run: the map does not exist
    out = tmp_path / "drafts.json"
    result = _draft(capsys, skill, graph, out)
    assert result.returncode == 2 and prompts == [] and not out.exists()
    assert "run `dokimi eval coverage` on the evals first" in result.stderr


def test_a_map_made_with_another_model_is_an_input_error_before_any_model_call(tmp_path, monkeypatch, capsys):
    prompts, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch)
    start = len(prompts)
    result = _draft(capsys, skill, graph, out, "--extract-model", "amazon-bedrock/other-model")
    assert result.returncode == 2 and len(prompts) == start and not out.exists()


def test_a_run_wide_error_while_drafting_keeps_the_kept_drafts_and_exits_1(tmp_path, monkeypatch, capsys):
    prompts, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch, {"n2": {"mapped_to": "n2"}})
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}}, fail_on="TARGET NODE (n3)", fail_with=NotFoundError("model not found"))
    result = _draft(capsys, skill, graph, out)
    assert result.returncode == 1, result.stderr
    document = json.loads(out.read_text())
    assert document["status"] == "partial" and document["stopped"] == "permanent_error"
    assert document["evals"] == [] and document["not_attempted"] == 2  # n3 stopped; n2 and n4 never asked


def test_a_cap_while_drafting_keeps_the_finished_drafts_and_exits_3(tmp_path, monkeypatch, capsys):
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch, {"n3": {"mapped_to": "n3"}, "n2": {"mapped_to": "n2"}})
    result = _draft(capsys, skill, graph, out, "--max-calls", "3")
    assert result.returncode == 3, result.stderr
    document = json.loads(out.read_text())
    assert document["status"] == "partial" and document["stopped"] == "call_cap"
    assert [e["target"] for e in document["evals"]] == ["n3"]  # n3: generated and checked; n2 stopped unchecked
    assert {t["node"]: t["outcome"] for t in document["targets"]} == {"n3": "kept", "n2": "stopped"}
    assert document["not_attempted"] == 1  # n4
    assert "a rerun drafts every target again and replaces the drafts file" in result.stderr


@pytest.mark.parametrize("truncated", [False, True], ids=["usable", "cut"])
def test_a_self_check_with_no_price_still_keeps_its_paid_draft_before_the_stop(truncated):
    from dokimi.eval_drafts import run_drafts
    from dokimi.novelty.client import SpendCapReached

    class Client:
        def text(self, prompt, *, system=None, accept=None, draw=0):
            if "\nEVAL\n" in prompt:  # the self-check: paid, with a reply, but no price under --max-usd
                exc = SpendCapReached("no price is known", reason="no_price")
                exc.reply, exc.truncated = json.dumps({"nodes": ["n3"]}), truncated
                raise exc
            target = re.search(r"TARGET NODE \((n\d+)\)", prompt).group(1)
            return _draft_reply(prompt, target, None)

    graph = {"artifact_name": "dpnp-io", "nodes": GRAPH_NODES}
    targets = [GRAPH_NODES[2], GRAPH_NODES[1]]  # n3 (rare_critical), then n2
    payload = run_drafts(Client(), graph, targets, [], root="skill", model=MODEL)
    assert payload["stopped"] == "no_price" and payload["not_attempted"] == 1  # n2 never asked
    if truncated:  # a cut reply is no answer: the target stops unchecked
        assert payload["evals"] == [] and payload["targets"][0]["outcome"] == "stopped"
        assert payload["self_check"]["checked"] == 0
    else:
        assert [e["target"] for e in payload["evals"]] == ["n3"] and payload["targets"][0]["outcome"] == "kept"
        assert payload["self_check"]["checked"] == 1


def test_a_provider_error_is_redacted_before_the_drafts_file_keeps_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DOKIMI_TEST_API_KEY", SECRET)
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch, {"n2": {"mapped_to": "n2"}})
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}}, fail_on="TARGET NODE (n3)",
          fail_with=NotFoundError(f"model not found, key {SECRET}"))
    assert _draft(capsys, skill, graph, out).returncode == 1
    text = out.read_text()
    assert SECRET not in text and "[REDACTED]" in text  # the stop error, not only the reason
    assert SECRET not in tmp_path.joinpath("drafts.json").read_text()


def test_a_secret_that_crosses_the_200th_character_of_a_permanent_error_is_redacted_whole(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DOKIMI_TEST_API_KEY", SECRET)
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch, {"n2": {"mapped_to": "n2"}})
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}}, fail_on="TARGET NODE (n3)",
          fail_with=NotFoundError("x" * 190 + SECRET + " end"))
    assert _draft(capsys, skill, graph, out).returncode == 1
    text = out.read_text()
    assert SECRET[:8] not in text and "[REDACTED]" in text  # the cut must not leave a secret prefix behind


def test_a_draft_output_gets_the_same_write_probe_as_eval_coverage_out(tmp_path, monkeypatch):
    from dokimi.commands import _output
    from dokimi.commands.eval_draft_evals import check_draft_output
    from dokimi.files import InputError

    probed = []

    def refuse(path, **kwargs):
        probed.append(path)
        raise InputError(f"cannot write --draft-evals {path}")

    monkeypatch.setattr(_output, "check_artifact_output", refuse)
    with pytest.raises(InputError, match="cannot write --draft-evals"):
        check_draft_output(str(tmp_path / "drafts.json"), set(), tmp_path / "map.json")
    assert probed == [str(tmp_path / "drafts.json")]


def test_a_failed_draft_call_reason_is_redacted_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DOKIMI_TEST_API_KEY", SECRET)
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch, {"n2": {"mapped_to": "n2"}})
    _stub(monkeypatch, {"n2": {"mapped_to": "n2"}}, fail_on="TARGET NODE (n3)",
          fail_with=RuntimeError(f"transient, token {SECRET}"))
    result = _draft(capsys, skill, graph, out)
    assert result.returncode == 1 and SECRET not in out.read_text()
    assert [t for t in json.loads(out.read_text())["targets"] if t["node"] == "n3"][0]["reason"].count("[REDACTED]") == 1


@pytest.mark.parametrize("target", ["evals", "map", "rejected map"])
def test_a_draft_output_that_would_overwrite_an_input_is_refused_before_any_model_call(tmp_path, monkeypatch, capsys, target):
    prompts, skill, graph, _ = _mapped(tmp_path, capsys, monkeypatch)
    start = len(prompts)
    paths = {"evals": skill / "evals" / "evals.json", "map": tmp_path / "coverage-map.json",
             "rejected map": tmp_path / "coverage-map.json.rejected"}  # a map save unlinks it as stale
    path = paths[target]
    if not path.exists():
        path.write_text("{}")
    before = path.read_bytes()
    result = _draft(capsys, skill, graph, path)
    assert result.returncode == 2 and path.read_bytes() == before and len(prompts) == start
    assert "would overwrite an input file" in result.stderr


def test_a_draft_output_that_cannot_be_written_is_refused_before_any_model_call(tmp_path, monkeypatch, capsys):
    prompts, skill, graph, _ = _mapped(tmp_path, capsys, monkeypatch)
    start = len(prompts)
    real = tmp_path / "real.json"
    real.write_text("{}")
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    cases = {
        "a symlink": tmp_path / "link.json",
        "a symlink loop": tmp_path / "loop",
        "a missing directory": tmp_path / "no-such-dir" / "drafts.json",
        "a directory": tmp_path,
    }
    cases["a symlink"].symlink_to(real)
    for label, path in cases.items():
        result = _draft(capsys, skill, graph, path)
        assert result.returncode == 2, label
        assert len(prompts) == start, label  # nothing paid for
    assert real.read_text() == "{}"


@pytest.mark.parametrize("exc", [NotFoundError(f"model not found, key {SECRET}"), RuntimeError(f"token {SECRET}")],
                         ids=["permanent", "failed"])
def test_a_coverage_provider_error_is_redacted_in_the_map_run_output(tmp_path, monkeypatch, capsys, exc):
    monkeypatch.setenv("DOKIMI_TEST_API_KEY", SECRET)
    _stub(monkeypatch, fail_on="save a dpnp array", fail_with=exc)
    skill, graph = _write_skill(tmp_path)
    result = _map(capsys, skill, graph, "--json")
    output = result.stdout + result.stderr
    assert SECRET not in output and "[REDACTED]" in output


def test_a_no_price_stop_says_to_price_the_model_not_to_raise_the_cap():
    from dokimi.commands.eval_draft_evals import _stop_message

    message = _stop_message("no_price", {"not_attempted": 2, "stop_error": None})
    assert "raise the cap" not in message and "price the model" in message and "2 target(s)" in message


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")
def test_a_draft_output_that_is_a_fifo_is_refused_before_any_model_call(tmp_path):
    from dokimi.commands.eval_draft_evals import check_draft_output
    from dokimi.files import InputError

    fifo = tmp_path / "drafts.json"
    os.mkfifo(fifo)  # the save would block on it, with no reader, after the paid calls
    with pytest.raises(InputError, match="not a regular file"):
        check_draft_output(str(fifo), set(), tmp_path / "map.json")


def test_a_draft_output_inside_a_controlled_task_is_refused_before_any_model_call(tmp_path):
    from dokimi.commands.eval_draft_evals import check_draft_output
    from dokimi.files import InputError

    task = tmp_path / "task"
    task.mkdir()
    (task / "check.py").write_text("x")
    with pytest.raises(InputError, match="outside the task directories"):
        check_draft_output(str(task / "drafts.json"), set(), tmp_path / "map.json", controlled=[task])
    check_draft_output(str(task / "drafts.json"), set(), tmp_path / "map.json")  # without controls, it is allowed


def test_a_draft_output_inside_a_controlled_task_is_refused_before_the_write_probe_touches_it(tmp_path, monkeypatch):
    from dokimi.commands import _output
    from dokimi.commands.eval_draft_evals import check_draft_output
    from dokimi.files import InputError

    task = tmp_path / "task"
    task.mkdir()
    probed = []
    monkeypatch.setattr(_output, "check_artifact_output", lambda path, **kwargs: probed.append(path))
    with pytest.raises(InputError, match="outside the task directories"):
        check_draft_output(str(task / "drafts.json"), set(), tmp_path / "map.json", controlled=[task])
    assert probed == []  # the probe writes a temp file beside the target: never in a control task


def test_eval_coverage_has_no_drafting_flag_and_makes_no_drafting_call(tmp_path, monkeypatch, capsys):
    prompts = _stub(monkeypatch)
    skill, graph = _write_skill(tmp_path)
    with pytest.raises(SystemExit):
        build_parser().parse_args(["eval", "coverage", str(skill), "--graph", str(graph), "--draft-evals", "x.json"])
    assert _map(capsys, skill, graph).returncode == 0
    assert not any("TARGET NODE (" in p for p in prompts)


def test_the_draft_leaf_writes_its_result_as_cli_output_with_the_cost_block(tmp_path, monkeypatch, capsys):
    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch,
                                   {"n2": {"mapped_to": "n2"}, "n3": {"mapped_to": "n3"}, "n4": {"mapped_to": "n4"}})
    result = _run(capsys, "draft-evals", str(skill), "--graph", str(graph), "--draft-evals", str(out), "--json")
    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["status"] == "complete" and document["verdict"] is None
    assert document["artifacts"] == {"drafts": str(out)} and "cost" in document
    assert out.exists()


def test_a_draft_write_failure_names_the_draft_leaf_in_the_json_envelope(tmp_path, monkeypatch, capsys):
    from dokimi import artifacts

    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch)

    def disk_full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(artifacts, "save_artifact", disk_full)
    result = _draft(capsys, skill, graph, out, "--json")
    document = json.loads(result.stdout)
    assert document["kind"] == "eval draft-evals"
    assert document["status"] == "failed" and document["error"]["code"] == "input"


def test_a_draft_write_failure_keeps_a_recovery_copy_of_the_paid_drafts(tmp_path, monkeypatch, capsys):
    from dokimi import artifacts

    _, skill, graph, out = _mapped(tmp_path, capsys, monkeypatch)
    save = artifacts.save_artifact

    def disk_full_at_out(kind, payload, path, *args, **kwargs):
        if Path(path) == out:
            raise OSError(28, "No space left on device")
        return save(kind, payload, path, *args, **kwargs)

    monkeypatch.setattr(artifacts, "save_artifact", disk_full_at_out)
    result = _draft(capsys, skill, graph, out)
    assert result.returncode == 2 and not out.exists()
    copy = Path(re.search(r"A copy is saved to (\S+)", result.stderr).group(1))
    assert [e["target"] for e in json.loads(copy.read_text())["evals"]] == ["n3", "n2", "n4"]
