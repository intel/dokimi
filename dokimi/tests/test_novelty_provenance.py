# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Provenance stamp, judge/answerer vendors, the second-judge subset, paired reversal resistance."""

import argparse
import json
import subprocess

from dokimi.novelty import cost as novelty_cost
import pytest

from dokimi.commands.novelty_run import judge2_client, stamp
from dokimi.novelty import provenance as prov
from dokimi.novelty.client import LLMClient
from dokimi.novelty.controls import reversal_by_arm, reversal_paired
from dokimi.novelty.judge2 import agreement, cohen_kappa, regrade
from dokimi.novelty.measure import ERRORED, MeasureResult, ProbeRun
from dokimi.novelty.probes import Probe
from dokimi.files import InputError

RIGHT, WRONG, REVERSED = "correct_complete", "wrong_other", "wrong_reversed"


@pytest.mark.parametrize("model, vendor", [
    ("us.anthropic.claude-opus-5-5", "anthropic"), ("opus", "anthropic"),
    ("gpt-6-luna", "openai"), ("gpt4o", "openai"), ("chatgpt-4o-latest", "openai"),
    ("openai/o3-mini", "openai"), ("grok-5", "xai"),
    ("gemini-3-pro", "google"), ("huggingface/google/gemma-2-9b", "google"),
    ("nvidia/nemotron-ultra", "nvidia"), ("llama-4-maverick", "meta"),
    ("ollama/llama3.1:8b", "meta"), ("us.meta.llama3-70b", "meta"),
    ("mistral-large", "mistral"), ("codestral-latest", "mistral"), ("ministral-8b", "mistral"),
    ("ollama/mistral:7b", "mistral"),
    ("codellama-34b", "meta"), ("ft:gpt-4o-mini:org::x", "openai"),
    ("open-mistral-nemo", "mistral"), ("open-mixtral-8x22b", "mistral"),
    ("devstral-medium", "mistral"), ("pixtral-large-latest", "mistral"),
    ("magistral-medium", "mistral"),
    ("openrouter/mistralai/mixtral-8x7b", "mistral"),
    ("huggingface/meta-llama/Llama-3.1-8B", "meta"),
    ("huggingface/anthropic/magnum-opus-7b", "unknown"),
    ("magnum-opus-7b", "unknown"), ("metaverse-lab", "unknown"),
    ("custom-anthropic.opus", "unknown"),
])
def test_vendor_is_read_off_the_model_id(model, vendor):
    assert prov.vendor_of(model) == vendor


def test_same_vendor_warns_and_unknown_vendors_never_match():
    same = prov.vendor_record("claude-haiku-5", "us.anthropic.claude-opus-5-5")
    assert same == {"answerer_vendor": "anthropic", "judge_vendor": "anthropic", "same_vendor": True}
    assert "anthropic" in prov.same_vendor_warning(same)
    assert prov.vendor_record("mistral-large", "mistral-small")["same_vendor"] is True
    assert prov.vendor_record("magnum-opus-7b", "claude-sonnet-5-5")["same_vendor"] is False
    assert prov.vendor_record("unknown-a", "unknown-b")["same_vendor"] is False
    assert prov.same_vendor_warning(prov.vendor_record("gpt-6", "claude-opus-5")) is None


def test_provenance_survives_a_missing_git(monkeypatch):
    monkeypatch.setattr(prov, "git_commit", lambda: None)
    block = prov.provenance(artifact_digest="sha256:abc", answerer_model="gpt-6",
                            judge_model="claude-opus-5", context_framing="neutral")
    assert block["git_commit"] is None
    assert block["artifact_digest"] == "sha256:abc"
    assert block["prompts_sha256"].startswith("sha256:")
    assert (block["context_framing"], block["same_vendor"]) == ("neutral", False)


def _rev(atom, arm, verdict):
    return ProbeRun(atom_id=atom, probe_kind="reversal", arm=arm, question=f"q{atom}",
                    response="r", verdict=verdict)


def test_exchanging_two_stage_prompts_changes_the_prompt_digest(monkeypatch):
    from dokimi.novelty import atoms, needs

    before = prov.prompts_sha256()
    extract, graph = atoms._EXTRACT_SYSTEM, needs._GRAPH_SYSTEM
    monkeypatch.setattr(atoms, "_EXTRACT_SYSTEM", graph)
    monkeypatch.setattr(needs, "_GRAPH_SYSTEM", extract)
    assert prov.prompts_sha256() != before


