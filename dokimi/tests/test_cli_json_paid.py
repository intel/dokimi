# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--json`` on the guarded paid leaves (#94 F2): the dry-run estimate, the budget refusal (exit 3), the success
document and an input error's ``next``. Every model client is mocked; no test calls a paid model.

Part of #94.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import dokimi.skill_coverage as sc
from dokimi import cli, llm_pricing
from dokimi.commands import personas as personas_cmd
from dokimi.commands import skill_coverage as coverage_cmd
from dokimi.commands import tools as tools_cmd
from dokimi.defaults import DEFAULT_GENERATOR_MODEL
from dokimi.artifacts import ArtifactValidationError, validate_artifact
from dokimi.metrics.usage import UsageRecord
from dokimi.novelty import client as client_mod
from dokimi.personas import generator as generator_mod
from dokimi.skill_coverage import SkillCoverageError
from dokimi.spend import Spend, SpendCap

GROUPS = Path(__file__).resolve().parent / "fixtures" / "tool_preference" / "groups.json"
PERSONA = {"id": "hpc_dev", "name": "HPC Developer", "description": "Writes parallel loops.",
           "skill_level": "advanced", "concerns": ["overhead"], "typical_questions": ["How?"]}


def _cli(monkeypatch, capsys, *argv: str) -> tuple[int, dict[str, Any]]:
    """Run the CLI; return its exit code and the one cli_output.v1 document it printed on stdout."""
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    out = capsys.readouterr().out
    return code, json.loads(out)


def _assert_help_next(doc: dict[str, Any], leaf: list[str]) -> None:
    """An input error names the leaf's own --help as its one step, and that step spends nothing."""
    assert doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert len(doc["next"]) == 1
    step = doc["next"][0]
    assert step["argv"][-1] == "--help" and step["argv"][:-1] == ["dokimi", *leaf]
    assert step["spends"] is False and step["est_usd"] == 0


@pytest.fixture
def no_client(monkeypatch):
    """A model client built or called fails the test: a dry run and a refused cap must make neither."""

    def refuse(*_a, **_k):
        raise AssertionError("a model client was built or called")

    monkeypatch.setattr(personas_cmd, "PersonaGenerator", refuse)
    monkeypatch.setattr(generator_mod, "LLM", refuse)
    monkeypatch.setattr(generator_mod, "Invoker", refuse)
    monkeypatch.setattr(coverage_cmd, "_client", refuse)
    monkeypatch.setattr(client_mod.LLMClient, "__init__", refuse)
    monkeypatch.setattr(client_mod.LLMClient, "json_object", refuse)
    return refuse


@pytest.fixture
def priced(monkeypatch):
    """List prices: 0.01 per call, recorded; the estimate is the only price the dry runs and refusals see."""
    state: dict[str, Any] = {"price": 0.01, "calls": []}

    def list_cost_usd(model, provider, prompt_tokens, completion_tokens):
        state["calls"].append((model, provider, prompt_tokens, completion_tokens))
        return state["price"]

    monkeypatch.setattr(llm_pricing, "list_cost_usd", list_cost_usd)
    return state


@pytest.fixture
def reply(monkeypatch):
    """A mocked generator that answers with one persona, for the runs that do make the call."""
    model = SimpleNamespace(invoke=lambda _prompt: SimpleNamespace(content=json.dumps({"personas": [PERSONA]})))
    monkeypatch.setattr(generator_mod, "LANGCHAIN_AVAILABLE", True)
    monkeypatch.setattr(generator_mod, "LLM", lambda *_a, **_k: None)
    monkeypatch.setattr(generator_mod, "Invoker", lambda _llm: model)
    return model


def _personas_argv(out: Path, *extra: str) -> list[str]:
    return ["eval", "personas", "discover", "--product", "lib", "--out", str(out),
            "--model", f"openai/{DEFAULT_GENERATOR_MODEL}", "--description", "A library", *extra]


# --- eval personas discover ---------------------------------------------------------------------------------


