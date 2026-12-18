# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An output path that cannot be written is refused before any work (#2017, #2016, #2019, #2004).

``docs/quickstart.md`` ("Exit codes") says an output file that cannot be written is a bad invocation:
exit 2 with ``Error: cannot write ...``, no traceback, no model call and nothing left behind. The shapes
tested at each parameter are a directory where a file is expected, a file where a directory is expected,
a link into a missing directory, a parent that cannot be written and a read-only file that is written in place.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

import pytest

from dokimi import cli, llm
from tests import cli_faults as faults
from tests.cli_refusal import refusal

needs_modes = pytest.mark.skipif(not faults.MODES_ENFORCED, reason="running as root: a mode bit refuses nothing")


def run_cli(monkeypatch, cwd: Path, *argv: str):
    """``cli.main`` on ``argv`` in ``cwd`` with every model call answered ``{}``: the outcome and the calls made."""
    adapter = llm.FakeAdapter(respond=lambda _request: "{}")
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(sys, "argv", ["dokimi", *argv])
    with llm.use_adapter(adapter), refusal() as outcome:
        cli.main()
    return outcome, len(adapter.requests)


def bad_path(root: Path, shape: str) -> str:
    """A path of ``shape`` under ``root``, built as the contract harness builds it."""
    target = root / "bad"
    if shape == "directory":
        target.mkdir()
    elif shape == "not-a-directory":
        target.write_text("x", encoding="utf-8")
    elif shape == "dangling-link":
        target.symlink_to(root / "nowhere" / "x")
    elif shape == "read-only-file":
        target.write_text("old", encoding="utf-8")
        target.chmod(0o400)
    elif shape == "unwritable-parent":
        target = root / "ro" / "child"
        target.parent.mkdir()
        target.parent.chmod(0o500)
    return str(target)


@pytest.fixture
def shaped(tmp_path):
    """``shaped(shape)``: a bad path under ``tmp_path``; a parent made unwritable is restored for the cleanup."""
    def make(shape: str) -> str:
        if shape in {"unwritable-parent", "read-only-file"} and not faults.MODES_ENFORCED:
            pytest.skip("running as root: a mode bit refuses nothing")
        if shape == "dangling-link" and not faults.SYMLINKS_WORK:
            pytest.skip("symlinks cannot be made here")
        return bad_path(tmp_path, shape)

    yield make
    with contextlib.suppress(OSError):
        (tmp_path / "ro").chmod(0o700)


def refused(outcome) -> None:
    """The refusal of docs/quickstart.md: exit 2, ``Error: cannot write``, no traceback."""
    assert outcome.code == 2, outcome.err
    assert "Error: cannot write" in outcome.err
    assert "Traceback" not in outcome.err


FILE_SHAPES = ["directory", "dangling-link", "unwritable-parent"]


@pytest.mark.parametrize("shape", FILE_SHAPES + ["read-only-file"])
def test_content_novelty_view_refuses_an_unwritable_out_before_it_reads_its_inputs(monkeypatch, tmp_path, shaped, shape):
    """#2017: `--out` is checked first, so inputs that do not exist cannot be what the refusal names."""
    bad = shaped(shape)
    outcome, calls = run_cli(monkeypatch, tmp_path, "content", "novelty", "view", "--novelty", "no-novelty.json",
                             "--atoms", "no-atoms.json", "--out", bad)
    refused(outcome)
    assert calls == 0
    if shape == "read-only-file":
        assert Path(bad).read_text(encoding="utf-8") == "old"


def test_content_novelty_view_writes_into_a_directory_it_makes(monkeypatch, tmp_path):
    """#2017: a good `--out` in a directory that does not exist yet is still written."""
    (tmp_path / "n.json").write_text(faults._NOVELTY, encoding="utf-8")
    (tmp_path / "a.json").write_text(faults._ATOMS, encoding="utf-8")
    outcome, _ = run_cli(monkeypatch, tmp_path, "content", "novelty", "view", "--novelty", "n.json", "--atoms", "a.json",
                         "--out", "new/dir/view.md")
    assert outcome.code == 0, outcome.err
    assert (tmp_path / "new" / "dir" / "view.md").is_file()