def test_reversal_resistance_is_reported_per_arm_and_paired():
    runs = [_rev("a", "no_artifact", REVERSED), _rev("a", "full", WRONG),
            _rev("b", "no_artifact", REVERSED), _rev("b", "full", WRONG),
            _rev("c", "no_artifact", WRONG), _rev("c", "full", REVERSED),
            _rev("d", "no_artifact", WRONG), _rev("d", "full", WRONG)]
    assert reversal_by_arm(runs, ("no_artifact", "full")) == {"no_artifact": 0.5, "full": 0.75}
    paired = reversal_paired(runs, baseline_arm="no_artifact", with_arm="full")
    assert (paired["resisted_only_with"], paired["resisted_only_without"]) == (2, 1)
    assert (paired["resisted_both"], paired["resisted_neither"], paired["n_paired"]) == (1, 0, 4)
    assert paired["difference"] == 0.25
    result = MeasureResult(runs=runs, arms=("no_artifact", "full"))
    assert result.reversal_resisted() == 0.75
    assert reversal_paired(runs[:1], baseline_arm="no_artifact", with_arm="full") is None


def test_cohen_kappa_and_agreement():
    assert cohen_kappa([True, False, True, False], [True, False, True, False]) == 1.0
    assert cohen_kappa([True, True], [True, True]) is None
    stats = agreement([(RIGHT, "partially_correct"), (WRONG, WRONG), (RIGHT, WRONG), (WRONG, WRONG)])
    assert stats["n_compared"] == 4
    assert stats["lenient_agreement"] == 0.75
    assert stats["exact_agreement"] == 0.5
    assert stats["kappa_lenient"] == 0.5
    assert agreement([])["kappa_lenient"] is None


def _measured(n):
    probes = [Probe(atom_id=f"a{i}", kind="direct", question=f"q{i}", expected="e") for i in range(n)]
    runs = [ProbeRun(atom_id=p.atom_id, probe_kind="direct", arm="full", question=p.question,
                     response="r", verdict=RIGHT) for p in probes]
    return MeasureResult(runs=runs, arms=("no_artifact", "full"), probes=probes)


def test_regrade_samples_the_fraction_and_compares_with_the_second_judge():
    replies = iter([RIGHT, WRONG, RIGHT])
    judge2 = LLMClient(model="gpt-6",
                       transport=lambda p, s: (json.dumps({"verdict": next(replies)}), None))
    out = regrade(_measured(20), judge2, frac=0.15, concurrency=1)
    assert (out["n_sampled"], out["n_compared"], out["vendor"]) == (3, 3, "openai")
    assert out["exact_agreement"] == round(2 / 3, 4)
    assert out["lenient_agreement"] == round(2 / 3, 4)
    again = regrade(_measured(20), LLMClient(model="g", transport=lambda p, s: ("{}", None)), frac=0.15)
    assert (again["n_compared"], again["n_errored"], again["exact_agreement"]) == (0, 3, None)


def test_regrade_compares_with_the_first_judge_not_with_a_veto_that_overruled_it():
    # A failed veto makes the run wrong_other; the first judge said correct, and that is what the
    # second judge is compared with. A run whose first judge failed is left out, though vetoed.
    measured = _measured(2)
    for run in measured.runs:
        run.judge_verdict, run.verdict, run.verdict_source = RIGHT, WRONG, "check"
    measured.runs[1].judge_verdict = ERRORED
    judge2 = LLMClient(model="gpt-6", transport=lambda p, s: (json.dumps({"verdict": RIGHT}), None))
    out = regrade(measured, judge2, frac=1.0, concurrency=1)
    assert (out["n_sampled"], out["n_compared"], out["lenient_agreement"]) == (1, 1, 1.0)


def _args(**kw):
    base = dict(judge2="m-answer", judge2_provider=None, judge2_frac=0.15, allow_self_judge=False,
                context_framing="reference", seed=0, concurrency=1)
    return argparse.Namespace(**{**base, **kw})


def _make(model, provider, role, args):
    return LLMClient(model=model, provider=provider, role=role)


