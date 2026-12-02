# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--eval RUN`` (docs/runs.md "Reading a run"): a file, a run's directory, or the run_id or name
of a run directory under the runs root, resolved to the run's artifact of one kind."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import RUN_ID_ENV, save_artifact
from dokimi.runs.resolve import resolve, resolve_with
from dokimi.runs.rundir import Status, open_run
from dokimi.utils import InputError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "artifacts"


def _fixture(version: str) -> dict:
    return json.loads((FIXTURES / f"{version}.json").read_text(encoding="utf-8"))


@pytest.fixture
def root(tmp_path, monkeypatch):
    """``results/`` in the working directory, the default runs root."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.setattr(sys, "argv", ["dokimi", "eval", "arms", "run"])
    path = Path("results")
    path.mkdir()
    return path


def _run(root: Path, run_id: str, *kinds: str, name: str | None = None, out_dir: Path | None = None,
         status: Status = "complete") -> Path:
    """A run directory holding the fixture of each of ``kinds``, ended ``complete`` or as ``status``."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(RUN_ID_ENV, run_id)
        run = open_run(root, name=name, out_dir=out_dir)
        for kind in kinds:
            save_artifact(kind, _fixture(f"{kind}.v1"), run.artifact_path(kind))
        run.finish(status)
    return run.path


def test_a_file_reads_as_before_whatever_the_runs_root_holds(root):
    """docs/runs.md: "a file, read as before: a file at that path always wins"."""
    _run(root, "r-1", "eval", name="eval.json")
    Path("eval.json").write_text("{}", encoding="utf-8")

    assert resolve("eval.json", "eval", flag="--eval") == "eval.json"


def test_a_missing_path_that_cannot_be_a_run_id_is_left_to_the_reader(root):
    """docs/runs.md: "A path that cannot be a run id (eval/x.json) gets the error it got before"."""
    assert resolve("eval/x.json", "eval", flag="--eval") == "eval/x.json"


def test_a_run_id_reads_the_artifact_of_that_kind_its_run_json_lists(root):
    """docs/runs.md: "the run_id or the name (--name) of a run directory under the runs root"."""
    path = _run(root, "r-1", "eval", "answers")

    assert resolve("r-1", "eval", flag="--eval") == str(path / "eval.v1.json")
    assert resolve("r-1", "answers", flag="--answers") == str(path / "answers.v1.json")


def test_a_name_reads_the_run_that_has_it(root):
    """docs/runs.md: "the run_id or the name (--name) of a run directory under the runs root"."""
    path = _run(root, "r-1", "eval", name="nightly-7")

    assert path == root / "nightly-7"
    assert resolve("nightly-7", "eval", flag="--eval") == str(path / "eval.v1.json")


def test_a_run_id_finds_a_run_whose_out_dir_lies_deeper_under_the_root(root):
    """docs/runs.md: "as its run.json records them": an --out-dir under the root is found by its run_id too."""
    path = _run(root, "r-1", "eval", out_dir=root / "ci" / "job-3")

    assert resolve("r-1", "eval", flag="--eval") == str(path / "eval.v1.json")


def test_a_run_directory_outside_the_root_is_read_by_its_path(root, tmp_path):
    """docs/runs.md: "a run's directory, one that holds a run.json, wherever it is"."""
    path = _run(root, "r-1", "eval", out_dir=tmp_path / "elsewhere" / "out")

    assert resolve(str(path), "eval", flag="--eval") == str(path / "eval.v1.json")


def test_an_empty_value_inside_a_run_directory_is_left_to_the_reader(root, monkeypatch):
    """``--eval ""`` names no path: the run.json of the working directory does not make it that run."""
    path = _run(root, "r-1", "eval")
    monkeypatch.chdir(path)

    assert resolve("", "eval", flag="--eval") == ""


def test_a_path_that_cannot_be_looked_at_is_left_to_the_reader(root):
    """A NUL in the value makes looking at it fail: the reader reports that path, as before."""
    assert resolve("r-1\0", "eval", flag="--eval") == "r-1\0"


def test_a_directory_that_is_no_run_is_left_to_the_reader(root):
    """docs/runs.md: "a run's directory, one that holds a run.json": any other directory reads as before."""
    Path("eval").mkdir()

    assert resolve("eval", "eval", flag="--eval") == "eval"


