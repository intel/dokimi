# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`eval native-import` refuses a native log that holds a value of the wrong type, before it writes (#2038).

docs/quickstart.md ("Exit codes"): a malformed input file exits 2. The log parses, so a wrong value inside used to
end the command in a traceback (exit 5): an attribute of a string, or an artifact the write refused.
"""

from __future__ import annotations

import copy
import json

import pytest

from dokimi import cli
from dokimi.task_formats.imports.native_logs import read_log

INSPECT = {"eval": {"model": "m"}, "samples": [{"id": 1, "input": "q", "output": {"completion": "a"},
                                                 "scores": {"match": {"value": "C"}}}]}
PROMPTFOO = {"results": {"results": [{"provider": {"id": "p"}, "testIdx": 0, "promptIdx": 0, "prompt": {"raw": "q"},
                                      "response": {"output": "a"}, "score": 1, "success": True}]}}

# (log, path of the changed field, new value, the field the refusal names, what it says the value should be)
WRONG = [
    (INSPECT, ["eval"], 42, "eval", "an object or null"),
    (INSPECT, ["eval"], "x", "eval", "an object or null"),
    (INSPECT, ["eval", "model"], 42, "eval.model", "a string or null"),
    (INSPECT, ["eval", "model"], ["a"], "eval.model", "a string or null"),
    (INSPECT, ["samples"], "x", "samples", "a list or null"),
    (INSPECT, ["samples"], {"a": 1}, "samples", "a list or null"),
    (INSPECT, ["samples"], [1], "samples[0]", "an object"),
    (INSPECT, ["samples"], [None], "samples[0]", "an object"),
    (INSPECT, ["samples", 0, "output"], "x", "samples[0].output", "an object or null"),
    (INSPECT, ["samples", 0, "output"], [1], "samples[0].output", "an object or null"),
    (INSPECT, ["samples", 0, "output", "completion"], 42, "samples[0].output.completion", "a string or null"),
    (INSPECT, ["samples", 0, "output", "completion"], ["a"], "samples[0].output.completion", "a string or null"),
    (INSPECT, ["samples", 0, "scores"], 5, "samples[0].scores", "an object or null"),
    (INSPECT, ["samples", 0, "scores"], [1], "samples[0].scores", "an object or null"),
    (INSPECT, ["samples", 0, "scores", "match"], 5, "samples[0].scores.match", "an object"),
    (INSPECT, ["samples", 0, "scores", "match"], "x", "samples[0].scores.match", "an object"),
    (PROMPTFOO, ["results"], "x", None, None),
    (PROMPTFOO, ["results", "results"], [1], "results.results[0]", "an object"),
    (PROMPTFOO, ["results", "results"], [None], "results.results[0]", "an object"),
    (PROMPTFOO, ["results", "results", 0, "provider"], "x", "results.results[0].provider", "an object or null"),
    (PROMPTFOO, ["results", "results", 0, "provider"], 5, "results.results[0].provider", "an object or null"),
    (PROMPTFOO, ["results", "results", 0, "testIdx"], {"a": 1}, "results.results[0].testIdx",
     "an integer, a string or null"),
    (PROMPTFOO, ["results", "results", 0, "promptIdx"], ["a"], "results.results[0].promptIdx",
     "an integer, a string or null"),
    (PROMPTFOO, ["results", "results", 0, "prompt"], "x", "results.results[0].prompt", "an object or null"),
    (PROMPTFOO, ["results", "results", 0, "response"], [1], "results.results[0].response", "an object or null"),
    (PROMPTFOO, ["results", "results", 0, "success"], "x", "results.results[0].success", "true, false or null"),
    (PROMPTFOO, ["results", "results", 0, "success"], {"a": 1}, "results.results[0].success", "true, false or null"),
]


def _log(tmp_path, base, path, value):
    doc = copy.deepcopy(base)
    node = doc
    for step in path[:-1]:
        node = node[step]
    node[path[-1]] = value
    log = tmp_path / "log.json"
    log.write_text(json.dumps(doc), encoding="utf-8")
    return log


def _message(log, field, what):
    if field is None:  # a promptfoo file whose `results` is not an object is no promptfoo file
        return f"{log}: neither an Inspect json log nor a promptfoo output file"
    return f"{log}: {field} is not {what}"


@pytest.mark.parametrize(("base", "path", "value", "field", "what"), WRONG)
def test_read_log_refuses_a_field_of_the_wrong_type_naming_the_file_and_the_field(base, path, value, field, what,
                                                                                tmp_path):
    log = _log(tmp_path, base, path, value)

    with pytest.raises(ValueError) as exc:
        read_log(log)

    assert str(exc.value) == _message(log, field, what)


@pytest.mark.parametrize("doc", [
    [], "x", 3, None, ["samples", "eval"], {}, {"eval": {"model": "m"}}, {"samples": []}, {"results": {}},
    {"results": {"results": {"a": 1}}}, {"results": {"results": "x"}},
])
def test_read_log_says_a_file_that_is_neither_log_is_neither(doc, tmp_path):
    log = tmp_path / "log.json"
    log.write_text(json.dumps(doc), encoding="utf-8")

    with pytest.raises(ValueError) as exc:
        read_log(log)

    assert str(exc.value) == f"{log}: neither an Inspect json log nor a promptfoo output file"


@pytest.mark.parametrize(("base", "path", "value"), [
    (INSPECT, ["eval"], None), (INSPECT, ["eval", "model"], None), (INSPECT, ["samples"], None),
    (INSPECT, ["samples", 0, "output"], None), (INSPECT, ["samples", 0, "output", "completion"], None),
    (INSPECT, ["samples", 0, "scores"], None), (INSPECT, ["samples", 0, "id"], None),
    (INSPECT, ["samples", 0, "input"], 42), (INSPECT, ["samples", 0, "error"], 5),
    (PROMPTFOO, ["results", "results", 0, "provider"], None), (PROMPTFOO, ["results", "results", 0, "testIdx"], "x"),
    (PROMPTFOO, ["results", "results", 0, "testIdx"], None), (PROMPTFOO, ["results", "results", 0, "promptIdx"], None),
    (PROMPTFOO, ["results", "results", 0, "success"], None), (PROMPTFOO, ["results", "results", 0, "score"], "x"),
    (PROMPTFOO, ["results", "results", 0, "response", "output"], {"a": 1}),
])
def test_read_log_still_reads_a_null_or_a_value_it_turns_into_text(base, path, value, tmp_path):
    run = read_log(_log(tmp_path, base, path, value))

    assert len(run.answers) == len(run.evaluations) == (1 if path != ["samples"] else 0)


@pytest.mark.parametrize(("base", "path", "value", "field", "what"), [
    WRONG[2],   # an Inspect `eval.model` of 42: refused at the write before
    WRONG[10],  # a `completion` of 42
    WRONG[17],  # promptfoo results that are not objects
    WRONG[25],  # a `success` of "x": a TypeError in the tally before
])
def test_the_command_exits_2_naming_the_log_before_it_writes(base, path, value, field, what, tmp_path, monkeypatch,
                                                           capsys):
    log = _log(tmp_path, base, path, value)
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "native-import", str(log), "--answers-out",
                                     str(tmp_path / "answers.json"), "--eval-out", str(tmp_path / "eval.json")])

    with pytest.raises(SystemExit) as exit_:
        cli.main()

    err = capsys.readouterr().err
    assert exit_.value.code == 2
    assert f"Error: {_message(log, field, what)}" in err
    assert "Traceback" not in err
    assert {p.name for p in tmp_path.iterdir()} == {"log.json"}


def test_the_command_still_imports_a_good_log(tmp_path, monkeypatch, capsys):
    log = _log(tmp_path, INSPECT, ["eval", "model"], "m")
    monkeypatch.setattr("sys.argv", ["dokimi", "eval", "native-import", str(log), "--answers-out",
                                     str(tmp_path / "answers.json"), "--eval-out", str(tmp_path / "eval.json")])

    cli.main()

    assert "inspect (m): 1 samples, native pass 1/1" in capsys.readouterr().out
    assert json.loads((tmp_path / "answers.json").read_text(encoding="utf-8"))["model"] == "m"