def test_judge2_equal_to_the_answerer_is_refused_unless_allowed():
    answerer, judge = LLMClient(model="m-answer"), LLMClient(model="m-judge", provider="p")
    with pytest.raises(InputError, match="answering model"):
        judge2_client(_args(), answerer, judge, _make)
    allowed = judge2_client(_args(allow_self_judge=True), answerer, judge, _make)
    assert (allowed.model, allowed.provider, allowed.role) == ("m-answer", "p", "judge2")
    with pytest.raises(InputError, match="judge2-frac"):
        judge2_client(_args(judge2="other", judge2_frac=0), answerer, judge, _make)
    assert judge2_client(_args(judge2=None), answerer, judge, _make) is None


def test_stamp_adds_provenance_to_a_probe_record_and_warns_on_one_vendor(capsys):
    payload = {"ref_digest": "sha256:x"}
    stamp(payload, _args(context_framing="neutral"), _measured(1),
          answerer=LLMClient(model="claude-haiku-5"), judge=LLMClient(model="claude-opus-5"))
    block = payload["provenance"]
    assert (block["artifact_digest"], block["context_framing"]) == ("sha256:x", "neutral")
    assert block["same_vendor"] is True and "judge2" not in payload
    assert "both anthropic models" in capsys.readouterr().err


def test_a_spend_cap_hit_by_the_second_judge_keeps_the_main_result(capsys):
    from dokimi.novelty.client import SpendCapReached

    def capped(prompt, system):
        raise SpendCapReached("spend cap reached")

    payload = {"ref_digest": "sha256:x"}
    stamp(payload, _args(judge2="gpt-6"), _measured(20),
          answerer=LLMClient(model="claude-haiku-5"), judge=LLMClient(model="claude-opus-5"),
          judge2=LLMClient(model="gpt-6", transport=capped))
    assert payload["judge2"]["stopped"] == "spend cap reached" and "provenance" in payload
    assert "second judge stopped" in capsys.readouterr().err


@pytest.mark.parametrize("judge_model", ["anthropic/claude-sonnet-5-5", "us.anthropic.claude-sonnet-5-5-v1:0"])
def test_an_equivalent_id_of_the_answering_model_is_refused(judge_model):
    from dokimi.novelty.judge2 import check_judge2
    from dokimi.novelty.measure import SelfJudgeError, check_self_judge

    answerer = LLMClient(model="claude-sonnet-5-5", provider="anthropic")
    judge = LLMClient(model=judge_model, provider="anthropic")
    with pytest.raises(InputError, match="answering model"):
        check_judge2(judge, answerer, 0.15, False)
    with pytest.raises(SelfJudgeError):
        check_self_judge(judge, answerer, False)
    check_judge2(judge, answerer, 0.15, True)
    check_judge2(LLMClient(model="gpt-6-luna", provider="openai"), answerer, 0.15, False)


@pytest.mark.parametrize("second", ["claude-sonnet-5-5", "anthropic/claude-sonnet-5-5",
                                    "us.anthropic.claude-sonnet-5-5-v1:0"])
def test_a_second_judge_that_is_the_first_judge_is_refused_unless_allowed(second):
    answerer = LLMClient(model="m-answer", provider="p")
    judge = LLMClient(model="claude-sonnet-5-5", provider="anthropic")
    with pytest.raises(InputError, match="first judge"):
        judge2_client(_args(judge2=second, judge2_provider="anthropic"), answerer, judge, _make)
    allowed = judge2_client(_args(judge2=second, judge2_provider="anthropic", allow_self_judge=True),
                            answerer, judge, _make)
    assert allowed.model == second and allowed.role == "judge2"
    assert judge2_client(_args(judge2="gpt-6-luna", judge2_provider="openai"), answerer, judge, _make)


def test_a_second_judge_inherits_the_first_judges_provider_and_is_checked_on_it():
    answerer = LLMClient(model="m-answer", provider="p")
    judge = LLMClient(model="claude-sonnet-5-5", provider="anthropic")
    inherited = judge2_client(_args(judge2="gpt-6-luna", judge2_provider=None), answerer, judge, _make)
    assert (inherited.model, inherited.provider) == ("gpt-6-luna", "anthropic")
    with pytest.raises(InputError, match="first judge"):
        judge2_client(_args(judge2="claude-sonnet-5-5", judge2_provider=None), answerer, judge, _make)