def test_personas_dry_run_json_carries_the_estimate_and_builds_no_client(tmp_path, monkeypatch, capsys,
                                                                           no_client, priced):
    out = tmp_path / "personas" / "lib.json"
    code, doc = _cli(monkeypatch, capsys, *_personas_argv(out, "--dry-run", "--json"))

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None
    assert doc["kind"] == "eval personas discover"
    assert doc["data"]["dry_run"] is True and doc["data"]["estimate"]["usd"] == pytest.approx(0.01)
    assert doc["cost"]["estimate_kind"] is None and doc["cost"]["calls"] == 0
    assert doc["cost"]["spent_usd"] == 0.0
    assert not out.exists()


def test_personas_refused_cap_json_is_budget_stopped_and_exits_3(tmp_path, monkeypatch, capsys, no_client,
                                                                 priced):
    out = tmp_path / "personas" / "lib.json"
    code, doc = _cli(monkeypatch, capsys, *_personas_argv(out, "--max-usd", "0.001", "--json"))

    assert code == 3
    assert doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_usd"
    assert doc["reason"] == doc["limits"][0]["text"]
    assert doc["data"]["estimate"]["usd"] == 0.01 and doc["cost"]["estimate_kind"] is None
    assert doc["cost"]["cap_usd"] == 0.001 and doc["cost"]["spent_usd"] == 0.0
    assert not out.exists()


def test_personas_real_run_json_is_one_complete_document(tmp_path, monkeypatch, capsys, reply, priced):
    out = tmp_path / "personas" / "lib.json"
    code, doc = _cli(monkeypatch, capsys, *_personas_argv(out, "--json"))

    assert code == 0 and doc["status"] == "complete"
    assert doc["data"] == {"product": "lib", "count": 1}
    assert doc["cost"]["calls"] == 1 and doc["cost"]["estimate_kind"] == "estimate"
    assert doc["artifacts"]["personas"] == str(out)
    assert out.exists()


def _reject_artifact(*_args, **_kwargs):
    raise ArtifactValidationError("schema refused the artifact")


def test_personas_schema_rejection_exits_1_and_keeps_cost(tmp_path, monkeypatch, capsys, reply, priced):
    monkeypatch.setattr(generator_mod, "save_artifact", _reject_artifact)
    out = tmp_path / "personas" / "lib.json"
    code, doc = _cli(monkeypatch, capsys, *_personas_argv(out, "--json"))

    assert code == 1 and doc["status"] == "failed" and doc["error"] is None
    assert doc["reason"].startswith("personas artifact rejected:")
    assert doc["cost"]["calls"] == 1 and doc["cost"]["spent_usd"] == pytest.approx(0.01)
    assert not out.exists()


def test_personas_input_error_json_names_its_help_as_the_next_step(tmp_path, monkeypatch, capsys, no_client):
    code, doc = _cli(monkeypatch, capsys, "eval", "personas", "discover", "--product", "lib",
                     "--out", str(tmp_path / "x.json"), "--json")  # neither --repo nor --description

    assert code == 2
    _assert_help_next(doc, ["eval", "personas", "discover"])


# --- eval skill-coverage -------------------------------------------------------------------------------------


def _skill(tmp_path: Path) -> Path:
    path = tmp_path / "SKILL.md"
    path.write_text("# Skill\nUse the -x flag.\n", encoding="utf-8")
    return path


def _evals(tmp_path: Path) -> Path:
    path = tmp_path / "evals.json"
    path.write_text(json.dumps({"evals": [{"id": "e1", "prompt": "what flag?", "expected_output": "-x"}]}),
                    encoding="utf-8")
    return path


def test_skill_coverage_dry_run_json_carries_the_estimate_and_builds_no_client(tmp_path, monkeypatch, capsys,
                                                                                no_client, priced):
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--dry-run", "--json")

    assert code == 0 and doc["status"] == "complete"
    assert doc["kind"] == "eval skill-coverage"
    assert doc["data"]["dry_run"] is True and doc["data"]["estimate"] is not None
    assert doc["cost"]["estimate_kind"] is None and doc["cost"]["calls"] == 0
    assert doc["cost"]["spent_usd"] == 0.0


