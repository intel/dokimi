# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--baseline baseline:NAME``: a command that reads a baseline file takes a baseline's name
instead, and reads the artifact of its kind in the run the baseline points to (docs/runs.md,
"Reading a baseline: baseline:NAME"; #94 §2.3, "`compare RUN baseline:NAME` resolves it")."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import save_artifact
from dokimi.commands import baseline as manifest_baseline
from dokimi.commands.repo_scan import read_baseline
from dokimi.repos.l0.config import apply_baseline
from dokimi.files import InputError
from dokimi.runs import baseline

from test_plugin_delta import _arms_artifact

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "artifacts"
A, B = "20261101T000000Z-0000000a", "20261102T000000Z-0000000b"


def _fixture(version: str) -> dict:
    return json.loads((FIXTURES / f"{version}.json").read_text(encoding="utf-8"))


@pytest.fixture
def results(tmp_path, monkeypatch):
    """An empty ``results/`` runs root in the working directory, as the commands name it."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    root = Path("results")
    root.mkdir()
    return root


def _saved(monkeypatch, root: Path, run_id: str, kind: str, data: dict, path: str) -> Path:
    monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
    save_artifact(kind, data, root / path)
    monkeypatch.delenv("DOKIMI_RUN_ID")
    return root / path


def _main(monkeypatch, capsys, *argv: str) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# resolve_ref: the one resolver


def test_a_value_without_the_prefix_is_the_path_it_spells(results):
    assert baseline.resolve_ref("b/arms.json", "arms") == Path("b/arms.json")
    assert baseline.resolve_ref(r"C:\runs\arms.json", "arms") == Path(r"C:\runs\arms.json")


def test_a_baseline_name_is_the_artifact_of_the_kind_in_its_run(results, monkeypatch):
    _saved(monkeypatch, results, A, "eval", _fixture("eval.v1"), "a/eval.json")
    arms = _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    _saved(monkeypatch, results, B, "arms", _fixture("arms.v1"), "b/arms.json")
    baseline.save(results, "skill/a@main", A, None)

    assert baseline.resolve_ref("baseline:skill/a@main", "arms") == arms
    assert baseline.resolve_ref("baseline:skill/a@main", "eval") == results / "a" / "eval.json"


def test_a_moved_baseline_resolves_to_its_new_run(results, monkeypatch):
    _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    newer = _saved(monkeypatch, results, B, "arms", _fixture("arms.v1"), "b/arms.json")
    baseline.save(results, "main", A, None)
    baseline.save(results, "main", B, A)
    assert baseline.resolve_ref("baseline:main", "arms") == newer


def test_no_baseline_of_that_name_is_an_input_error(results, monkeypatch):
    _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    with pytest.raises(InputError, match=r"^no baseline main under the runs root .*results/$"):
        baseline.resolve_ref("baseline:main", "arms")  # no .baselines/ at all
    baseline.save(results, "nightly", A, None)
    with pytest.raises(InputError, match=r"^no baseline main under the runs root"):
        baseline.resolve_ref("baseline:main", "arms")


def test_a_name_that_matches_a_baseline_only_in_case_is_not_it(results, monkeypatch):
    _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    baseline.save(results, "main", A, None)
    with pytest.raises(InputError, match=r"no baseline MAIN .*\(baseline main differs only in case\)"):
        baseline.resolve_ref("baseline:MAIN", "arms")  # Windows and macOS would open main


@pytest.mark.parametrize("ref", ["baseline:", "baseline:../x", "baseline:a b"])
def test_a_value_that_is_not_a_baseline_name_is_refused(tmp_path, monkeypatch, ref):
    monkeypatch.chdir(tmp_path)  # and no runs root: the name is wrong wherever the root is
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    with pytest.raises(InputError, match="is not a baseline name"):
        baseline.resolve_ref(ref, "arms")


def test_no_runs_root_is_an_input_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    with pytest.raises(InputError, match=r"^no runs root: results/ does not exist"):
        baseline.resolve_ref("baseline:main", "arms")


def test_the_runs_root_is_the_one_dokimi_runs_dir_names(tmp_path, monkeypatch):
    other = tmp_path / "elsewhere"
    monkeypatch.setenv("DOKIMI_RUN_ID", A)
    arms = other / "a" / "arms.json"
    save_artifact("arms", _fixture("arms.v1"), arms)
    monkeypatch.delenv("DOKIMI_RUN_ID")
    baseline.save(other, "main", A, None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(other))
    assert baseline.resolve_ref("baseline:main", "arms") == arms


def test_a_run_with_no_artifact_of_the_kind_is_an_input_error(results, monkeypatch):
    _saved(monkeypatch, results, A, "eval", _fixture("eval.v1"), "a/eval.json")
    baseline.save(results, "main", A, None)
    with pytest.raises(InputError, match=rf"^baseline main points to run {A}, and no arms artifact "
                                         r"under the runs root .*results/ carries it$"):
        baseline.resolve_ref("baseline:main", "arms")


def test_a_run_removed_since_the_save_is_an_input_error(results, monkeypatch):
    arms = _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    baseline.save(results, "main", A, None)
    arms.unlink()
    with pytest.raises(InputError, match=rf"points to run {A}, and no arms artifact"):
        baseline.resolve_ref("baseline:main", "arms")


def test_an_unreadable_entry_is_named_when_no_artifact_is_found(results, monkeypatch):
    arms = _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    baseline.save(results, "main", A, None)
    arms.write_text('{"schema_version": "arms.v1", ', encoding="utf-8")  # cut short
    with pytest.raises(InputError, match=r"carries it; 1 entry under the root could not be read$"):
        baseline.resolve_ref("baseline:main", "arms")


def test_two_unreadable_entries_are_counted_in_the_plural(results, monkeypatch):
    arms = _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    other = _saved(monkeypatch, results, B, "arms", _fixture("arms.v1"), "b/arms.json")
    baseline.save(results, "main", A, None)
    arms.write_text('{"schema_version": "arms.v1", ', encoding="utf-8")  # cut short
    other.write_text('{"schema_version": "arms.v1", ', encoding="utf-8")  # cut short
    with pytest.raises(InputError, match=r"; 2 entries under the root could not be read$"):
        baseline.resolve_ref("baseline:main", "arms")


def test_a_run_with_several_artifacts_of_the_kind_names_them_and_picks_none(results, monkeypatch):
    for cell in ("c1", "c2", "c3", "c4"):
        _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), f"a/{cell}.json")
    baseline.save(results, "main", A, None)
    with pytest.raises(InputError) as exc:
        baseline.resolve_ref("baseline:main", "arms")
    assert str(exc.value) == (f"baseline main points to run {A}, which has 4 arms artifacts under the "
                              "runs root results/ (results/a/c1.json, results/a/c2.json, "
                              "results/a/c3.json and 1 more): give the one to compare against by its path")
    assert baseline.resolve_ref("results/a/c1.json", "arms").is_file()  # the path it names can be given


def test_three_artifacts_of_the_kind_are_all_named_with_no_count(results, monkeypatch):
    for cell in ("c1", "c2", "c3"):
        _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), f"a/{cell}.json")
    baseline.save(results, "main", A, None)
    with pytest.raises(InputError) as exc:
        baseline.resolve_ref("baseline:main", "arms")
    assert str(exc.value) == (f"baseline main points to run {A}, which has 3 arms artifacts "
                              "under the runs root results/ (results/a/c1.json, "
                              "results/a/c2.json, results/a/c3.json): give the one to compare "
                              "against by its path")


def test_a_pointer_that_holds_no_run_id_is_an_input_error(results, monkeypatch):
    _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    baseline.save(results, "main", A, None)
    (results / ".baselines" / "main").write_text("not a run id!\n", encoding="utf-8")
    with pytest.raises(InputError, match=r"^baseline main: holds no run id$"):
        baseline.resolve_ref("baseline:main", "arms")


# The commands that read a baseline


def test_arms_plugin_delta_reads_the_baseline_s_arms_artifact(results, monkeypatch, capsys, tmp_path):
    arms = _saved(monkeypatch, results, A, "arms", _arms_artifact(), "a/arms.json")
    plugin = tmp_path / "plugin.json"
    plugin.write_text(json.dumps(_arms_artifact("caveman:full")), encoding="utf-8")
    baseline.save(results, "main", A, None)

    outputs = []
    for ref in (str(arms), "baseline:main"):
        out = tmp_path / f"delta-{len(outputs)}.json"
        code, _, err = _main(monkeypatch, capsys, "arms", "plugin-delta", "--baseline", ref,
                             "--plugin-json", str(plugin), "--out", str(out))
        assert (code, err) == (0, "")
        outputs.append({k: v for k, v in json.loads(out.read_text(encoding="utf-8")).items()
                        if k != "run_id"})
    assert outputs[0] == outputs[1]
    assert outputs[1]["plugin_set"] == "caveman:full"


def test_arms_plugin_delta_exits_2_for_a_missing_baseline(results, monkeypatch, capsys, tmp_path):
    plugin = tmp_path / "plugin.json"
    plugin.write_text(json.dumps(_arms_artifact("caveman:full")), encoding="utf-8")
    code, _, err = _main(monkeypatch, capsys, "arms", "plugin-delta", "--baseline", "baseline:main",
                         "--plugin-json", str(plugin))
    assert code == 2
    assert "no baseline main under the runs root results/" in err


def test_docs_compare_reads_the_baseline_s_snapshot(results, monkeypatch, capsys, tmp_path):
    snapshot = _saved(monkeypatch, results, A, "docs_run", _fixture("docs_run.v1"), "a/current.json")
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps({**_fixture("docs_run.v1"),
                                     "summary": {**_fixture("docs_run.v1")["summary"], "docs": 3}}),
                         encoding="utf-8")
    baseline.save(results, "main", A, None)

    outputs = []
    for ref in (str(snapshot), "baseline:main"):
        code, out, err = _main(monkeypatch, capsys, "docs", "compare", "--baseline", ref,
                               "--candidate", str(candidate), "--out", str(tmp_path / "c.json"),
                               "--out-md", str(tmp_path / "c.md"))
        assert (code, err) == (0, "")
        outputs.append(json.loads((tmp_path / "c.json").read_text(encoding="utf-8")))
    assert outputs[0] == outputs[1]
    assert outputs[1]["diff"]["docs"] == 1


def test_docs_compare_exits_2_for_a_run_without_a_snapshot(results, monkeypatch, capsys, tmp_path):
    _saved(monkeypatch, results, A, "arms", _fixture("arms.v1"), "a/arms.json")
    baseline.save(results, "main", A, None)
    code, _, err = _main(monkeypatch, capsys, "docs", "compare", "--baseline", "baseline:main",
                         "--candidate", str(tmp_path / "c.json"))
    assert code == 2
    assert f"baseline main points to run {A}, and no docs_run artifact" in err


def test_repo_scan_marks_the_failures_the_baseline_s_report_also_fails(results, monkeypatch):
    report = _saved(monkeypatch, results, A, "repo_readiness", _fixture("repo_readiness.v1"),
                    "a/readiness.json")
    baseline.save(results, "main", A, None)

    old_fails = [c for c in _fixture("repo_readiness.v1")["claims"] if c["status"].startswith("fail")]
    blocks = []
    for ref in (report.as_posix(), "baseline:main"):  # a path is kept as given: give it with / here
        payload = {"claims": [dict(old_fails[0]),
                              {"file": "AGENTS.md", "kind": "link", "claim": "new.md", "status": "fail"}]}
        apply_baseline(payload, *read_baseline(argparse.Namespace(baseline=ref)))
        blocks.append(payload["baseline"])
    assert blocks[0] == blocks[1] == {"source": "results/a/readiness.json", "known": 1, "new": 1,
                                      "fixed": len(old_fails) - 1}


def test_repo_scan_refuses_a_baseline_name_that_is_not_one(results):
    with pytest.raises(InputError, match="is not a baseline name"):
        read_baseline(argparse.Namespace(baseline="baseline:-x"))


def _eval(delta: float, answer: str = "gpt-6.1-sol") -> dict:
    return {**_fixture("eval.v1"), "run_metadata": {"answer_provider": "openai", "answer_model": answer},
            "evaluations": [{"question_id": "q1", "question_text": "How do I install it?",
                             "with_docs": {"aggregate": 80.0},
                             "without_docs": {"aggregate": 80.0 - delta}, "delta": delta}]}


def test_baseline_compare_reads_the_eval_of_the_baseline_s_run(results, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(manifest_baseline, "BASELINES_DIR", tmp_path / "baselines" / "eval")
    _saved(monkeypatch, results, A, "eval", _eval(20.0), "a/eval.json")
    baseline.save(results, "main", A, None)
    saved_at = baseline.listed(results).pointers[0].saved_at_iso
    current = tmp_path / "current.json"
    current.write_text(json.dumps(_eval(10.0)), encoding="utf-8")

    code, out, err = _main(monkeypatch, capsys, "baseline", "compare", "--baseline", "baseline:main",
                           "--eval", str(current), "--max-lift-drop", "5")
    assert code == 1  # the lift fell by 10 points: the gate fails on the pointed run's eval
    assert out.startswith(f"Comparing against baseline: baseline:main (saved {saved_at})\n")
    assert re.search(r"^Avg delta +20\.0 +10\.0 +-10\.00$", out, re.M)
    assert "q1" in out and "-10.0" in out
    assert "Traceback" not in err
    assert not (tmp_path / "baselines").exists()  # the manifest store is not read or made


def test_baseline_compare_names_a_model_change_against_the_pointed_eval(results, monkeypatch, capsys,
                                                                       tmp_path):
    monkeypatch.setattr(manifest_baseline, "BASELINES_DIR", tmp_path / "baselines" / "eval")
    _saved(monkeypatch, results, A, "eval", _eval(20.0, answer="gpt-4o-mini"), "a/eval.json")
    baseline.save(results, "main", A, None)
    current = tmp_path / "current.json"
    current.write_text(json.dumps(_eval(20.0)), encoding="utf-8")

    code, _, err = _main(monkeypatch, capsys, "baseline", "compare", "--baseline", "baseline:main",
                         "--eval", str(current), "--strict")
    assert code == 4
    assert "Baseline 'baseline:main' was scored with different models (--strict)" in err
    assert "answer model: baseline openai/gpt-4o-mini, current openai/gpt-6.1-sol" in err


def test_baseline_compare_exits_2_for_a_missing_baseline_even_with_a_manifest(results, monkeypatch,
                                                                             capsys, tmp_path):
    monkeypatch.setattr(manifest_baseline, "BASELINES_DIR", tmp_path / "baselines" / "eval")
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(_eval(20.0)), encoding="utf-8")
    assert _main(monkeypatch, capsys, "baseline", "save", "--from-eval", str(saved), "--name", "main")[0] == 0
    current = tmp_path / "current.json"
    current.write_text(json.dumps(_eval(10.0)), encoding="utf-8")

    code, out, err = _main(monkeypatch, capsys, "baseline", "compare", "--baseline", "baseline:main",
                           "--eval", str(current))
    assert code == 2  # baseline:main is a runs baseline, not the manifest entry named main
    assert "no baseline main under the runs root results/" in err
    assert "Comparing" not in out


def test_baseline_compare_reads_a_manifest_entry_saved_under_a_baseline_name(results, monkeypatch, capsys,
                                                                            tmp_path):
    monkeypatch.setattr(manifest_baseline, "BASELINES_DIR", tmp_path / "baselines" / "eval")
    _saved(monkeypatch, results, A, "eval", _eval(5.0), "a/eval.json")
    baseline.save(results, "main", A, None)
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(_eval(20.0)), encoding="utf-8")
    assert _main(monkeypatch, capsys, "baseline", "save", "--from-eval", str(saved),
                 "--name", "entry")[0] == 0
    # Named baseline:main in the manifest only: a ":" in the copy's file name is a stream on Windows, not a file.
    index = tmp_path / "baselines" / "eval" / "manifest.json"
    manifest = json.loads(index.read_text(encoding="utf-8"))
    manifest["baselines"][0]["name"] = "baseline:main"
    index.write_text(json.dumps(manifest), encoding="utf-8")
    current = tmp_path / "current.json"
    current.write_text(json.dumps(_eval(10.0)), encoding="utf-8")

    code, out, err = _main(monkeypatch, capsys, "baseline", "compare", "--baseline", "baseline:main",
                           "--eval", str(current))
    assert (code, err) == (0, "")
    assert out.startswith("Comparing against baseline: baseline:main (saved 20")
    assert re.search(r"^Avg delta +20\.0 +10\.0 +-10\.00$", out, re.M)  # the entry's 20, not the run's 5


def test_baseline_compare_refuses_a_bad_name_before_looking_for_a_runs_root(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    current = tmp_path / "current.json"
    current.write_text(json.dumps(_eval(10.0)), encoding="utf-8")
    code, _, err = _main(monkeypatch, capsys, "baseline", "compare", "--baseline", "baseline:a b",
                         "--eval", str(current))
    assert code == 2
    assert "'a b' is not a baseline name" in err


def test_baseline_compare_still_reads_a_manifest_entry_by_its_name(results, monkeypatch, capsys,
                                                                  tmp_path):
    monkeypatch.setattr(manifest_baseline, "BASELINES_DIR", tmp_path / "baselines" / "eval")
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(_eval(20.0)), encoding="utf-8")
    assert _main(monkeypatch, capsys, "baseline", "save", "--from-eval", str(saved), "--name", "main")[0] == 0
    current = tmp_path / "current.json"
    current.write_text(json.dumps(_eval(10.0)), encoding="utf-8")

    code, out, _ = _main(monkeypatch, capsys, "baseline", "compare", "--baseline", "main",
                         "--eval", str(current))
    assert code == 0
    assert out.startswith("Comparing against baseline: main (saved ")
    assert re.search(r"^Avg delta +20\.0 +10\.0 +-10\.00$", out, re.M)