@pytest.mark.parametrize("shape", ["dangling-link", "unwritable-parent"])
def test_content_novelty_retest_refuses_an_unwritable_out_dir_before_it_reads_its_inputs(monkeypatch, tmp_path, shaped, shape):
    """#2017: the run directories are not read when `--out-dir` cannot take the report."""
    bad = shaped(shape)
    outcome, _ = run_cli(monkeypatch, tmp_path, "content", "novelty", "retest", "--baseline", "no-base",
                         "--retest", "no-retest", "--out-dir", bad)
    refused(outcome)


def test_content_novelty_retest_refuses_a_dangling_link_for_its_json_report_before_it_reads_its_inputs(monkeypatch, tmp_path):
    """#2017: `retest.json` that is a link into a missing directory is refused first, as `--out-dir` that cannot take it is."""
    if not faults.SYMLINKS_WORK:
        pytest.skip("symlinks cannot be made here")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "retest.json").symlink_to(tmp_path / "nowhere" / "x")
    outcome, _ = run_cli(monkeypatch, tmp_path, "content", "novelty", "retest", "--baseline", "no-base",
                         "--retest", "no-retest", "--out-dir", str(tmp_path / "out"))
    refused(outcome)


@needs_modes
def test_content_novelty_retest_refuses_a_read_only_report_before_it_writes_the_other_one(monkeypatch, tmp_path):
    """#2017: `retest.md` is written in place, so a read-only one is refused before `retest.json` is written."""
    out = tmp_path / "out"
    out.mkdir()
    report = out / "retest.md"
    report.write_text("old", encoding="utf-8")
    report.chmod(0o400)
    outcome, _ = run_cli(monkeypatch, tmp_path, "content", "novelty", "retest", "--baseline", "no-base",
                         "--retest", "no-retest", "--out-dir", str(out))
    refused(outcome)
    assert report.read_text(encoding="utf-8") == "old"
    assert not (out / "retest.json").exists()


def native_import(tmp_path: Path, **outputs: str) -> list[str]:
    """`eval native-import` of a good log, with ``--answers-out`` and ``--eval-out`` as given."""
    log = tmp_path / "log.json"
    log.write_text(faults.GOOD_CONTENT[("eval native-import", "log")], encoding="utf-8")
    argv = ["eval", "native-import", str(log)]
    for flag, value in outputs.items():
        argv += [f"--{flag.replace('_', '-')}", value]
    return argv


@pytest.mark.parametrize("shape", FILE_SHAPES)
@pytest.mark.parametrize("flag", ["answers_out", "eval_out"])
def test_eval_native_import_refuses_an_unwritable_output_before_it_writes_the_other(monkeypatch, tmp_path, shaped, flag, shape):
    """#2017: a bad `--eval-out` used to fail after `--answers-out` was written; now neither is written."""
    good = str(tmp_path / "answers.json")
    bad = shaped(shape)
    outputs = {"answers_out": bad} if flag == "answers_out" else {"answers_out": good, "eval_out": bad}
    outcome, _ = run_cli(monkeypatch, tmp_path, *native_import(tmp_path, **outputs))
    refused(outcome)
    assert not Path(good).exists()


def test_eval_native_import_writes_both_outputs_into_directories_it_makes(monkeypatch, tmp_path):
    """#2017: good outputs in directories that do not exist yet are still written."""
    outcome, _ = run_cli(monkeypatch, tmp_path, *native_import(tmp_path, answers_out="a/answers.json", eval_out="b/eval.json"))
    assert outcome.code == 0, outcome.err
    assert (tmp_path / "a" / "answers.json").is_file() and (tmp_path / "b" / "eval.json").is_file()


def catalog_novelty(tmp_path: Path, *words: str) -> list[str]:
    """`catalog novelty` of a one-skill root under a cap: ``words`` are its output options."""
    skill = tmp_path / "root" / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: s\ndescription: d\n---\nBody\n", encoding="utf-8")
    return ["catalog", "novelty", str(tmp_path / "root"), "--max-usd", "1", *words]