def test_skill_coverage_refused_cap_json_is_budget_stopped_and_exits_3(tmp_path, monkeypatch, capsys,
                                                                       no_client, priced):
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--max-usd", "0.001", "--json")

    assert code == 3
    assert doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_usd"
    assert doc["data"]["estimate"]["usd"] == 0.02 and doc["cost"]["estimate_kind"] is None
    assert doc["cost"]["spent_usd"] == 0.0 and doc["cost"]["calls"] == 0


def test_skill_coverage_a_failed_run_json_exits_1_with_the_error_in_reason(tmp_path, monkeypatch, capsys,
                                                                           priced):
    class Client:
        def spend(self):
            return Spend()

    def broken(*_a, **_k):
        raise SkillCoverageError("the model returned no requirements")

    monkeypatch.setattr(coverage_cmd, "_client", lambda _args: Client())
    monkeypatch.setattr(sc, "extract_requirements", broken)  # imported inside the command: patch the module
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--json")

    assert code == 1 and doc["status"] == "failed"
    assert doc["reason"] == "the model returned no requirements"


def test_skill_coverage_input_error_json_names_its_help_as_the_next_step(tmp_path, monkeypatch, capsys,
                                                                         no_client):
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(tmp_path / "missing" / "SKILL.md"),
                     str(_evals(tmp_path)), "--json")

    assert code == 2
    _assert_help_next(doc, ["eval", "skill-coverage"])


# --- tools preference ----------------------------------------------------------------------------------------


def _tools_argv(*extra: str) -> list[str]:
    return ["tools", "preference", "--groups", str(GROUPS), "--reps", "1", *extra]


@pytest.mark.parametrize("reps", [1, 3])
def test_tools_preference_dry_run_json_counts_the_items_and_calls_nothing(monkeypatch, capsys, reps):
    import dokimi.llm as llm

    monkeypatch.setattr(llm, "chat_completion", lambda *a, **k: pytest.fail("called the model"))
    code, doc = _cli(monkeypatch, capsys, "tools", "preference", "--groups", str(GROUPS),
                     "--reps", str(reps), "--dry-run", "--json")

    assert code == 0 and doc["status"] == "complete"
    assert doc["kind"] == "tools preference"
    assert doc["data"]["dry_run"] is True and doc["data"]["items"] == 40
    assert doc["data"]["calls"] == reps * doc["data"]["items"]
    assert doc["cost"]["calls"] == 0 and doc["cost"]["spent_usd"] == 0.0


def test_tools_preference_dry_run_json_says_which_file_it_wrote(monkeypatch, capsys, tmp_path):
    items = tmp_path / "items.json"
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--dry-run", "--items-out", str(items), "--json"))

    assert code == 0 and items.exists()
    assert doc["reason"] == f"dry run: no model was called, only {items} was written"
    assert doc["artifacts"] is None


