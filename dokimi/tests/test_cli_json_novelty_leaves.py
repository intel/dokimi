# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``content novelty atoms|probe --json`` and ``content shorten --json`` (#94 Z1): one cli_output.v1 document per
leaf, through the CLI. Every model call is stubbed; the lexical shorten makes none, and the input error makes none.

Part of #94.
"""

from __future__ import annotations

import argparse
import json

import pytest

from dokimi import cli
from dokimi.commands import novelty as novelty_cmd
from dokimi.cli import build_parser
from dokimi.novelty import client as client_mod
from dokimi.novelty import cost as novelty_cost
from dokimi.novelty import measure
from dokimi.novelty import probes as probes_mod
from dokimi.novelty.client import LLMClient, SpendCap, SpendCapReached
from tests.novelty_scripted import ROWS, SKILL, _paid_extractor, _scripted


@pytest.fixture
def stub_models(monkeypatch):
    """Every client the commands build answers from the scripted transport."""
    transport = _scripted("informed")
    real = client_mod.LLMClient

    def factory(**kwargs):
        kwargs.setdefault("transport", transport)
        return real(**kwargs)

    monkeypatch.setattr(client_mod, "LLMClient", factory)
    return transport


@pytest.fixture
def skill(tmp_path):
    root = tmp_path / "accel-tuning"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (root / "references" / "tuning.md").write_text("# Tuning\n\nSet `--threads` to the core count.\n",
                                                   encoding="utf-8")
    return root


def _refuse_models(monkeypatch) -> None:
    """A run that should make no model call fails the test if it builds a client."""
    def refuse(*_a, **_k):
        raise AssertionError("a model client was built or called")

    monkeypatch.setattr(client_mod, "LLMClient", refuse)


@pytest.fixture
def no_model(monkeypatch):
    _refuse_models(monkeypatch)


def _cli(monkeypatch, capsys, *argv: str) -> tuple[int, dict]:
    """Run the CLI; return its exit code and the one cli_output.v1 document it printed on stdout."""
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    return code, json.loads(capsys.readouterr().out)


def _run(monkeypatch, capsys, *argv: str) -> None:
    """A text-mode run whose only purpose is the file it saves; its chatter is dropped."""
    args = build_parser().parse_args(list(argv))
    args.func(args)
    capsys.readouterr()


def _atoms_file(tmp_path, monkeypatch, capsys, skill) -> str:
    atoms = tmp_path / "atoms.json"
    _run(monkeypatch, capsys, "content", "novelty", "atoms", "--artifact", f"skill:{skill}",
         "--extract-model", "extractor-m", "--out", str(atoms))
    return str(atoms)


def test_atoms_json_is_one_complete_document_and_names_the_saved_file(tmp_path, monkeypatch, capsys, skill,
                                                                      stub_models):
    out = tmp_path / "atoms.json"
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "atoms", "--artifact", f"skill:{skill}",
                     "--extract-model", "extractor-m", "--out", str(out), "--json")

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None
    assert doc["kind"] == "content novelty atoms"
    assert doc["data"]["atoms"] > 0 and doc["data"]["spans"] > 0 and doc["data"]["span_summary"]
    assert doc["cost"]["calls"] > 0
    assert doc["artifacts"] == {"out": str(out)}
    assert doc["data"]["partial"] is None
    assert json.loads(out.read_text(encoding="utf-8"))["atoms"]


def test_atoms_json_stopped_at_the_cap_is_budget_stopped_and_names_the_partial_file(tmp_path, monkeypatch, capsys):
    artifact = tmp_path / "rows.md"
    artifact.write_text(ROWS, encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(novelty_cost, "client", lambda model, provider, role, args:
                        _paid_extractor(SpendCap(limit_usd=1.0), calls))
    out = tmp_path / "atoms.json"
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "atoms", "--artifact", str(artifact),
                     "--model", "e", "--out", str(out), "--max-usd", "1", "--json")

    assert code == 3 and doc["status"] == "budget_stopped"
    assert doc["artifacts"] == {"out": str(tmp_path / "atoms.partial.json")}
    assert not out.exists()
    assert doc["cost"]["calls"] >= 1 and doc["cost"]["spent_usd"] > 0
    assert doc["data"]["atoms"] > 0  # the count of the atoms the paid calls read is kept in the document
    assert doc["data"]["partial"]["reason"] == "spend_cap"


def test_probe_json_is_one_complete_document_and_names_the_saved_file(tmp_path, monkeypatch, capsys, skill,
                                                                      stub_models):
    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)
    out = tmp_path / "probes.json"
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "probe", "--artifact", f"skill:{skill}",
                     "--atoms", atoms, "--model", "model-a", "--judge-model", "judge-m", "--out", str(out),
                     "--json")

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None
    assert doc["kind"] == "content novelty probe"
    assert doc["data"]["runs"] and doc["data"]["model"] == "model-a"
    assert doc["artifacts"] == {"out": str(out)}
    assert json.loads(out.read_text(encoding="utf-8"))["model"] == "model-a"


def test_probe_json_with_unanswered_probes_is_budget_stopped_and_keeps_the_runs_made(tmp_path, monkeypatch, capsys, skill,
                                                                  stub_models):
    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)
    real = measure.run_measurement

    def capped(*a, **kw):
        result = real(*a, **kw)
        result.runs, result.not_run = result.runs[:2], 4
        return result

    monkeypatch.setattr(measure, "run_measurement", capped)
    monkeypatch.setattr(novelty_cost, "clients", lambda args: (
        LLMClient(model="e", role="extractor", transport=lambda p, system=None: ("[]", None)),
        LLMClient(model="a", role="answerer", transport=lambda p, system=None: ("x", None)),
        LLMClient(model="j", role="judge", transport=lambda p, system=None: ("x", None)),
    ))
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "probe", "--artifact", f"skill:{skill}",
                     "--atoms", atoms, "--model", "model-a", "--judge-model", "judge-m",
                     "--out", str(tmp_path / "probes.json"), "--max-usd", "1", "--json")

    assert code == 3 and doc["status"] == "budget_stopped"
    assert len(doc["data"]["runs"]) == 2
    assert doc["artifacts"] == {"out": str(tmp_path / "probes.partial.json")}
    assert not (tmp_path / "probes.json").exists()


def test_shorten_lexical_json_is_complete_and_makes_no_model_call(tmp_path, monkeypatch, capsys, skill,
                                                                  stub_models):
    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)
    _refuse_models(monkeypatch)  # after the atoms run, which needs its stub
    code, doc = _cli(monkeypatch, capsys, "content", "shorten", "--artifact", f"skill:{skill}",
                     "--atoms", atoms, "--lexical-only", "--json")

    assert code == 0 and doc["status"] == "complete" and doc["error"] is None
    assert doc["kind"] == "content shorten"
    assert doc["data"]["candidates"] and doc["data"]["lexical_only"] is True
    assert doc["cost"]["calls"] == 0


def test_shorten_json_with_a_model_oracle_reports_the_calls_it_made(tmp_path, monkeypatch, capsys, skill,
                                                                   stub_models):
    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)
    code, doc = _cli(monkeypatch, capsys, "content", "shorten", "--artifact", f"skill:{skill}",
                     "--atoms", atoms, "--extract-model", "extractor-m", "--json")

    assert code == 0 and doc["status"] == "complete"
    assert doc["data"]["lexical_only"] is False
    assert doc["cost"]["calls"] > 0  # the oracle client is in the run's cost (score_candidates collects it)


def test_shorten_lexical_json_with_out_names_the_candidate_it_wrote(tmp_path, monkeypatch, capsys, skill,
                                                                    stub_models):
    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)
    out = tmp_path / "short.md"
    code, doc = _cli(monkeypatch, capsys, "content", "shorten", "--artifact", f"skill:{skill}",
                     "--atoms", atoms, "--lexical-only", "--out", str(out), "--json")

    assert code == 0 and doc["status"] == "complete"
    assert doc["artifacts"] == {"out": str(out)} and out.is_file()


@pytest.mark.parametrize("stop", [SpendCapReached("the spend cap was reached"),
                                  SystemExit("the spend cap was reached; nothing was written")],
                         ids=["raised", "exit-message"])
def test_shorten_json_whose_run_hits_the_spend_cap_is_failed_and_exits_1(tmp_path, monkeypatch, capsys, stop):
    def capped(_args, _state):
        raise stop

    monkeypatch.setattr(novelty_cmd, "_novelty_shorten", capped)
    code, doc = _cli(monkeypatch, capsys, "content", "shorten", "--artifact", "skill:x",
                     "--atoms", str(tmp_path / "atoms.json"), "--json")

    assert code == 1 and doc["status"] == "failed"
    assert "nothing was written" in doc["reason"]


def test_a_write_failing_after_the_paid_calls_prints_one_document_and_keeps_their_cost(
        tmp_path, monkeypatch, capsys, skill, stub_models):
    from dokimi.commands import novelty_budget
    from dokimi.files import InputError

    def unwritable(*_a, **_k):
        raise InputError("cannot write the atoms file")

    monkeypatch.setattr(novelty_budget, "save_atoms_run", unwritable)  # imported by name inside the leaf
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "atoms", "--artifact", f"skill:{skill}",
                     "--extract-model", "extractor-m", "--out", str(tmp_path / "atoms.json"), "--json")

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert doc["next"][0]["argv"][-1] == "--help"
    assert doc["cost"]["calls"] >= 1


def test_atoms_json_whose_write_fails_after_the_paid_calls_names_no_file(tmp_path, monkeypatch, capsys, skill,
                                                                         stub_models):
    from dokimi.commands import novelty_budget

    def disk_full(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(novelty_budget, "save_atoms_run", disk_full)
    out = tmp_path / "atoms.json"
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "atoms", "--artifact", f"skill:{skill}",
                     "--extract-model", "extractor-m", "--out", str(out), "--json")

    assert code == 5 and doc["status"] == "failed" and doc["cost"]["calls"] >= 1
    assert doc["artifacts"] is None and not out.exists()


def test_shorten_json_with_out_and_no_candidate_names_no_file(tmp_path, monkeypatch, capsys, skill, stub_models):
    from dokimi.novelty import shorten

    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)
    monkeypatch.setattr(shorten, "pick_best", lambda *_a, **_k: None)
    out = tmp_path / "short.md"
    code, doc = _cli(monkeypatch, capsys, "content", "shorten", "--artifact", f"skill:{skill}",
                     "--atoms", atoms, "--lexical-only", "--out", str(out), "--json")

    assert code == 0 and doc["status"] == "complete"
    assert doc["artifacts"] is None and not out.exists()


@pytest.mark.parametrize("leaf, help_prefix", [
    (["content", "novelty", "atoms"], ["dokimi", "content", "novelty", "atoms"]),
    (["content", "novelty", "probe"], ["dokimi", "content", "novelty", "probe"]),
    (["content", "shorten"], ["dokimi", "content", "shorten"]),
])
def test_input_error_json_names_its_help_as_the_next_step(tmp_path, monkeypatch, capsys, no_model, leaf,
                                                          help_prefix):
    missing_skill = f"skill:{tmp_path / 'missing'}"
    argv = [*leaf, "--json"]
    if leaf[-1] == "shorten":
        argv += ["--artifact", missing_skill, "--atoms", str(tmp_path / "missing.json")]
    elif leaf[-1] == "probe":
        argv += ["--artifact", missing_skill, "--atoms", str(tmp_path / "missing.json"), "--model", "m"]
    else:
        argv += ["--artifact", missing_skill]
    code, doc = _cli(monkeypatch, capsys, *argv)

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert len(doc["next"]) == 1
    step = doc["next"][0]
    assert step["argv"][-1] == "--help" and step["argv"][:-1] == help_prefix
    assert step["spends"] is False and step["est_usd"] == 0


def test_atoms_json_refuses_an_unwritable_out_before_the_first_call(tmp_path, monkeypatch, capsys, skill,
                                                                    no_model):
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "atoms", "--artifact", f"skill:{skill}",
                     "--extract-model", "extractor-m", "--out", str(tmp_path), "--json")  # a directory

    assert code == 2 and doc["status"] == "failed" and doc["error"]["code"] == "input"
    assert doc["cost"]["calls"] == 0


def test_probe_json_whose_wording_calls_hit_the_cap_keeps_the_probes_it_built(tmp_path, monkeypatch, capsys, skill,
                                                                               stub_models):
    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)

    def capped(*_a, **_k):  # the first wording call is the one the cap refuses
        raise SpendCapReached("the spend cap was reached", reason="spend_cap")

    monkeypatch.setattr(probes_mod, "_generate", capped)
    code, doc = _cli(monkeypatch, capsys, "content", "novelty", "probe", "--artifact", f"skill:{skill}",
                     "--atoms", atoms, "--model", "model-a", "--judge-model", "judge-m",
                     "--out", str(tmp_path / "probes.json"), "--max-usd", "1", "--json")

    assert code == 3 and doc["status"] == "budget_stopped"  # not failed: the probes built so far are kept
    assert doc["artifacts"] == {"out": str(tmp_path / "probes.partial.json")}
    assert doc["data"]["runs"] == [] and doc["data"]["probes"]
    assert not (tmp_path / "probes.json").exists()


def test_a_usage_exit_from_a_leaf_body_reaches_cli_main_without_a_document(monkeypatch, capsys):
    from dokimi.exit_codes import EXIT_USAGE

    def refused(_args, _state):  # a refusal raised as SystemExit(2) is cli.main's to document
        raise SystemExit(EXIT_USAGE)

    args = argparse.Namespace(json=True, artifact="skill:x")
    with pytest.raises(SystemExit) as exc:
        novelty_cmd.run_paid_leaf(args, "content novelty probe", refused)
    assert exc.value.code == EXIT_USAGE
    assert capsys.readouterr().out == ""


def test_probe_text_stopped_by_the_cap_in_a_wording_call_exits_3_and_keeps_the_probes(tmp_path, monkeypatch, capsys,
                                                                                    skill, stub_models):
    atoms = _atoms_file(tmp_path, monkeypatch, capsys, skill)

    def capped(*_a, **_k):
        raise SpendCapReached("the spend cap was reached", reason="spend_cap")

    monkeypatch.setattr(probes_mod, "_generate", capped)
    args = build_parser().parse_args(["content", "novelty", "probe", "--artifact", f"skill:{skill}",
                                      "--atoms", atoms, "--model", "model-a", "--judge-model", "judge-m",
                                      "--out", str(tmp_path / "probes.json"), "--max-usd", "1"])
    with pytest.raises(SystemExit) as exc:
        args.func(args)

    assert exc.value.code == 3
    assert (tmp_path / "probes.partial.json").is_file() and not (tmp_path / "probes.json").exists()


def test_atoms_text_refuses_an_unwritable_out_before_the_first_call(tmp_path, skill, no_model):
    from dokimi.files import InputError

    args = build_parser().parse_args(["content", "novelty", "atoms", "--artifact", f"skill:{skill}",
                                      "--extract-model", "extractor-m", "--out", str(tmp_path)])  # a directory
    with pytest.raises(InputError):
        args.func(args)
