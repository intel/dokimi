# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A deeply nested user file is refused (or read as bad, as the loader reads bad input), never a RecursionError.

Each case is a user-supplied file read by a loader that catches bad input: the loader's own refusal is what the
user sees. ``json.loads`` and ``yaml.safe_load`` raise RecursionError, not ValueError, past the interpreter's limit.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests import deep_yaml

DEEP = "[" * 200000 + "]" * 200000  # balanced: the parsers recurse on the nesting before they reach the end
HUGE_INT = "9" * 5000  # past Python's 4300-digit limit: tomllib, json and yaml raise a plain ValueError for it


def _deep(tmp_path: Path, name: str = "input.json", text: str = DEEP) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_load_ledger_refuses_a_deeply_nested_ledger_naming_it(tmp_path):
    from dokimi.repos.ledger import LedgerError, load_ledger

    path = _deep(tmp_path, "ledger.json")
    with pytest.raises(LedgerError) as exc:
        load_ledger(path)
    assert str(exc.value).startswith(f"ledger: {path} is not valid JSON")


def test_load_ledger_reports_a_missing_file_once(tmp_path):
    from dokimi.repos.ledger import LedgerError, load_ledger

    path = tmp_path / "missing.json"
    with pytest.raises(LedgerError) as exc:
        load_ledger(path)
    assert str(exc.value).startswith(f"ledger: cannot read {path}:")
    assert str(exc.value).count("cannot read") == 1


def test_repo_compare_ledger_deeply_nested_exits_2_naming_it(tmp_path, monkeypatch, capsys):
    from dokimi.cli import build_parser
    from tests.cli_refusal import refusal

    path = _deep(tmp_path, "ledger.json")
    monkeypatch.setattr("dokimi.repos.compare.compare", lambda *a, **k: {})  # the ledger is the input under test
    args = build_parser().parse_args(["repo", "compare", str(tmp_path), "--baseline", "a", "--ledger", str(path)])
    with refusal() as outcome:
        args.func(args)
    assert outcome.code == 2
    assert f"ledger: {path} is not valid JSON" in outcome.err and "Traceback" not in outcome.err


def test_batch_stamp_reads_a_deeply_nested_stamp_as_no_stamp(tmp_path):
    from dokimi.repos.compare import batch_stamp

    (tmp_path / "_eval").mkdir()
    (tmp_path / "_eval" / "batch.json").write_text(DEEP, encoding="utf-8")
    assert batch_stamp(tmp_path) == {}


def test_load_expectations_refuses_a_deeply_nested_yaml_naming_it(tmp_path):
    from dokimi.repos.conformance import ConformanceError, load_expectations

    path = _deep(tmp_path, "expectations.yaml", deep_yaml.CLOSED)
    with pytest.raises(ConformanceError, match="expectations.yaml"):
        load_expectations(path)


def test_load_eval_refuses_a_deeply_nested_eval_naming_it(tmp_path):
    from dokimi.report.eval_io import load_eval
    from dokimi.records import RecordError

    path = _deep(tmp_path, "eval.json")
    with pytest.raises(RecordError) as exc:
        load_eval(str(path))
    assert str(exc.value) == f"{path} is nested too deeply to read as JSON"


def test_answers_by_id_reads_a_deeply_nested_answers_file_as_no_answers(tmp_path):
    from dokimi.report.eval_io import answers_by_id

    assert answers_by_id(str(_deep(tmp_path, "answers.json"))) == {}


def test_repair_receipt_refuses_a_deeply_nested_report_naming_it(tmp_path):
    from dokimi.commands.repair_receipt import _load
    from dokimi.files import InputError

    path = _deep(tmp_path, "report.json")
    with pytest.raises(InputError, match="report.json"):
        _load(str(path))


def test_opportunities_refuses_a_deeply_nested_input_naming_it(tmp_path):
    from dokimi.commands.opportunities import _read
    from dokimi.files import InputError

    path = _deep(tmp_path, "input.json")
    with pytest.raises(InputError) as exc:
        _read(str(path), None)
    assert str(exc.value).startswith(f"{path}: not valid JSON")


def test_catalog_scan_resume_refuses_a_deeply_nested_complete_row_naming_it(tmp_path):
    from dokimi.commands.catalog_scan import _parse_row
    from dokimi.files import InputError

    path = _deep(tmp_path, "scan.jsonl")
    with pytest.raises(InputError, match="is not a scan row"):
        _parse_row((DEEP + "\n").encode(), path, 1)