def test_tools_preference_run_json_is_the_tool_preference_payload(monkeypatch, capsys, tmp_path):
    def caller(item):  # mocked model: one call per item, a fixed price, no network
        return {"called": [], "text": "", "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                                                     "cost_usd": 0.001}}

    monkeypatch.setattr(tools_cmd, "_first_turn_caller", lambda *_a, **_k: caller)
    out = tmp_path / "pref.json"
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--out", str(out), "--json"))

    assert code == 0 and doc["status"] == "complete"
    validate_artifact("tool_preference", doc["data"])  # the payload under data is the artifact, unchanged
    assert doc["data"]["model"] == "m" and doc["data"]["reps"] == 1
    assert doc["cost"]["calls"] == 40 and doc["cost"]["priced"] is True
    assert doc["cost"]["spent_usd"] == pytest.approx(0.04)
    assert doc["artifacts"]["out"] == str(out) and out.exists()


def test_tools_preference_input_error_json_names_its_help_as_the_next_step(monkeypatch, capsys):
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--json"))  # no --model and no --dry-run

    assert code == 2
    _assert_help_next(doc, ["tools", "preference"])


@pytest.mark.parametrize("flag", ["--out", "--items-out"])
def test_tools_preference_unwritable_output_json_reports_the_path_and_help(monkeypatch, capsys, tmp_path, flag):
    def no_call(*_args, **_kwargs):
        pytest.fail("built a model caller before checking the output")

    monkeypatch.setattr(tools_cmd, "_first_turn_caller", no_call)
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    path = blocker / "out.json"
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", flag, str(path), "--json"))

    assert code == 2
    _assert_help_next(doc, ["tools", "preference"])
    assert str(path) in doc["error"]["message"]


class _Spent:
    """A mocked client that reports the calls it made: the cost the document must keep."""

    def __init__(self, usd: float, calls: int):
        self._spend = Spend(spent_usd=usd, calls=calls)

    def spend(self):
        return self._spend

    def cost_summary(self):
        return {"usd": self._spend.usd, "llm_calls": self._spend.calls}


def _full_coverage_run(monkeypatch, usd: float, calls: int) -> None:
    """Every stage of skill-coverage is mocked: the two paid calls are reported, nothing is computed."""
    monkeypatch.setattr(coverage_cmd, "_client", lambda _args: _Spent(usd, calls))
    monkeypatch.setattr(sc, "extract_requirements", lambda *_a, **_k: ([], 0, 0))
    monkeypatch.setattr(sc, "map_requirements", lambda *_a, **_k: [])
    monkeypatch.setattr(sc, "coverage_report", lambda *_a, **_k: {"coverage": []})
    monkeypatch.setattr(sc, "render_markdown", lambda _report: "| table |")


def _write_fails(*_a, **_k):
    raise OSError("disk full")


def test_skill_coverage_a_cap_reached_mid_run_json_is_budget_stopped_and_exits_1(tmp_path, monkeypatch, capsys,
                                                                                   priced):
    from dokimi.spend import SpendCapReached

    monkeypatch.setattr(coverage_cmd, "_client", lambda _args: _Spent(0.02, 1))

    def capped(*_a, **_k):
        raise SpendCapReached("the --max-usd cap was reached")

    monkeypatch.setattr(sc, "extract_requirements", capped)
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--json")

    assert code == 1 and doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_usd"
    assert doc["cost"]["spent_usd"] == 0.02 and doc["cost"]["calls"] == 1


def test_skill_coverage_a_write_failure_after_the_calls_keeps_their_cost(tmp_path, monkeypatch, capsys, priced):
    import dokimi.artifacts as artifacts

    _full_coverage_run(monkeypatch, usd=0.02, calls=2)
    monkeypatch.setattr(artifacts, "save_artifact", _write_fails)
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--out", str(tmp_path / "map.json"), "--json")

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert "disk full" in doc["error"]["message"]
    assert doc["cost"]["spent_usd"] == 0.02 and doc["cost"]["calls"] == 2
    assert doc["next"] == []  # the calls were paid: no free step is offered for them


def test_skill_coverage_a_schema_rejection_is_a_failed_run_with_its_cost(tmp_path, monkeypatch, capsys):
    _full_coverage_run(monkeypatch, usd=0.02, calls=2)  # the stub report itself is invalid
    out = tmp_path / "map.json"
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--out", str(out), "--json")

    assert code == 1 and doc["status"] == "failed" and doc["error"] is None
    assert doc["reason"].startswith("skill_coverage artifact rejected:")
    assert doc["cost"]["spent_usd"] == 0.02 and doc["cost"]["calls"] == 2
    assert not out.exists() and out.with_suffix(".json.rejected").exists()


def test_skill_coverage_a_schema_rejection_in_plain_mode_exits_1(tmp_path, monkeypatch, capsys):
    _full_coverage_run(monkeypatch, usd=0.02, calls=2)
    out = tmp_path / "map.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "skill-coverage", str(_skill(tmp_path)),
                                     str(_evals(tmp_path)), "--out", str(out)])
    with pytest.raises(SystemExit) as exc:
        cli.main()

    emitted = capsys.readouterr()
    assert exc.value.code == 1
    assert "| table |" in emitted.out and "skill_coverage artifact rejected:" in emitted.err
    assert not out.exists() and out.with_suffix(".json.rejected").exists()