@pytest.mark.parametrize("shape", ["not-a-directory", "dangling-link", "unwritable-parent"])
def test_catalog_novelty_refuses_an_out_dir_it_cannot_make_before_any_paid_call(monkeypatch, tmp_path, shaped, shape):
    """#2017: a file or a link into a missing directory under `--out-dir` ended in a traceback."""
    bad = shaped(shape)
    outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(tmp_path, "--out-dir", bad))
    refused(outcome)
    assert calls == 0


@pytest.mark.parametrize("shape", ["not-a-directory", "dangling-link", "unwritable-parent"])
def test_catalog_novelty_refuses_an_out_dir_it_cannot_make_even_with_the_rows_file_elsewhere(monkeypatch, tmp_path, shaped, shape):
    """#2019: the `--out-dir` check does not rest on the default `--jsonl` inside it."""
    bad = shaped(shape)
    outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(tmp_path, "--out-dir", bad, "--jsonl", str(tmp_path / "rows.jsonl")))
    refused(outcome)
    assert calls == 0
    assert not (tmp_path / "rows.jsonl").exists()


@pytest.mark.parametrize("shape", FILE_SHAPES)
def test_catalog_novelty_refuses_an_unwritable_summary_out_before_any_paid_call(monkeypatch, tmp_path, shaped, shape):
    """#2017: a `--summary-out` that could not be written was found after the whole sweep."""
    bad = shaped(shape)
    outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(tmp_path, "--out-dir", str(tmp_path / "out"), "--summary-out", bad))
    refused(outcome)
    assert calls == 0
    assert not (tmp_path / "out").exists()


@needs_modes
def test_catalog_novelty_refuses_a_writable_summary_out_in_an_unwritable_directory_before_any_paid_call(monkeypatch, tmp_path):
    """The summary is published through a temp sibling, so a writable file in a read-only directory is refused up front, not after the paid sweep."""
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "summary.json").write_text("{}", encoding="utf-8")
    reports.chmod(0o500)
    try:
        outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(
            tmp_path, "--out-dir", str(tmp_path / "out"), "--summary-out", str(reports / "summary.json")))
    finally:
        reports.chmod(0o700)
    refused(outcome)
    assert calls == 0
    assert not (tmp_path / "out").exists()
    assert (reports / "summary.json").read_text(encoding="utf-8") == "{}"


@needs_modes
@pytest.mark.parametrize(("renames_over_read_only", "refuses"), [(False, True), (True, False)], ids=["windows", "posix"])
def test_catalog_novelty_summary_out_read_only_file_is_refused_where_rename_refuses_it(monkeypatch, tmp_path, renames_over_read_only, refuses):
    """os.replace refuses a read-only destination on Windows, so the summary there is refused up front; on POSIX the rename replaces it and the preflight accepts it."""
    from dokimi import atomic_write
    from dokimi.commands._output import check_artifact_output
    from dokimi.files import InputError
    monkeypatch.setattr(atomic_write, "_RENAME_REPLACES_READ_ONLY", renames_over_read_only)
    summary = tmp_path / "summary.json"
    summary.write_text("{}", encoding="utf-8")
    summary.chmod(0o400)
    if refuses:
        with pytest.raises(InputError, match="--summary-out"):
            check_artifact_output(str(summary), label="--summary-out", keep_parents=False, atomic_only=True)
    else:
        check_artifact_output(str(summary), label="--summary-out", keep_parents=False, atomic_only=True)
    assert summary.read_text(encoding="utf-8") == "{}"
    assert list(tmp_path.iterdir()) == [summary]


@needs_modes
def test_catalog_novelty_refuses_a_summary_out_link_in_an_unwritable_directory_before_any_paid_call(monkeypatch, tmp_path):
    """The temp sibling is made beside the link, not beside its target: a link in a read-only directory is refused up front."""
    reports, elsewhere = tmp_path / "reports", tmp_path / "elsewhere"
    reports.mkdir()
    elsewhere.mkdir()
    (elsewhere / "summary.json").write_text("{}", encoding="utf-8")
    (reports / "summary.json").symlink_to(elsewhere / "summary.json")
    reports.chmod(0o500)
    try:
        outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(
            tmp_path, "--out-dir", str(tmp_path / "out"), "--summary-out", str(reports / "summary.json")))
    finally:
        reports.chmod(0o700)
    refused(outcome)
    assert calls == 0
    assert not (tmp_path / "out").exists()
    assert (elsewhere / "summary.json").read_text(encoding="utf-8") == "{}"
    assert list(elsewhere.iterdir()) == [elsewhere / "summary.json"]