def test_a_cli_alias_judge_and_its_full_id_second_judge_are_one_model():
    from dokimi.novelty.judge2 import check_judge2

    judge = LLMClient(model="sonnet", provider="claude-cli")
    with pytest.raises(InputError, match="first judge"):
        check_judge2(LLMClient(model="claude-sonnet-5-5", provider="anthropic"),
                     LLMClient(model="m-answer", provider="p"), 0.15, False, judge)


@pytest.mark.parametrize("sub", ["analyze", "probe"])
def test_the_cli_refuses_a_judge2_that_is_the_first_judge_before_any_call(sub, tmp_path, monkeypatch):
    # Through cli.main, not judge2_client: the refusal must stay wired into both commands,
    # and before the first paid call.
    import sys

    from dokimi import cli
    from dokimi.defaults import DEFAULT_JUDGE_MODEL
    from tests.cli_paths import novelty_argv

    calls = []

    def counting(prompt, system):
        calls.append(prompt)
        return ("x", None)

    skill = tmp_path / "s" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("---\nname: s\ndescription: d\n---\n\n# H\n\nText.\n", encoding="utf-8")
    argv = ["dokimi", *novelty_argv(sub), "--artifact", f"skill:{skill}", "--judge2", DEFAULT_JUDGE_MODEL]
    if sub == "probe":
        atoms = tmp_path / "atoms.json"
        atoms.write_text(json.dumps({
            "atoms": [{"id": "a1", "statement": "Text.", "question": "Q?", "span_ids": ["s0001"]}],
            "spans": [{"id": "s0001", "kind": "sentence", "text": "Text.", "start": 0, "end": 5}],
        }), encoding="utf-8")
        argv += ["--atoms", str(atoms)]
    monkeypatch.setattr(novelty_cost, "client", lambda model, provider, role, args: LLMClient(
        model=model, provider=provider, role=role, transport=counting))
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    assert excinfo.value.code == 2
    assert calls == []


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_git_commit_is_none_for_a_wheel_installed_in_a_consumer_repo(monkeypatch, tmp_path):
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    _git(consumer, "init", "-q")
    _git(consumer, "commit", "-q", "--allow-empty", "-m", "consumer")
    installed = consumer / ".venv" / "lib" / "site-packages" / "dokimi" / "novelty"
    installed.mkdir(parents=True)
    monkeypatch.setattr(prov, "__file__", str(installed / "provenance.py"))
    prov.git_commit.cache_clear()
    try:
        assert prov.git_commit() is None
    finally:
        prov.git_commit.cache_clear()


def test_git_commit_is_none_outside_a_checkout_or_without_git(monkeypatch, tmp_path):
    from dokimi import process

    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    src = tmp_path / "src"
    src.mkdir()
    (src / "pyproject.toml").write_text('[project]\nname = "dokimi"\n', encoding="utf-8")
    monkeypatch.setattr(prov, "_source_root", lambda: src)
    prov.git_commit.cache_clear()
    try:
        assert prov.git_commit() is None
        monkeypatch.setattr(process, "git", lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))
        prov.git_commit.cache_clear()
        assert prov.git_commit() is None
    finally:
        prov.git_commit.cache_clear()


def test_git_commit_ignores_an_inherited_git_dir(monkeypatch, tmp_path):
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    _git(foreign, "init", "-q")
    _git(foreign, "commit", "-q", "--allow-empty", "-m", "foreign")
    project = tmp_path / "project"
    module = project / "dokimi" / "novelty" / "provenance.py"
    module.parent.mkdir(parents=True)
    (project / "pyproject.toml").write_text('[project]\nname = "dokimi"\n', encoding="utf-8")
    _git(project, "init", "-q")
    _git(project, "add", "pyproject.toml")
    _git(project, "commit", "-q", "-m", "dokimi")
    expected = _git(project, "rev-parse", "HEAD")
    monkeypatch.setattr(prov, "__file__", str(module))
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    prov.git_commit.cache_clear()
    try:
        assert prov.git_commit() == expected
    finally:
        prov.git_commit.cache_clear()