@pytest.mark.parametrize("stop", ["complete", "budget", "write"])
def test_skill_coverage_json_keeps_priced_spend_when_a_call_is_unpriced(tmp_path, monkeypatch, capsys,
                                                                      priced, stop):
    from dokimi import artifacts

    replies = iter([
        ('{"requirements": [{"section": "must_hold", "text": "Use the -x flag."}]}',
         UsageRecord(cost_usd=0.01)),
        ('{"items": {"mh-01": ["e1"]}}', UsageRecord()),
    ])

    def client(args):
        provider, model = args.model
        cap = SpendCap(limit_usd=args.max_usd) if args.max_usd is not None else None
        return client_mod.LLMClient(model=model, provider=provider, role="coverage", cap=cap,
                                    transport=lambda _prompt, _system: next(replies))

    monkeypatch.setattr(coverage_cmd, "_client", client)
    out = tmp_path / "map.json"
    extra = []
    if stop == "budget":
        extra = ["--max-usd", "1", "--out", str(out)]
    elif stop == "write":
        monkeypatch.setattr(artifacts, "save_artifact", _write_fails)
        extra = ["--out", str(out)]
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--json", *extra)

    assert code == {"complete": 0, "budget": 1, "write": 2}[stop]
    assert doc["cost"]["spent_usd"] == 0.01
    assert doc["cost"]["calls"] == 2 and doc["cost"]["priced"] is False
    assert doc["cost"]["remaining_usd"] is None
    if stop == "budget":
        assert doc["status"] == "budget_stopped" and doc["limits"][0]["code"] == "max_usd"
        assert not out.exists()
    elif stop == "write":
        assert doc["error"]["code"] == "input" and doc["next"] == []


def test_tools_preference_a_write_failure_after_the_calls_keeps_their_cost(monkeypatch, capsys, tmp_path):
    import dokimi.artifacts as artifacts

    def caller(item):
        return {"called": [], "text": "", "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                                                     "cost_usd": 0.001}}

    monkeypatch.setattr(tools_cmd, "_first_turn_caller", lambda *_a, **_k: caller)
    monkeypatch.setattr(artifacts, "save_artifact", _write_fails)
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--out", str(tmp_path / "p.json"), "--json"))

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert doc["cost"]["calls"] == 40 and doc["cost"]["spent_usd"] == pytest.approx(0.04)
    assert len(doc["next"]) == 1 and doc["next"][0]["argv"] == ["dokimi", "tools", "preference", "--help"]
    assert doc["next"][0]["why"] == "Show the arguments and inputs this command accepts."
    assert doc["next"][0]["spends"] is False and doc["next"][0]["est_usd"] == 0


def test_tools_preference_a_run_whose_calls_all_fail_json_exits_1_with_the_payload(monkeypatch, capsys, tmp_path):
    def caller(item):
        raise RuntimeError("boom")

    monkeypatch.setattr(tools_cmd, "_first_turn_caller", lambda *_a, **_k: caller)
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--out", str(tmp_path / "p.json"), "--json"))

    assert code == 1 and doc["status"] == "failed"
    assert doc["reason"].startswith("all 40 call(s) failed")
    assert doc["data"]["summary"]["n_errors"] == 40  # the payload stays under data


def test_tools_preference_a_cap_reached_mid_run_json_is_budget_stopped_and_exits_3(monkeypatch, capsys, tmp_path):
    def caller(item):
        return {"called": [], "text": "", "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                                                     "cost_usd": 0.001}}

    monkeypatch.setattr(tools_cmd, "_first_turn_caller", lambda *_a, **_k: caller)
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--out", str(tmp_path / "p.json"),
                                                        "--max-usd", "0.0045", "--concurrency", "1", "--json"))

    assert code == 3 and doc["status"] == "budget_stopped"
    assert doc["limits"][0]["code"] == "max_usd" and doc["cost"]["cap_usd"] == 0.0045
    assert doc["cost"]["spent_usd"] == 0.005 and doc["cost"]["remaining_usd"] == 0.0
    assert doc["data"]["summary"]["n_skipped"] > 0