@pytest.mark.parametrize("argv", [
    ["content", "novelty", "view", "--novelty", "none.json", "--atoms", "none.json", "--out", "new/view.md"],
    ["content", "novelty", "retest", "--baseline", "none", "--retest", "none", "--out-dir", "new"],
    ["eval", "native-import", "none.json", "--answers-out", "new/answers.json", "--eval-out", "other/eval.json"],
    ["catalog", "novelty", "none", "--max-usd", "1", "--out-dir", "out", "--summary-out", "new/summary.json"],
], ids=["view", "retest", "native-import", "catalog-novelty"])
def test_a_refused_input_leaves_no_directory_made_for_the_output_check(monkeypatch, tmp_path, argv):
    """#2017: the check of an output in a directory that does not exist yet makes none of it, whatever refuses next."""
    outcome, _ = run_cli(monkeypatch, tmp_path, *argv)
    assert outcome.code == 2, outcome.err
    assert "Error: cannot write" not in outcome.err
    assert list(tmp_path.iterdir()) == []


def test_check_artifact_output_removes_the_directories_it_made_unless_asked_to_keep_them(tmp_path):
    """#2017: `keep_parents=False` makes none of the missing directories, whether the file can be written or not; the
    default keeps them (`answers generate` writes its checkpoint beside the output), and a refusal removes them."""
    from dokimi.commands._output import check_artifact_output
    from dokimi.files import InputError

    check_artifact_output(str(tmp_path / "a" / "b" / "out.json"), keep_parents=False)
    assert list(tmp_path.iterdir()) == []
    check_artifact_output(str(tmp_path / "kept" / "out.json"))
    assert (tmp_path / "kept").is_dir()
    (tmp_path / "file").write_text("x", encoding="utf-8")
    (tmp_path / "dir").mkdir()
    for keep in (True, False):
        with pytest.raises(InputError, match="cannot write"):
            check_artifact_output(str(tmp_path / "file" / "b" / "out.json"), keep_parents=keep)
        with pytest.raises(InputError, match="cannot write"):  # the output's own directory is a file
            check_artifact_output(str(tmp_path / "file" / "out.json"), keep_parents=keep)
        with pytest.raises(InputError, match="cannot write"):
            check_artifact_output(str(tmp_path / "dir"), keep_parents=keep)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dir", "file", "kept"]


def test_check_output_dir_leaves_nothing_behind(tmp_path):
    """#2017: probing a directory that does not exist yet makes none of it, whether it can be made or not."""
    from dokimi.commands._output import check_output_dir
    from dokimi.files import InputError

    check_output_dir(tmp_path / "a" / "b")
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(InputError, match=r"^cannot write --out-dir .*file.b"):
        check_output_dir(tmp_path / "file" / "b", label="--out-dir")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["file"]
    assert os.path.isfile(tmp_path / "file")


def plugin_delta(tmp_path: Path, *words: str) -> list[str]:
    """`arms plugin-delta` of two good runs that differ by their plugin set."""
    (tmp_path / "base.json").write_text(faults._plugin_run("none"), encoding="utf-8")
    (tmp_path / "plugin.json").write_text(faults._plugin_run("caveman"), encoding="utf-8")
    return ["arms", "plugin-delta", "--baseline", "base.json", "--plugin-json", "plugin.json", *words]


@pytest.mark.parametrize("shape", FILE_SHAPES + ["read-only-file"])
def test_arms_plugin_delta_refuses_an_unwritable_out_md_before_it_writes_or_makes_anything(monkeypatch, tmp_path, shaped, shape):
    """#2019: the report was refused after the JSON was written to `results/arms/plugin_delta.json`."""
    bad = shaped(shape)
    outcome, _ = run_cli(monkeypatch, tmp_path, *plugin_delta(tmp_path, "--out-md", bad))
    refused(outcome)
    assert not (tmp_path / "results").exists()
    if shape == "read-only-file":
        assert Path(bad).read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("shape", FILE_SHAPES)