def test_a_directory_that_is_no_run_is_left_to_the_reader_when_there_is_no_runs_root(root):
    """docs/runs.md: "a run's directory, one that holds a run.json": any other directory reads as before."""
    root.rmdir()
    Path("eval").mkdir()

    assert resolve("eval", "eval", flag="--eval") == "eval"


def test_a_directory_without_a_run_json_does_not_hide_the_run_of_its_name(root):
    """docs/runs.md: "A directory without a run.json does not hide a run of its name"."""
    Path("eval").mkdir()
    path = _run(root, "r-1", "eval", name="eval")

    assert resolve("eval", "eval", flag="--eval") == str(path / "eval.v1.json")


def test_an_unknown_run_id_says_there_is_no_such_file_or_run(root):
    """docs/runs.md: "A run_id or name that no run directory under the root has exits 2"."""
    _run(root, "r-1", "eval")

    with pytest.raises(InputError, match=r"^--eval r-2: no file of that name, and no run under results/ "
                                         r"has it as its run_id or name$"):
        resolve("r-2", "eval", flag="--eval")


def test_an_unknown_run_id_with_no_runs_root_names_the_missing_root(root):
    """docs/runs.md exit codes: "no run with that run_id or name (or no runs root)" exits 2."""
    root.rmdir()

    with pytest.raises(InputError, match=r"^--eval r-2: no file of that name, and no runs root: results/"):
        resolve("r-2", "eval", flag="--eval")


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root")
def test_a_runs_root_that_cannot_be_listed_is_not_read_as_no_run(root):
    """docs/runs.md exit codes: "or a runs root that cannot be listed" exits 2, saying so."""
    root.chmod(0)
    try:
        with pytest.raises(InputError, match=r"^--eval nightly-7: no file of that name, and the runs root "
                                             r"results/ cannot be listed, so no run can be looked up "
                                             r"\(cannot list: Permission denied\)$"):
            resolve("nightly-7", "eval", flag="--eval")
    finally:
        root.chmod(0o755)


def test_a_run_id_two_runs_have_names_both(root):
    """docs/runs.md: "and so does one that two runs have (two --out-dir runs that shared a DOKIMI_RUN_ID)"."""
    _run(root, "r-1", "eval", out_dir=root / "a")
    _run(root, "r-1", "eval", out_dir=root / "b")

    with pytest.raises(InputError, match=r"2 runs under results/ have that run_id or name") as exc:
        resolve("r-1", "eval", flag="--eval")
    assert str(root / "a") in str(exc.value) and str(root / "b") in str(exc.value)


def test_a_copy_of_a_run_json_beside_it_is_not_a_second_run(root):
    """docs/runs.md: a run is a directory whose run.json lists its artifacts; another file of the
    run.v1 schema in it (a backup) does not make the name ambiguous."""
    path = _run(root, "r-1", "eval", name="nightly")
    (path / "previous-run.json").write_bytes((path / "run.json").read_bytes())

    assert resolve("nightly", "eval", flag="--eval") == str(path / "eval.v1.json")


def test_a_run_without_that_kind_says_what_it_lists(root):
    """docs/runs.md: "A run that lists none of that kind, or more than one, exits 2 and says what it lists"."""
    _run(root, "r-1", "arms")

    with pytest.raises(InputError, match=r"has no eval artifact \(it lists: arms\)$"):
        resolve("r-1", "eval", flag="--eval")


def test_a_run_with_two_artifacts_of_the_kind_names_them(root):
    """docs/runs.md: "A run that lists none of that kind, or more than one, exits 2 and says what it lists"."""
    path = _run(root, "r-1", "eval")
    (path / "cells").mkdir()
    save_artifact("eval", _fixture("eval.v1"), path / "cells" / "c.json")
    record = json.loads((path / "run.json").read_text(encoding="utf-8"))
    record["artifacts"].append({"kind": "eval", "path": "cells/c.json"})
    (path / "run.json").write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(InputError, match=r"has 2 eval artifacts \(eval\.v1\.json, cells/c\.json\): "
                                         r"give the path of one$"):
        resolve("r-1", "eval", flag="--eval")