def test_tools_preference_an_unpriced_call_explains_why_the_budget_stopped(monkeypatch, capsys, tmp_path):
    def caller(item):
        return {"called": [], "text": "", "usage": {"prompt_tokens": 10, "completion_tokens": 2}}

    monkeypatch.setattr(tools_cmd, "_first_turn_caller", lambda *_a, **_k: caller)
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--out", str(tmp_path / "p.json"),
                                                        "--max-usd", "1", "--concurrency", "1", "--json"))

    assert (code, doc["status"]) == (3, "budget_stopped")
    assert doc["limits"] == [{"code": "max_usd", "text": doc["reason"]}]
    assert "no price" in doc["reason"] and "cannot be enforced" in doc["reason"]
    assert doc["cost"]["calls"] == 1 and doc["cost"]["remaining_usd"] is None


def test_personas_a_write_failure_after_the_call_keeps_its_cost(tmp_path, monkeypatch, capsys, reply, priced):
    def full_disk(self, *_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(personas_cmd.PersonaGenerator, "save_personas", full_disk)
    code, doc = _cli(monkeypatch, capsys, *_personas_argv(tmp_path / "personas" / "lib.json", "--json"))

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert "disk full" in doc["error"]["message"]
    assert doc["cost"]["calls"] == 1 and doc["cost"]["spent_usd"] == pytest.approx(0.01)
    assert doc["next"] == []  # the generation was paid: no free step is offered for it


@pytest.fixture
def preference_calls(monkeypatch):
    def caller(item):
        return {"called": [], "text": "", "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                                                     "cost_usd": 0.001}}

    monkeypatch.setattr(tools_cmd, "_first_turn_caller", lambda *_a, **_k: caller)


def test_tools_preference_schema_rejection_exits_1_and_keeps_cost(monkeypatch, capsys, tmp_path, preference_calls):
    from dokimi import artifacts

    monkeypatch.setattr(artifacts, "save_artifact", _reject_artifact)
    out = tmp_path / "p.json"
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--out", str(out), "--json"))

    assert code == 1 and doc["status"] == "failed" and doc["error"] is None
    assert doc["reason"].startswith("tool_preference artifact rejected:")
    assert doc["cost"]["calls"] == 40 and doc["cost"]["spent_usd"] == pytest.approx(0.04)
    assert not out.exists()


def _assert_preference_report(doc, report, *, copy=None):
    paths = {"out": str(report)}
    if copy is not None:
        paths["copy"] = str(copy)
        assert json.loads(copy.read_text(encoding="utf-8")) == doc["data"]
    assert doc["artifacts"] == paths
    assert json.loads(report.read_text(encoding="utf-8")) == doc["data"]
    assert doc["run_id"] == doc["data"]["run_id"]


def _assert_preference_run(doc, run_dir, status):
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert record["status"] == status
    assert record["run_id"] == doc["run_id"]


def test_tools_preference_json_names_the_default_report(monkeypatch, capsys, tmp_path, preference_calls):
    monkeypatch.chdir(tmp_path)
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--json"))

    assert (code, doc["status"]) == (0, "complete")
    assert doc["cost"]["calls"] == 40 and doc["cost"]["spent_usd"] == pytest.approx(0.04)
    _assert_preference_report(doc, Path("tool_preference.json"))


@pytest.mark.parametrize("include_copy", [False, True])
def test_tools_preference_json_names_the_run_report(monkeypatch, capsys, tmp_path, preference_calls, include_copy):
    run_dir = tmp_path / "run"
    copy = tmp_path / "copy.json" if include_copy else None
    extra = ["--out", str(copy)] if copy is not None else []
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--json", "--out-dir", str(run_dir), *extra))

    assert (code, doc["status"]) == (0, "complete")
    assert doc["cost"]["calls"] == 40 and doc["cost"]["spent_usd"] == pytest.approx(0.04)
    _assert_preference_report(doc, run_dir / "tool_preference.v1.json", copy=copy)
    _assert_preference_run(doc, run_dir, "complete")


@pytest.mark.parametrize("fail_copy", [False, True])
def test_tools_preference_json_keeps_cost_when_run_output_fails(monkeypatch, capsys, tmp_path, preference_calls,
                                                                fail_copy):
    from dokimi import artifacts

    run_dir = tmp_path / "run"
    report = run_dir / "tool_preference.v1.json"
    copy = tmp_path / "copy.json"
    failed_path = copy if fail_copy else report
    extra = ["--out", str(copy)] if fail_copy else []
    real_save = artifacts.save_artifact

    def save(kind, data, path):
        if Path(path) == failed_path:
            raise OSError("disk full")
        return real_save(kind, data, path)

    monkeypatch.setattr(artifacts, "save_artifact", save)
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--json", "--out-dir", str(run_dir), *extra))

    assert (code, doc["status"]) == (2, "failed")
    assert doc["cost"]["calls"] == 40 and doc["cost"]["spent_usd"] == pytest.approx(0.04)
    assert doc["error"]["code"] == "input"
    assert str(failed_path) in doc["error"]["message"]
    assert not failed_path.exists()
    if fail_copy:
        _assert_preference_report(doc, report)
        _assert_preference_run(doc, run_dir, "complete")
    else:
        assert doc["artifacts"] is None and doc["data"] is None
        _assert_preference_run(doc, run_dir, "failed")


def test_tools_preference_json_names_the_run_report_after_a_budget_stop(monkeypatch, capsys, tmp_path, preference_calls):
    run_dir = tmp_path / "run"
    code, doc = _cli(monkeypatch, capsys, *_tools_argv("--model", "m", "--json", "--out-dir", str(run_dir),
                                                     "--max-usd", "0.002", "--concurrency", "1"))

    assert (code, doc["status"]) == (3, "budget_stopped")
    assert doc["cost"]["calls"] == 2 and doc["cost"]["spent_usd"] == pytest.approx(0.002)
    _assert_preference_report(doc, run_dir / "tool_preference.v1.json")
    _assert_preference_run(doc, run_dir, "incomplete")


@pytest.mark.parametrize("stage", ["preflight", "in_flight"])
def test_skill_coverage_json_names_the_call_limit(tmp_path, monkeypatch, capsys, priced, stage):
    from dokimi.spend import SpendCapReached

    def cap_reached(*_args):
        raise SpendCapReached("no calls left", reason="call_cap")

    monkeypatch.setattr(coverage_cmd, "_client", lambda _args: _Spent(0.02, 1))
    monkeypatch.setattr(sc, "extract_requirements", cap_reached)
    max_calls = "1" if stage == "preflight" else "2"
    code, doc = _cli(monkeypatch, capsys, "eval", "skill-coverage", str(_skill(tmp_path)),
                     str(_evals(tmp_path)), "--max-calls", max_calls, "--json")

    assert code == (3 if stage == "preflight" else 1)
    assert doc["status"] == "budget_stopped"
    assert doc["limits"] == [{"code": "max_calls", "text": doc["reason"]}]
    assert "--max-calls" in doc["reason"]

def test_personas_malformed_reply_json_keeps_the_completed_calls_cost(tmp_path, monkeypatch, capsys, reply, priced):
    reply.invoke = lambda _prompt: SimpleNamespace(content="not-json")
    out = tmp_path / "personas" / "lib.json"
    code, doc = _cli(monkeypatch, capsys, *_personas_argv(out, "--json"))
    assert code == 1 and doc["status"] == "failed" and doc["error"] is None
    assert "was unusable" in doc["reason"]
    assert doc["cost"]["calls"] == 1 and doc["cost"]["estimate_kind"] == "estimate"
    assert doc["cost"]["spent_usd"] == pytest.approx(0.01)
    assert not out.exists()


def test_personas_transport_failure_json_reports_no_calls_and_no_spend(tmp_path, monkeypatch, capsys, reply, priced):
    def _broken(_prompt):
        raise RuntimeError("connection refused")

    reply.invoke = _broken
    out = tmp_path / "personas" / "lib.json"
    code, doc = _cli(monkeypatch, capsys, *_personas_argv(out, "--json"))
    assert code == 1 and doc["status"] == "failed" and doc["error"] is None
    assert doc["cost"]["calls"] == 0 and doc["cost"]["spent_usd"] == 0.0
    assert doc["cost"]["estimate_kind"] is None
    assert not out.exists()