def test_sweep_resume_refuses_a_deeply_nested_row_naming_it(tmp_path):
    from dokimi.files import InputError
    from dokimi.novelty.sweep import read_rows

    path = _deep(tmp_path, "sweep.jsonl", DEEP + "\n")
    with pytest.raises(InputError) as exc:
        read_rows(path)
    assert str(exc.value).startswith(f"--jsonl {path} line 1 is not a sweep row")


def test_task_source_jsonl_counts_a_deeply_nested_line_as_bad(tmp_path):
    from dokimi.task_formats.source import _parse_jsonl

    problems: list[str] = []
    assert _parse_jsonl(DEEP + "\n", problems) == []
    assert problems and problems[0].startswith("line 1: not valid JSON")


def test_upstream_manifest_refuses_a_deeply_nested_manifest_naming_it(tmp_path):
    from dokimi.external.upstream import load_manifest
    from dokimi.files import InputError

    path = _deep(tmp_path, "manifest.json")
    with pytest.raises(InputError, match="not a readable JSON manifest"):
        load_manifest(path, 0)


def test_upstream_manifest_refuses_a_5000_digit_number_naming_the_file(tmp_path):
    from dokimi.external.upstream import load_manifest
    from dokimi.files import InputError

    path = tmp_path / "manifest.json"
    path.write_text('{"n": ' + HUGE_INT + "}", encoding="utf-8")
    with pytest.raises(InputError, match="not a readable JSON manifest") as exc:
        load_manifest(path, 0)
    assert str(path) in str(exc.value)


def _candidates(path):
    from dokimi.repos.choices import load_candidate_file
    return load_candidate_file(str(path))


def _probes(path):
    from dokimi.repos.probes import load_probe_file
    return load_probe_file(str(path))


def _split_lock(path):
    from dokimi.eval.leakgate import lock_split
    return lock_split({"t1": "train"}, {"t1": "body"}, path, "2026-12-22T00:00:00Z")


@pytest.mark.parametrize("load, name, message", [(_candidates, "c.yaml", "--candidates "), (_probes, "p.yaml", "--probes "),
                                                 (_split_lock, "split.lock.json", "")],
                         ids=["candidates", "probes", "split-lock"])