@pytest.mark.parametrize("status, said", [("incomplete", "incomplete"), ("failed", "failed")])
def test_a_run_that_did_not_end_complete_is_refused_and_named_by_its_file(root, status, said):
    """docs/runs.md: "A run that has not ended complete ... exits 2 ... The error names the file"."""
    path = _run(root, "r-1", "eval", status=status)

    with pytest.raises(InputError, match=rf"is not complete \({said}\), so its eval may cover only part"):
        resolve("r-1", "eval", flag="--eval")
    with pytest.raises(InputError) as exc:
        resolve("r-1", "eval", flag="--eval")
    assert str(path / "eval.v1.json") in str(exc.value)
    assert resolve(str(path / "eval.v1.json"), "eval", flag="--eval") == str(path / "eval.v1.json")


def test_a_stopped_run_says_why_it_stopped(root, monkeypatch):
    """docs/runs.md: "A run that has not ended complete (running, incomplete after a stop, failed) exits 2"."""
    monkeypatch.setenv(RUN_ID_ENV, "r-1")
    with pytest.raises(KeyboardInterrupt), open_run(root) as run:
        save_artifact("eval", _fixture("eval.v1"), run.artifact_path("eval"))
        raise KeyboardInterrupt

    with pytest.raises(InputError, match=r"is not complete \(incomplete, interrupted\)"):
        resolve("r-1", "eval", flag="--eval")


def test_a_running_run_is_refused(root, monkeypatch):
    """docs/runs.md: "A run that has not ended complete (running, incomplete after a stop, failed) exits 2"."""
    monkeypatch.setenv(RUN_ID_ENV, "r-1")
    open_run(root)

    with pytest.raises(InputError, match=r"is not complete \(running\), so its eval may cover only part of it: "
                                         r"give the file's path to read it anyway$"):
        resolve("r-1", "eval", flag="--eval")


def test_a_listed_file_that_is_gone_is_refused(root):
    """docs/runs.md exit codes: "or a listed file that is not there" exits 2."""
    path = _run(root, "r-1", "eval")
    (path / "eval.v1.json").unlink()

    with pytest.raises(InputError, match=r"lists its eval as eval\.v1\.json, which is not a file there$"):
        resolve("r-1", "eval", flag="--eval")


def test_a_listed_path_that_is_a_directory_is_refused(root):
    """docs/runs.md exit codes: "or a listed file that is not there" exits 2."""
    path = _run(root, "r-1", "eval")
    (path / "eval.v1.json").unlink()
    (path / "eval.v1.json").mkdir()

    with pytest.raises(InputError, match=r"lists its eval as eval\.v1\.json, which is not a file there$"):
        resolve("r-1", "eval", flag="--eval")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")
def test_a_run_json_that_is_a_fifo_is_refused_without_opening_it(root):
    """docs/runs.md exit codes: "a run.json that cannot be read" exits 2; opening a FIFO would block."""
    Path("d").mkdir()
    os.mkfifo("d/run.json")

    with pytest.raises(InputError, match=r"^--eval d: d/run\.json is not a regular file$"):
        resolve("d", "eval", flag="--eval")


def test_a_run_json_that_does_not_meet_run_v1_is_refused(root):
    """docs/runs.md exit codes: "a run.json that cannot be read or does not meet run.v1" exits 2."""
    path = _run(root, "r-1", "eval")
    record = json.loads((path / "run.json").read_text(encoding="utf-8"))
    record["status"] = "done"
    (path / "run.json").write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(InputError, match=r"run\.json does not meet run\.v1: "):
        resolve(str(path), "eval", flag="--eval")


def test_a_run_json_found_by_run_id_that_does_not_meet_run_v1_is_refused(root):
    """docs/runs.md exit codes: "a run.json that cannot be read or does not meet run.v1" exits 2."""
    path = _run(root, "r-1", "eval")
    record = json.loads((path / "run.json").read_text(encoding="utf-8"))
    record["status"] = "done"
    (path / "run.json").write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(InputError, match=rf"^--eval r-1: {re.escape(str(path / 'run.json'))} does not meet run\.v1: "):
        resolve("r-1", "eval", flag="--eval")