def test_arms_plugin_delta_refuses_an_unwritable_out_before_it_makes_the_default_report_directory(monkeypatch, tmp_path, shaped, shape):
    """#2019: `--out` is checked first too, and its default `results/arms` is not made for a refusal."""
    bad = shaped(shape)
    outcome, _ = run_cli(monkeypatch, tmp_path, *plugin_delta(tmp_path, "--out", bad))
    refused(outcome)
    assert not (tmp_path / "results").exists()


def test_arms_plugin_delta_refuses_an_unwritable_out_before_it_reads_its_inputs(monkeypatch, tmp_path):
    """#2019: `--out` is refused before the runs are loaded, so an unreadable run does not hide it."""
    (tmp_path / "bad").mkdir()
    argv = plugin_delta(tmp_path, "--out", str(tmp_path / "bad"), "--out-md", "report.md")
    (tmp_path / "base.json").write_text("not json", encoding="utf-8")
    outcome, _ = run_cli(monkeypatch, tmp_path, *argv)
    refused(outcome)
    assert not (tmp_path / "report.md").exists()


def test_arms_plugin_delta_writes_both_reports_into_directories_it_makes(monkeypatch, tmp_path):
    """#2019: a good run is unchanged: the JSON and the report land in the default directory."""
    outcome, _ = run_cli(monkeypatch, tmp_path, *plugin_delta(tmp_path))
    assert outcome.code == 0, outcome.err
    assert (tmp_path / "results" / "arms" / "plugin_delta.json").is_file()
    assert (tmp_path / "results" / "arms" / "plugin_delta.md").is_file()


def preflight(tmp_path: Path, *words: str) -> list[str]:
    """`benchmark preflight` of the one-library registry of the bad-path contract."""
    (tmp_path / "r.json").write_text(faults.GOOD_CONTENT[("benchmark preflight", "--registry")], encoding="utf-8")
    return ["benchmark", "preflight", "--library", "y", "--registry", "r.json", *words]


def nothing_made_in(tmp_path: Path) -> bool:
    """Whether the preflight made none of its default directories (`results/<library>_final`, `.cache/context7`)."""
    return not (tmp_path / "results").exists() and not (tmp_path / ".cache").exists()


@pytest.mark.parametrize("shape", ["not-a-directory", "dangling-link", "unwritable-parent"])
def test_benchmark_preflight_refuses_an_unwritable_out_dir_before_it_makes_a_directory(monkeypatch, tmp_path, shaped, shape):
    """#2019: the refusal came after `.cache/context7` was made, and after the directory `--out-dir` names."""
    bad = shaped(shape)
    outcome, _ = run_cli(monkeypatch, tmp_path, *preflight(tmp_path, "--out-dir", bad))
    assert outcome.code == 2, outcome.err
    assert "output dir not writable" in outcome.err and "Traceback" not in outcome.err
    assert nothing_made_in(tmp_path)


@pytest.mark.parametrize("shape", ["missing", "not-a-directory", "dangling-link", "no-golden-set"])
def test_benchmark_preflight_refuses_a_questions_root_it_cannot_use_before_it_makes_a_directory(monkeypatch, tmp_path, shaped, shape):
    """#2019: `results/y_final` and `.cache/context7` were made before the questions root was refused."""
    if shape == "missing":
        root = str(tmp_path / "nowhere")
    elif shape == "no-golden-set":
        root = str(tmp_path / "empty")
        (tmp_path / "empty").mkdir()
    else:
        root = shaped(shape)
    outcome, _ = run_cli(monkeypatch, tmp_path, *preflight(tmp_path, "--questions-root", root))
    assert outcome.code == 2, outcome.err
    assert "questions root" in outcome.err and "Traceback" not in outcome.err
    assert nothing_made_in(tmp_path)


