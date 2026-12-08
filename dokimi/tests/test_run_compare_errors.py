# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`run` and `compare` name a bad input file and exit 2 instead of ending in a traceback."""
import json

import pytest

from dokimi import cli
from tests import deep_yaml

SNAPSHOT = {"summary": {"docs": 1, "score": 0.5, "coverage": 0.5, "freshness_lite": 0.5, "readability": 0.5}}


def _main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


def _snapshot(path):
    path.write_text(json.dumps(SNAPSHOT), encoding="utf-8")
    return str(path)


def _write(path, content):
    if isinstance(content, bytes):
        path.write_bytes(content)
    elif content is not None:
        path.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("content", [None, "weights: [", "- a\n- b\n", "weights: {}\n", b"\xff\xfe", "version: 1\n"],
                         ids=["missing", "malformed", "not-a-mapping", "missing-fields", "not-utf8", "schema-invalid"])
def test_run_exits_2_on_a_bad_spec(tmp_path, monkeypatch, capsys, content):
    spec = tmp_path / "spec.yaml"
    _write(spec, content)
    code = _main(monkeypatch, "docs", "check", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and str(spec) in err
    assert not (tmp_path / "o.json").exists() and not (tmp_path / "o.md").exists()


@pytest.mark.parametrize("which", ["--baseline", "--candidate"])
@pytest.mark.parametrize("content", [None, "{not json", b"\xff\xfe", "[1]", "{}", "[" * 100000],
                         ids=["missing", "malformed", "not-utf8", "not-an-object", "no-summary", "too-deep"])
def test_compare_exits_2_on_a_bad_snapshot(tmp_path, monkeypatch, capsys, which, content):
    bad = tmp_path / "bad.json"
    _write(bad, content)
    good = _snapshot(tmp_path / "good.json")
    pair = {"--baseline": good, "--candidate": good, which: str(bad)}
    code = _main(monkeypatch, "docs", "compare", "--baseline", pair["--baseline"], "--candidate", pair["--candidate"],
                 "--out", str(tmp_path / "c.json"), "--out-md", str(tmp_path / "c.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and str(bad) in err
    assert not (tmp_path / "c.json").exists()


@pytest.mark.parametrize(
    "content",
    [None, "a: [", "- a\n", deep_yaml.OPEN, "thresholds:\n", "thresholds: []\n", "thresholds: {regressions: 3}\n",
     "thresholds: {regressions: }\n", "thresholds: {regressions: {score_drop_warn: null}}\n",
     "thresholds: {regressions: {score_drop_warn: [1]}}\n",
     "thresholds: {regressions: {score_drop_warn: .nan}}\n",
     "thresholds: {regressions: {score_drop_warn: .inf}}\n",
     "thresholds: {regressions: {score_drop_warn: -1}}\n",
     "thresholds: {regressions: {score_drop_warn: true}}\n",
     "thresholds: {regressions: {score_drop_warn: " + "9" * 400 + "}}\n",
     "thresholds: {regressions: {score_drop_warn: 0.1, score_drop_critical: .nan}}\n"],
    ids=["missing", "malformed", "not-a-mapping", "too-deep", "thresholds-empty", "thresholds-list",
         "regressions-scalar", "regressions-empty", "value-null", "value-list", "value-nan",
         "value-inf", "value-negative", "value-bool", "value-huge-int", "second-value-nan"])
def test_compare_exits_2_on_a_bad_spec(tmp_path, monkeypatch, capsys, content):
    spec = tmp_path / "spec.yaml"
    _write(spec, content)
    good = _snapshot(tmp_path / "good.json")
    code = _main(monkeypatch, "docs", "compare", "--baseline", good, "--candidate", good, "--spec", str(spec),
                 "--out", str(tmp_path / "c.json"), "--out-md", str(tmp_path / "c.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and str(spec) in err and "Traceback" not in err


@pytest.mark.parametrize("value", ["0", "0.05", "3"])
def test_compare_accepts_a_non_negative_regression_threshold(tmp_path, monkeypatch, value):
    spec = tmp_path / "spec.yaml"
    spec.write_text(f"thresholds: {{regressions: {{score_drop_warn: {value}}}}}\n", encoding="utf-8")
    good = _snapshot(tmp_path / "good.json")
    argv = ["dokimi", "docs", "compare", "--baseline", good, "--candidate", good, "--spec", str(spec),
            "--out", str(tmp_path / "c.json"), "--out-md", str(tmp_path / "c.md")]
    monkeypatch.setattr("sys.argv", argv)
    cli.main()
    assert (tmp_path / "c.json").is_file()


_SPEC_MIN_DOCS = (
    "weights:\n  coverage: 0.4\n  freshness_lite: 0.3\n  readability: 0.3\n"
    "metrics:\n  freshness_lite:\n    max_age_days: 365\n  readability:\n    grade_max: 12\n"
    "golden_manifest:\n  include: ['docs/**/*.md']\n  exclude: []\n  min_docs: 3\n  max_docs: 10\n"
)


@pytest.mark.parametrize("docs", [0, 1])
@pytest.mark.parametrize("strict", [[], ["--strict"]], ids=["plain", "strict"])
def test_run_exits_2_when_the_root_has_fewer_docs_than_min_docs(tmp_path, monkeypatch, capsys, docs, strict):
    (tmp_path / "docs").mkdir()  # none measured is a min_docs violation too, as the README says
    for i in range(docs):
        (tmp_path / "docs" / f"{i}.md").write_text("# A\n\ntext\n", encoding="utf-8")
    spec = tmp_path / "spec.yaml"
    spec.write_text(_SPEC_MIN_DOCS, encoding="utf-8")
    code = _main(monkeypatch, "docs", "check", *strict, "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and "min_docs" in err and "Traceback" not in err


@pytest.mark.parametrize("pattern", ["", "/etc/*"], ids=["empty", "absolute"])
def test_run_exits_2_on_an_unusable_include_pattern(tmp_path, monkeypatch, capsys, pattern):
    spec = tmp_path / "spec.yaml"
    spec.write_text(_SPEC_MIN_DOCS.replace("'docs/**/*.md'", repr(pattern)), encoding="utf-8")
    code = _main(monkeypatch, "docs", "check", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and f"include pattern {pattern!r}" in err


def test_run_does_not_report_a_metric_error_as_bad_input(tmp_path, monkeypatch, capsys):
    from dokimi.runner import run

    def boom(text):
        raise ValueError("a defect, not an input")

    monkeypatch.setattr(run.coverage, "score", boom)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\ntext\n", encoding="utf-8")
    spec = tmp_path / "spec.yaml"
    spec.write_text(_SPEC_MIN_DOCS.replace("min_docs: 3", "min_docs: 1"), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "docs", "check", "--root", str(tmp_path), "--spec", str(spec),
                                     "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md")])
    with pytest.raises(SystemExit) as exc:  # a crash: exit 5, not the input refusal (exit 2)
        cli.main()
    assert exc.value.code == 5
    assert "a defect, not an input" in capsys.readouterr().err


@pytest.mark.parametrize("which", ["--baseline", "--candidate"])
@pytest.mark.parametrize("field,value", [
    ("docs", "1"), ("score", None), ("coverage", True), ("score", float("nan")), ("score", float("inf")),
    ("readability", 1e999), ("docs", 1.5), ("score", 10**400), ("example_pass_rate", 10**400), ("example_pass_rate", float("nan")), ("example_pass_rate", "x"),
])
def test_compare_exits_2_on_a_non_numeric_summary_value(tmp_path, monkeypatch, capsys, which, field, value):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"summary": {**SNAPSHOT["summary"], field: value}}), encoding="utf-8")
    good = _snapshot(tmp_path / "good.json")
    pair = {"--baseline": good, "--candidate": good, which: str(bad)}
    code = _main(monkeypatch, "docs", "compare", "--baseline", pair["--baseline"], "--candidate", pair["--candidate"],
                 "--out", str(tmp_path / "c.json"), "--out-md", str(tmp_path / "c.md"))
    assert code == 2
    err = capsys.readouterr().err
    role = "base" if which == "--baseline" else which[2:]  # the snapshot is still named base in the message
    assert err.startswith("Error: ") and f"Invalid {role} snapshot {bad}" in err and f"`{field}`" in err


def test_compare_does_not_report_a_regression_check_error_as_bad_input(tmp_path, monkeypatch, capsys):
    from dokimi.runner import compare

    def boom(diff, spec):
        raise ValueError("a defect, not an input")

    monkeypatch.setattr(compare, "detect_regressions", boom)
    good = _snapshot(tmp_path / "good.json")
    spec = tmp_path / "spec.yaml"
    spec.write_text("thresholds: {}\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "docs", "compare", "--baseline", good, "--candidate", good, "--spec", str(spec),
                                     "--out", str(tmp_path / "c.json"), "--out-md", str(tmp_path / "c.md")])
    with pytest.raises(SystemExit) as exc:  # a crash: exit 5, not the input refusal (exit 2)
        cli.main()
    assert exc.value.code == 5
    assert "a defect, not an input" in capsys.readouterr().err


def _blocked(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")  # a regular file: nothing can be created below it
    return blocker


@pytest.mark.parametrize("which", ["json", "md"])
def test_compare_exits_2_when_an_output_cannot_be_written(tmp_path, monkeypatch, capsys, which):
    good = _snapshot(tmp_path / "good.json")
    blocked = _blocked(tmp_path) / "out"
    outs = {"json": str(tmp_path / "c.json"), "md": str(tmp_path / "c.md")}
    outs[which] = str(blocked)
    code = _main(monkeypatch, "docs", "compare", "--baseline", good, "--candidate", good,
                 "--out", outs["json"], "--out-md", outs["md"])
    assert code == 2
    err = capsys.readouterr().err
    assert f"Error: cannot write {blocked}" in err and "Traceback" not in err


@pytest.mark.parametrize("which", ["json", "md"])
def test_run_exits_2_when_an_output_cannot_be_written(tmp_path, monkeypatch, capsys, which):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\ntext\n", encoding="utf-8")
    spec = tmp_path / "spec.yaml"
    spec.write_text(_SPEC_MIN_DOCS.replace("min_docs: 3", "min_docs: 1"), encoding="utf-8")
    blocked = _blocked(tmp_path) / "out"
    outs = {"json": str(tmp_path / "o.json"), "md": str(tmp_path / "o.md")}
    outs[which] = str(blocked)
    code = _main(monkeypatch, "docs", "check", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", outs["json"], "--out-md", outs["md"])
    assert code == 2
    err = capsys.readouterr().err
    assert f"Error: cannot write {blocked}" in err and "Traceback" not in err


def test_run_exits_2_when_the_host_cannot_apply_example_limits(tmp_path, monkeypatch, capsys):
    from dokimi import process

    monkeypatch.setattr(process.sys, "platform", "darwin")  # RLIMIT_AS, the default 512 MiB cap, is refused
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\n```python\nimport package_that_does_not_exist\n```\n",
                                            encoding="utf-8")
    spec = tmp_path / "spec.yaml"
    spec.write_text(_SPEC_MIN_DOCS.replace("min_docs: 3", "min_docs: 1").replace(
        "metrics:\n", "metrics:\n  example_pass_rate:\n    enabled: true\n"
        "    execution:\n      backend: subprocess\n      allow_host: true\n"), encoding="utf-8")
    code = _main(monkeypatch, "docs", "check", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: python example not run: ") and "mem_mb: null" in err
    assert not (tmp_path / "o.json").exists()


_STRICT_BANDS = (
    "weights:\n  coverage: 0.4\n  freshness_lite: 0.3\n  readability: 0.3\n"
    "metrics:\n  freshness_lite:\n    max_age_days: 365\n  readability:\n    grade_max: 12\n"
    "critical_bands:\n  fail_on:\n    - condition: {condition}\n      value: 0.5\n"
)


def test_strict_run_exits_2_on_a_band_the_gate_cannot_read(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.yaml"
    spec.write_text(_STRICT_BANDS.format(condition="coverage_belw"), encoding="utf-8")
    code = _main(monkeypatch, "docs", "check", "--strict", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and str(spec) in err and "coverage_belw" in err and "Traceback" not in err


def test_strict_run_exits_2_when_a_band_metric_is_none(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.yaml"
    spec.write_text(_STRICT_BANDS.format(condition="coverage_below"), encoding="utf-8")
    summary = {"docs": 1, "score": 0.5, "coverage": None, "freshness_lite": 0.5, "readability": 0.5}
    monkeypatch.setattr("dokimi.commands.run.run_benchmark", lambda root, spec_path: {"summary": summary, "docs": []})
    monkeypatch.setattr("dokimi.commands.run.save_snapshot", lambda data, path: None)
    monkeypatch.setattr("dokimi.commands.run.write_run_report", lambda data, path: None)
    code = _main(monkeypatch, "docs", "check", "--strict", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and "coverage" in err and "Traceback" not in err


@pytest.mark.parametrize(("value", "code", "message"), [
    ("0.6", 1, "CRITICAL BAND VIOLATIONS"),
    (".nan", 2, "critical_bands.fail_on[0].value must be a finite number, got nan"),
])
def test_strict_run_refuses_a_band_that_is_not_finite_and_still_enforces_a_finite_one(
        tmp_path, monkeypatch, capsys, value, code, message):
    """#1778: a ``.nan`` band exits 2 under ``docs check --strict`` where it used to pass; 0.6 still exits 1."""
    spec = tmp_path / "spec.yaml"
    spec.write_text(_STRICT_BANDS.format(condition="coverage_below").replace("value: 0.5", f"value: {value}"),
                    encoding="utf-8")
    summary = {"docs": 1, "score": 0.5, "coverage": 0.5, "freshness_lite": 0.5, "readability": 0.5}
    monkeypatch.setattr("dokimi.commands.run.run_benchmark", lambda root, spec_path: {"summary": summary, "docs": []})
    monkeypatch.setattr("dokimi.commands.run.save_snapshot", lambda data, path: None)
    monkeypatch.setattr("dokimi.commands.run.write_run_report", lambda data, path: None)

    exit_code = _main(monkeypatch, "docs", "check", "--strict", "--root", str(tmp_path), "--spec", str(spec),
                      "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))

    err = capsys.readouterr().err
    assert exit_code == code and message in err
    if code == 2:
        assert err.startswith(f"Error: {spec}: critical_bands") and err.count(str(spec)) == 1
        assert "CRITICAL BAND VIOLATIONS" not in err


def test_run_refuses_a_nan_soft_floor_before_scoring(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.yaml"
    spec.write_text(_STRICT_BANDS.format(condition="coverage_below") +
                    "future: {soft_gate: {enabled: true, min_score: .nan}}\n", encoding="utf-8")

    def fail_if_run_started(*args, **kwargs):
        pytest.fail("a bad soft floor should stop the run before discovering documents")

    monkeypatch.setattr("dokimi.runner.run.discover_markdown", fail_if_run_started)
    code = _main(monkeypatch, "docs", "check", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    assert capsys.readouterr().err == f"Error: {spec.resolve()}: future.soft_gate.min_score must be a finite number, got nan\n"
    assert not (tmp_path / "o.json").exists()


def test_strict_run_names_the_file_with_a_bad_hard_floor(tmp_path, monkeypatch, capsys):
    spec = tmp_path / "spec.yaml"
    spec.write_text(_STRICT_BANDS.format(condition="coverage_below") +
                    "future: {hard_gate: {enabled: true, min_score: high}}\n", encoding="utf-8")
    code = _main(monkeypatch, "docs", "check", "--strict", "--root", str(tmp_path), "--spec", str(spec),
                 "--out", str(tmp_path / "o.json"), "--out-md", str(tmp_path / "o.md"))
    assert code == 2
    assert capsys.readouterr().err == f"Error: {spec.resolve()}: future.hard_gate.min_score must be a number, got 'high'\n"