def test_an_unreadable_run_json_of_another_run_does_not_stop_the_lookup(root):
    """docs/runs.md "Nothing is dropped silently": a run.json that changed since the scan is counted
    as unreadable, not a reason to fail every name."""
    other = _run(root, "r-0", "eval")
    path = _run(root, "r-1", "eval")
    from dokimi.runs import resolve as module

    real = module.load_document

    def load(p, version):
        if Path(p).parent == other:
            raise ValueError("not valid JSON")
        return real(p, version)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(module, "load_document", load)
        assert resolve("r-1", "eval", flag="--eval") == str(path / "eval.v1.json")
        with pytest.raises(InputError, match=r"\(1 entries could not be read, the first r-0/run\.json: "
                                             r"not valid JSON\)$"):
            resolve("r-2", "eval", flag="--eval")


def test_report_eval_reads_a_run_by_its_name(root, capsys, monkeypatch):
    """docs/runs.md: "report eval --eval RUN reads the run's eval"."""
    _run(root, "r-1", "eval", name="nightly-7")
    out = Path("r.md")
    monkeypatch.setattr(sys, "argv", ["dokimi", "report", "eval", "--product", "P", "--eval", "nightly-7",
                                      "--out", str(out)])
    cli.main()

    assert "How do I install the library?" in out.read_text(encoding="utf-8")


def test_report_eval_of_a_run_puts_the_runs_answers_in_its_sidecar(root, capsys, monkeypatch):
    """A run keeps its answers beside its eval, not in the answers/ next to eval/ that the Q&A sidecar
    reads for a file: the sidecar of a run's report holds the run's answer text."""
    _run(root, "r-1", "eval", "answers", name="nightly-7")
    monkeypatch.setattr(sys, "argv", ["dokimi", "report", "eval", "--product", "P", "--eval", "nightly-7",
                                      "--out", "r.md"])
    cli.main()

    records = json.loads(Path("r.qa.json").read_text(encoding="utf-8"))["records"]
    expected = {a["question_id"]: a["with_docs"]["answer"] for a in _fixture("answers.v1")["answers"]}
    assert {r["question_id"]: r["with_docs_answer"] for r in records} == expected


def test_report_eval_of_a_knowledge_run_puts_the_runs_answers_in_its_sidecar(root, capsys, monkeypatch):
    """The one-condition page of a knowledge run reads the run's answers for its sidecar too."""
    path = _run(root, "r-1", "eval", "answers", name="nightly-7")
    data = _fixture("eval.v1")
    del data["evaluations"][0]["with_docs"], data["evaluations"][0]["delta"]
    data["run_metadata"] = {"run_intent": "knowledge"}
    save_artifact("eval", data, path / "eval.v1.json")
    monkeypatch.setattr(sys, "argv", ["dokimi", "report", "eval", "--product", "P", "--eval", "nightly-7",
                                      "--out", "r.md"])
    cli.main()

    assert "one condition: without_docs" in capsys.readouterr().out
    records = json.loads(Path("r.qa.json").read_text(encoding="utf-8"))["records"]
    assert [r["without_docs_answer"] for r in records] == ["unsure"]


def test_a_run_gives_the_artifact_beside_the_one_read_or_empty_when_it_lists_none(root):
    """resolve_with: the run's ``beside`` artifact with its ``kind`` one, ``""`` for a run that
    lists none; a file has none (``None``: its reader looks next to it)."""
    path = _run(root, "r-1", "eval", "answers")
    _run(root, "r-2", "eval")
    Path("e.json").write_text("{}", encoding="utf-8")

    assert resolve_with("r-1", "eval", flag="--eval", beside="answers") == (
        str(path / "eval.v1.json"), str(path / "answers.v1.json"))
    assert resolve_with("r-2", "eval", flag="--eval", beside="answers")[1] == ""
    assert resolve_with("e.json", "eval", flag="--eval", beside="answers") == ("e.json", None)


def test_a_run_whose_listed_beside_file_is_gone_gives_empty(root):
    """A run listing answers that are not there still gives its eval: the report has no flag to
    take the answers' path, so it goes on without them."""
    path = _run(root, "r-1", "eval", "answers")
    (path / "answers.v1.json").unlink()

    assert resolve_with("r-1", "eval", flag="--eval", beside="answers") == (str(path / "eval.v1.json"), "")