def test_benchmark_preflight_with_a_good_questions_root_still_checks_the_golden_set(monkeypatch, tmp_path):
    """#2019: a questions root with its golden set is still read: the run prints the set it found."""
    (tmp_path / "qroot").mkdir()
    (tmp_path / "qroot" / "y_golden.json").write_text(faults._QUESTIONS, encoding="utf-8")
    outcome, _ = run_cli(monkeypatch, tmp_path, *preflight(tmp_path, "--questions-root", "qroot", "--out-dir", "new/out"))
    assert "golden questions:" in outcome.out
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("shape", ["directory", "dangling-link", "unwritable-parent"])
def test_catalog_novelty_refuses_an_unwritable_jsonl_before_it_makes_the_out_dir(monkeypatch, tmp_path, shaped, shape):
    """#2019: `--jsonl` with an unwritable parent was refused after `--out-dir` was made."""
    bad = shaped(shape)
    outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(tmp_path, "--out-dir", str(tmp_path / "out"), "--jsonl", bad))
    assert outcome.code == 2, outcome.err
    assert "Traceback" not in outcome.err
    assert calls == 0
    assert not (tmp_path / "out").exists()


@needs_modes
def test_catalog_novelty_refuses_a_resumed_jsonl_in_an_unwritable_directory_before_it_makes_the_out_dir(monkeypatch, tmp_path):
    """#2061: a resumed run rewrites the rows through `rows.jsonl.part` beside them, so a writable rows file in a read-only directory is refused."""
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "rows.jsonl").write_text("", encoding="utf-8")
    reports.chmod(0o500)
    try:
        outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(
            tmp_path, "--out-dir", str(tmp_path / "out"), "--jsonl", str(reports / "rows.jsonl"), "--resume"))
    finally:
        reports.chmod(0o700)
    refused(outcome)
    assert calls == 0
    assert not (tmp_path / "out").exists()
    assert sorted(p.name for p in reports.iterdir()) == ["rows.jsonl"]


def test_catalog_novelty_makes_the_missing_directory_of_a_jsonl_it_checked(monkeypatch, tmp_path):
    """#2061: `--jsonl` and `--summary-out` in one missing directory: the checks leave none, so the sweep makes it before it opens the rows."""
    outcome, calls = run_cli(monkeypatch, tmp_path, *catalog_novelty(
        tmp_path, "--out-dir", str(tmp_path / "out"), "--jsonl", str(tmp_path / "reports" / "rows.jsonl"),
        "--summary-out", str(tmp_path / "reports" / "summary.json")))
    assert "Error: cannot write" not in outcome.err, outcome.err
    assert calls > 0
    assert (tmp_path / "reports" / "rows.jsonl").is_file()
    assert (tmp_path / "reports" / "summary.json").is_file()


def judged(tmp_path: Path, command: str, out: str) -> list[str]:
    """``command`` (a paid leaf that saves one file) on good inputs, with ``--out`` ``out``."""
    (tmp_path / "q.json").write_text(faults._QUESTIONS, encoding="utf-8")
    (tmp_path / "long.json").write_text(faults._LONG_ANSWERS, encoding="utf-8")
    (tmp_path / "arms.json").write_text(faults._plugin_run("none"), encoding="utf-8")
    inputs = {
        "eval questions analyze": ["--questions", "q.json", "--product", "x"],
        "eval questions review": ["--questions", "q.json", "--product", "x"],
        "eval judge validate": ["--answers", "long.json"],
        "eval judge wording": ["--answers", "long.json"],
        "eval score checklist": ["--answers", "arms.json", "--questions", "q.json"],
        "eval score pairwise": ["--answers", "arms.json"],
    }
    return [*command.split(), *inputs[command], "--out", out]


PAID_LEAVES = ["eval questions analyze", "eval questions review", "eval judge validate", "eval judge wording",
               "eval score checklist", "eval score pairwise"]


@pytest.mark.parametrize("shape", FILE_SHAPES)
@pytest.mark.parametrize("command", PAID_LEAVES)
def test_a_paid_leaf_refuses_an_unwritable_out_before_its_first_model_call(monkeypatch, tmp_path, shaped, command, shape):
    """#2016: the refusal came after 1, 3, 9, 54, 12 and 3 model calls (`eval questions analyze`, `review`,
    `eval judge validate`, `wording`, `eval score checklist`, `pairwise`); now no call is made and nothing is written."""
    bad = shaped(shape)
    outcome, calls = run_cli(monkeypatch, tmp_path, *judged(tmp_path, command, bad))
    refused(outcome)
    assert calls == 0
    if shape == "directory":
        assert list(Path(bad).iterdir()) == []