def test_a_user_file_holding_a_5000_digit_number_is_refused_naming_it(tmp_path, load, name, message):
    path = tmp_path / name
    path.write_text('{"x": ' + HUGE_INT + "}", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load(path)
    assert str(exc.value).startswith(f"{message}{path}")


def test_skill_manifest_reports_a_deeply_nested_manifest_as_unreadable(tmp_path):
    from dokimi.skills.formats import _manifest

    path = _deep(tmp_path, "plugin.json")
    pkg = _manifest(path, "plugin")
    assert pkg.problems and pkg.problems[0].startswith("unreadable JSON")


def test_skill_manifest_reports_a_deeply_nested_marketplace_as_unreadable(tmp_path):
    from dokimi.skills.formats import FORMAT_CLAUDE_PLUGIN, _manifest

    plugin_dir = tmp_path / ".claude-plugin"
    plugin_dir.mkdir()
    plugin = _deep(plugin_dir, "plugin.json", '{"name": "sample"}')
    _deep(plugin_dir, "marketplace.json")

    pkg = _manifest(plugin, FORMAT_CLAUDE_PLUGIN)

    assert pkg.details["skills"] == 0
    assert len(pkg.problems) == 1
    assert pkg.problems[0].startswith("marketplace.json: unreadable JSON:")


def test_context7_settings_refuses_a_deeply_nested_runtime_config_naming_it(tmp_path, monkeypatch):
    import dokimi.config
    from dokimi.files import InputError
    from dokimi.mcp.factory import _context7_settings

    path = _deep(tmp_path, "config.yaml", deep_yaml.CLOSED)
    monkeypatch.setattr(dokimi.config, "runtime_config_path", lambda: path)
    with pytest.raises(InputError, match="cannot read the runtime config"):
        _context7_settings()


def test_eval_coverage_refuses_a_deeply_nested_evals_json_naming_it(tmp_path):
    from dokimi.eval_coverage import read_eval_rows

    path = _deep(tmp_path, "evals.json")  # a file root: _evals_files reads it as the one evals.json
    with pytest.raises(ValueError, match="not a skill-creator evals.json") as exc:
        read_eval_rows(path)
    assert str(path) in str(exc.value)


def test_skill_coverage_refuses_a_deeply_nested_evals_json_naming_it(tmp_path):
    from dokimi.skill_coverage import _evals_checks

    path = _deep(tmp_path, "evals.json")
    with pytest.raises(ValueError, match="not a skill-creator evals.json") as exc:
        _evals_checks(path)
    assert str(path) in str(exc.value)


def test_read_log_refuses_a_deeply_nested_log_naming_it(tmp_path):
    from dokimi.task_formats.imports.native_logs import read_log

    path = _deep(tmp_path, "log.json")
    with pytest.raises(ValueError, match="is not valid JSON") as exc:
        read_log(path)
    assert str(path) in str(exc.value)


def test_load_subject_refuses_a_deeply_nested_descriptor_naming_it(tmp_path):
    from dokimi.subjects.loader import load_subject

    path = _deep(tmp_path, "subject.json")
    with pytest.raises(ValueError, match="is not valid JSON") as exc:
        load_subject(path)
    assert str(path) in str(exc.value)


def test_swe_bench_test_list_reads_a_deeply_nested_cell_as_no_list():
    from dokimi.task_formats.datasets import _test_list

    assert _test_list(DEEP) is None  # a cell that is not a JSON list, as a malformed one is


def test_openai_evals_json_match_deep_ideal_is_dropped_with_a_note(tmp_path):
    import json

    from dokimi.task_formats.imports.openai_evals import import_file

    path = tmp_path / "samples.json"
    path.write_text(json.dumps([{"input": "q", "ideal": DEEP}]), encoding="utf-8")  # the ideal is a deep JSON string
    imp = import_file(path, grader="json_match")
    assert imp.lossy["ideal that is not JSON dropped"] == 1
    assert imp.questions and imp.questions[0]["grading"]["checks"][0]["type"] == "unsupported"


def test_awareness_record_refuses_a_deeply_nested_arms_file_naming_it(tmp_path):
    from types import SimpleNamespace

    from dokimi.files import InputError
    from dokimi.runs.arms_plan import record_matrix

    path = _deep(tmp_path, "arms.v1.json")
    with pytest.raises(InputError, match="is not valid JSON") as exc:
        record_matrix(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert str(path) in str(exc.value)


def test_awareness_record_requires_a_json_object_naming_the_arms_file(tmp_path):
    from types import SimpleNamespace

    from dokimi.files import InputError
    from dokimi.runs.arms_plan import record_matrix

    path = _deep(tmp_path, "arms.v1.json", text="[]")
    with pytest.raises(InputError, match="expected a JSON object") as exc:
        record_matrix(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert str(path) in str(exc.value)


def test_awareness_record_refuses_a_non_utf8_arms_file_naming_it(tmp_path):
    from types import SimpleNamespace

    from dokimi.files import InputError
    from dokimi.runs.arms_plan import record_matrix

    path = tmp_path / "arms.v1.json"
    path.write_bytes(b'{"terminated": "\xff\xfe"}')
    with pytest.raises(InputError, match="is not UTF-8 text") as exc:
        record_matrix(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert str(path) in str(exc.value)


def test_awareness_record_refuses_an_unreadable_arms_file_naming_it(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from dokimi.files import InputError
    from dokimi.runs.arms_plan import record_matrix

    path = tmp_path / "arms.v1.json"
    path.write_text("{}", encoding="utf-8")

    def denied(self, *args, **kwargs):  # root reads a chmod-000 file, so the denial is simulated
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_bytes", denied)  # read_json_input reads the bytes once
    with pytest.raises(InputError, match="cannot read") as exc:
        record_matrix(None, "product", [SimpleNamespace(name="cell")], ["arm"], {"cell": path})
    assert str(path) in str(exc.value)


def _fake_node(monkeypatch, write):
    """Stand in for node: ``write(out)`` leaves whatever the config reader would have written at ``out``."""
    from types import SimpleNamespace

    import dokimi.process

    def fake_run(argv, **_kwargs):
        write(Path(argv[-1]))
        return SimpleNamespace(ok=True, stderr="")

    monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/node")
    monkeypatch.setattr(dokimi.process, "run", fake_run)


def test_promptfoo_code_config_refuses_a_deeply_nested_output_naming_the_config(tmp_path, monkeypatch):
    from dokimi.files import InputError
    from dokimi.task_formats.imports.promptfoo import import_file

    path = tmp_path / "promptfooconfig.mjs"
    path.write_text("export default {}\n", encoding="utf-8")
    _fake_node(monkeypatch, lambda out: out.write_text(DEEP, encoding="utf-8"))
    with pytest.raises(InputError) as exc:
        import_file(path)
    assert str(path) in str(exc.value) and "Traceback" not in str(exc.value)


def test_promptfoo_code_config_refuses_a_non_utf8_output_naming_the_config(tmp_path, monkeypatch):
    from dokimi.task_formats.imports.promptfoo import import_file

    path = tmp_path / "promptfooconfig.mjs"
    path.write_text("export default {}\n", encoding="utf-8")
    _fake_node(monkeypatch, lambda out: out.write_bytes(b'{"x": "\xff"}'))
    with pytest.raises(ValueError, match="node wrote no JSON") as exc:
        import_file(path)
    assert str(path) in str(exc.value)


def test_subject_toml_refuses_a_deeply_nested_descriptor_naming_it(tmp_path):
    from dokimi.files import InputError
    from dokimi.subjects.loader import load_subject

    path = _deep(tmp_path, "subject.toml", text="a = " + DEEP)
    with pytest.raises(InputError, match="is not valid TOML") as exc:
        load_subject(path)
    assert str(path) in str(exc.value) and "Traceback" not in str(exc.value)


def test_subject_toml_refuses_an_integer_past_the_digit_limit_naming_it(tmp_path):
    from dokimi.files import InputError
    from dokimi.subjects.loader import load_subject

    path = _deep(tmp_path, "subject.toml", text="a = " + HUGE_INT)
    with pytest.raises(InputError, match="is not valid TOML") as exc:
        load_subject(path)
    assert str(path) in str(exc.value) and "Traceback" not in str(exc.value)


@pytest.mark.parametrize("text", ["a = " + DEEP, "a = " + HUGE_INT], ids=["nested", "integer"])
def test_catalog_show_of_a_subject_toml_the_parser_refuses_exits_through_the_input_error(tmp_path, text):
    import argparse

    from dokimi.commands.subjects import cmd_subjects_show
    from dokimi.files import InputError

    path = _deep(tmp_path, "subject.toml", text=text)
    with pytest.raises(InputError) as exc:
        cmd_subjects_show(argparse.Namespace(subject=str(path)))
    assert str(exc.value).startswith(f"cannot load subject: {path} is not valid TOML")


@pytest.mark.parametrize("text, message", [("x = " + DEEP, "nested too deeply"), ("n = " + HUGE_INT, "not valid TOML")],
                         ids=["nested", "integer"])
def test_task_toml_the_parser_refuses_is_a_value_error_naming_the_directory(tmp_path, text, message):
    from dokimi.harnesses.tasks import read_task_config

    (tmp_path / "task.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message) as exc:
        read_task_config(tmp_path)
    assert str(tmp_path) in str(exc.value)


def test_task_md_frontmatter_holding_a_5000_digit_number_is_a_value_error_naming_the_file(tmp_path):
    from dokimi.harnesses.tasks import read_task_config

    (tmp_path / "task.md").write_text("---\nn: " + HUGE_INT + "\n---\nDo it.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="task.md frontmatter is not valid YAML") as exc:
        read_task_config(tmp_path)
    assert str(tmp_path) in str(exc.value)


@pytest.mark.parametrize("text", ["model = " + DEEP, "model = " + HUGE_INT], ids=["nested", "integer"])
def test_a_codex_config_the_parser_refuses_is_read_as_one_with_no_model(tmp_path, text):
    from dokimi.novelty import cli_preset

    (tmp_path / "config.toml").write_text(text, encoding="utf-8")
    assert cli_preset.codex_config({"CODEX_HOME": str(tmp_path)}) == (None, "its config.toml sets no `model`")


def test_subject_toml_refuses_a_malformed_descriptor_naming_it(tmp_path):
    from dokimi.files import InputError
    from dokimi.subjects.loader import load_subject

    path = tmp_path / "subject.toml"
    path.write_text("id = \n", encoding="utf-8")
    with pytest.raises(InputError, match="is not valid TOML") as exc:
        load_subject(path)
    assert str(path) in str(exc.value)


def test_subject_toml_refuses_an_unreadable_descriptor_naming_it(tmp_path, monkeypatch):
    from dokimi.files import InputError
    from dokimi.subjects.loader import load_subject

    path = tmp_path / "subject.toml"
    path.write_text('id = "x"\n', encoding="utf-8")

    def denied(self, *args, **kwargs):  # root reads a chmod-000 file, so the denial is simulated
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", denied)
    with pytest.raises(InputError, match="cannot read") as exc:
        load_subject(path)
    assert str(path) in str(exc.value)


def test_subject_toml_refuses_a_non_utf8_descriptor_naming_it(tmp_path):
    from dokimi.files import InputError
    from dokimi.subjects.loader import load_subject

    path = tmp_path / "subject.toml"
    path.write_bytes(b'id = "\xff"\n')
    with pytest.raises(InputError, match="is not UTF-8 text") as exc:
        load_subject(path)
    assert str(path) in str(exc.value)