def test_report_eval_of_a_run_with_two_answers_writes_a_sidecar_without_them(root, capsys, monkeypatch):
    """Two answers artifacts (one per cell, as add_artifact lists them) do not refuse the report:
    --eval has no way to pick one, so the sidecar goes without answers."""
    monkeypatch.setenv(RUN_ID_ENV, "r-1")
    run = open_run(root, name="nightly-7")
    save_artifact("eval", _fixture("eval.v1"), run.artifact_path("eval"))
    for cell in ("a", "b"):
        save_artifact("answers", _fixture("answers.v1"), run.path / cell / "answers.v1.json")
        run.add_artifact("answers", run.path / cell / "answers.v1.json")
    run.finish("complete")
    monkeypatch.setattr(sys, "argv", ["dokimi", "report", "eval", "--product", "P", "--eval", "nightly-7",
                                      "--out", "r.md"])
    cli.main()

    records = json.loads(Path("r.qa.json").read_text(encoding="utf-8"))["records"]
    assert [r["with_docs_answer"] for r in records] == [None]


@pytest.mark.parametrize("knowledge", [False, True], ids=["two-condition", "knowledge"])
def test_report_eval_of_a_run_without_answers_skips_the_answers_beside_its_eval(root, capsys, monkeypatch,
                                                                                 knowledge):
    """A run that lists its eval in eval/ and no answers: the answers/ next to eval/ are not the run's,
    so neither report page puts their text in its sidecar."""
    monkeypatch.setenv(RUN_ID_ENV, "r-1")
    run = open_run(root, name="nightly-7")
    data = _fixture("eval.v1")
    if knowledge:
        del data["evaluations"][0]["with_docs"], data["evaluations"][0]["delta"]
        data["run_metadata"] = {"run_intent": "knowledge"}
    save_artifact("eval", data, run.path / "eval" / "demo.json")
    run.add_artifact("eval", run.path / "eval" / "demo.json")
    run.finish("complete")
    save_artifact("answers", _fixture("answers.v1"), run.path / "answers" / "demo.json")
    monkeypatch.setattr(sys, "argv", ["dokimi", "report", "eval", "--product", "P", "--eval", "nightly-7",
                                      "--out", "r.md"])
    cli.main()

    records = json.loads(Path("r.qa.json").read_text(encoding="utf-8"))["records"]
    assert [(r["with_docs_answer"], r["without_docs_answer"]) for r in records] == [(None, None)]


def test_report_eval_exits_2_on_a_run_without_an_eval(root, capsys, monkeypatch):
    """docs/runs.md: "A run that lists none of that kind ... exits 2 and says what it lists"."""
    _run(root, "r-1", "arms")
    monkeypatch.setattr(sys, "argv", ["dokimi", "report", "eval", "--product", "P", "--eval", "r-1",
                                      "--out", "r.md"])
    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 2
    assert "--eval r-1: run results/r-1 has no eval artifact" in capsys.readouterr().err.replace("\\", "/")
    assert not Path("r.md").exists()


def test_eval_score_pointwise_judges_the_answers_of_a_run(root, monkeypatch):
    """docs/runs.md: "eval score pointwise --answers RUN [reads] its answers"."""
    from dokimi.eval.judge import Judge

    judged = []
    monkeypatch.setattr(Judge, "evaluate_answers",
                        lambda self, product, answers, output_path=None, concurrency=5: judged.extend(answers) or [])
    monkeypatch.setattr(Judge, "save_evaluations", lambda self, evaluations, path: None)
    _run(root, "r-1", "answers")
    monkeypatch.setattr(sys, "argv", ["dokimi", "eval", "score", "pointwise", "--product", "P", "--answers", "r-1",
                                      "--out", "e.json", "--judge-provider", "amazon-bedrock",
                                      "--judge-model", "us.anthropic.x"])
    cli.main()

    expected = _fixture("answers.v1")["answers"]
    assert [a.question_id for a in judged] == [a["question_id"] for a in expected]