@needs_modes
@pytest.mark.parametrize("command", ["eval score checklist", "eval score pairwise"])
def test_eval_score_refuses_an_unwritable_markdown_report_before_its_first_model_call(monkeypatch, tmp_path, command):
    """#2016: the report is written beside the JSON as `<out>.md`; a directory there is refused first too."""
    (tmp_path / "out.md").mkdir()
    outcome, calls = run_cli(monkeypatch, tmp_path, *judged(tmp_path, command, str(tmp_path / "out.json")))
    refused(outcome)
    assert calls == 0
    assert not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("command", PAID_LEAVES)
def test_a_paid_leaf_that_stops_at_its_price_writes_no_output_and_makes_no_directory(monkeypatch, tmp_path, command):
    """#2016: a `--dry-run` makes no call and saves nothing, so an `--out` in a directory that does not exist is
    neither refused nor made."""
    outcome, calls = run_cli(monkeypatch, tmp_path, *judged(tmp_path, command, "new/dir/out.json"), "--dry-run")
    assert outcome.code == 0, outcome.err
    assert calls == 0
    assert not (tmp_path / "new").exists()


def refused_clean(command: str, param: str, fault: str) -> faults.Result:
    """The contract harness's run of ``command`` with ``param`` given a bad path of ``fault``: refused, nothing left."""
    found = next(p for p in faults.path_params()[command] if p.name == param)
    case = next((c for c in faults.cases(found) if c.fault == fault), None)
    if case is None:
        pytest.skip(f"{fault} is not applicable on this platform")
    result = faults.run(command, case)
    assert result.code == 2, result.err
    assert "Traceback" not in result.err
    assert result.calls == 0
    assert result.left == []
    return result


@pytest.mark.parametrize("fault", ["missing", "not-a-directory", "dangling-link"])
def test_catalog_eval_refuses_a_bad_catalog_root_without_making_the_out_dir(fault):
    """#2004: the refusal wrote an error `report.md` into an `--out-dir` it made."""
    refused_clean("catalog eval", "catalog_root", fault)


@pytest.mark.parametrize("fault", ["missing", "directory", "dangling-link", "link-out-of-root", "dotdot", "absolute"])
def test_repo_hits_judge_refuses_a_bad_labels_file_before_it_makes_the_batch_lock(fault):
    """#2004: the refusal came after `_eval/lock` was made in the batch."""
    refused_clean("repo hits judge", "--labels", fault)


@pytest.mark.parametrize("fault", ["directory", "unwritable-parent"])
def test_explore_run_refuses_a_bad_out_md_before_it_writes_the_run(fault):
    """#2004: the refusal came after `results/explore-runs/explore_runs.json` was written."""
    if fault == "unwritable-parent" and not faults.MODES_ENFORCED:
        pytest.skip("running as root: a mode bit refuses nothing")
    refused_clean("explore run", "--out-md", fault)


def test_refused_clean_skips_a_symlink_case_where_symlinks_do_not_work(monkeypatch):
    """The harness drops the link cases without symlinks; the helper skips them rather than raise StopIteration."""
    monkeypatch.setattr(faults, "SYMLINKS_WORK", False)
    with pytest.raises(pytest.skip.Exception):
        refused_clean("catalog eval", "catalog_root", "dangling-link")


def test_catalog_eval_with_a_bad_root_still_writes_the_error_receipt_into_an_out_dir_that_exists(monkeypatch, tmp_path):
    """#2004: an `--out-dir` that exists keeps its error receipt (it replaces an earlier PASS); only one that was
    not there is left unmade."""
    out = tmp_path / "out"
    out.mkdir()
    outcome, _ = run_cli(monkeypatch, tmp_path, "catalog", "eval", str(tmp_path / "nowhere"), "--out-dir", str(out))
    assert outcome.code == 2, outcome.err
    assert "Input error" in (out / "report.md").read_text(encoding="utf-8")