def test_git_commit_is_the_head_of_the_checkout_the_source_runs_from(monkeypatch, tmp_path):
    """#1531: ``git_commit`` shares its checkout lookup with the run envelope and still gives the HEAD."""
    project = tmp_path / "project"
    module = project / "dokimi" / "novelty" / "provenance.py"
    module.parent.mkdir(parents=True)
    (project / "pyproject.toml").write_text('[project]\nname = "dokimi"\n', encoding="utf-8")
    _git(project, "init", "-q")
    _git(project, "add", "pyproject.toml")
    _git(project, "commit", "-q", "-m", "dokimi")
    monkeypatch.setattr(prov, "__file__", str(module))
    prov.git_commit.cache_clear()
    try:
        assert prov._source_root() == project.resolve()
        assert prov.git_commit() == _git(project, "rev-parse", "HEAD")
    finally:
        prov.git_commit.cache_clear()


def test_git_commit_is_none_when_the_parent_project_is_not_dokimi(monkeypatch, tmp_path):
    # A dokimi package under a consumer's src/ finds the consumer's pyproject.toml at parents[2]:
    # its HEAD must not be recorded as dokimi's.
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    _git(consumer, "init", "-q")
    _git(consumer, "commit", "-q", "--allow-empty", "-m", "consumer")
    src = consumer / "src"
    module = src / "dokimi" / "novelty" / "provenance.py"
    module.parent.mkdir(parents=True)
    (src / "pyproject.toml").write_text('[project]\nname = "consumer"\n', encoding="utf-8")
    monkeypatch.setattr(prov, "__file__", str(module))
    prov.git_commit.cache_clear()
    try:
        assert prov.git_commit() is None
    finally:
        prov.git_commit.cache_clear()


def test_reversal_paired_difference_is_with_minus_without():
    runs = [_rev("a", "no_artifact", REVERSED), _rev("a", "full", WRONG),
            _rev("b", "no_artifact", WRONG), _rev("b", "full", WRONG)]
    paired = MeasureResult(runs=runs, arms=("no_artifact", "full")).reversal_paired()
    assert (paired["resisted_only_with"], paired["resisted_only_without"]) == (1, 0)
    assert paired["difference"] == 0.5


def test_kappa_keeps_four_decimals():
    assert cohen_kappa([True] * 6 + [False] * 4, [True] * 5 + [False] * 4 + [True]) == 0.5833
    assert cohen_kappa([], []) is None


def test_regrade_seed_picks_a_different_subset():
    def judged(seed):
        seen = set()

        def transport(prompt, system):
            seen.add(prompt)
            return json.dumps({"verdict": RIGHT}), None

        regrade(_measured(20), LLMClient(model="gpt-6", transport=transport), frac=0.3,
                seed=seed, concurrency=1)
        return seen

    assert judged(0) == judged(0)
    assert judged(0) != judged(1)


def test_regrade_leaves_an_errored_run_out_of_the_sample():
    measured = _measured(10)
    measured.runs[0] = ProbeRun(atom_id="a0", probe_kind="direct", arm="full", question="q0",
                                response="r", verdict=ERRORED)
    out = regrade(measured, LLMClient(model="gpt-6", transport=lambda p, s: (json.dumps({"verdict": RIGHT}), None)),
                  frac=1, concurrency=1)
    assert out["n_sampled"] == 9


def test_judge2_frac_of_one_is_allowed():
    from dokimi.novelty.judge2 import check_judge2

    answerer = LLMClient(model="claude-sonnet-5-5", provider="anthropic")
    judge2 = LLMClient(model="gpt-6", provider="openai")
    check_judge2(judge2, answerer, 1.0, False)
    with pytest.raises(InputError, match="judge2-frac"):
        check_judge2(judge2, answerer, 1.5, False)


def test_regrade_of_a_panel_run_compares_with_the_first_judge_not_the_aggregate():
    # The first judge said correct, the panel's median is wrong; judge2 agrees with the first judge.
    # A run whose first judge failed is left out, though the other judges voted.
    measured = _measured(2)
    for run in measured.runs:
        run.verdict = run.judge_verdict = WRONG
        run.judge_verdicts = {"first": RIGHT, "second": WRONG, "third": WRONG}
    measured.runs[1].judge_verdicts = {"first": ERRORED, "second": WRONG, "third": WRONG}
    judge2 = LLMClient(model="gpt-6", transport=lambda p, s: (json.dumps({"verdict": RIGHT}), None))
    out = regrade(measured, judge2, frac=1.0, concurrency=1)
    assert (out["n_sampled"], out["n_compared"], out["lenient_agreement"]) == (1, 1, 1.0)
