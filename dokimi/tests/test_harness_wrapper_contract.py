# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Command wrapper rendering, operation markers, dry-run pairing and the guide's text (#1306)."""

from __future__ import annotations

from pathlib import Path

from dokimi.harnesses import load_task
from dokimi.harnesses.command import CommandHarness
from dokimi.harnesses.operations import load_operations
from dokimi.harnesses.runner import summarize_task_results
from tests.test_task_harnesses import _fixture_task


def test_unquoted_task_path_with_a_space_stays_one_argument(tmp_path):
    """#1306: the custom wrapper example of docs/coding-harnesses.md with a checkout path holding a space."""
    root = tmp_path / "content checkout"
    task = load_task(_fixture_task(root))
    harness = CommandHarness("command", "my-agent --task {task_path} --model {model} --out {output_dir}")
    cmd = harness.build_command(task, model="my model", output_dir=tmp_path / "out dir")
    assert cmd[cmd.index("--task") + 1] == task.path.as_posix()
    assert cmd[cmd.index("--model") + 1] == "my model"
    assert cmd[cmd.index("--out") + 1] == (tmp_path / "out dir").as_posix()


def test_quoted_and_empty_placeholders_keep_their_meaning(tmp_path):
    """#1306: a placeholder the author quoted, or one with no value, is not quoted a second time."""
    task = load_task(_fixture_task(tmp_path))
    quoted = CommandHarness("command", "run '{task_path}' \"{task}\" a\\ b")
    assert quoted.build_command(task, model=None, output_dir=None) == [
        "run", task.path.as_posix(), task.name, "a b"]
    empty = CommandHarness("command", "run --model {model} --out {output_dir}")
    assert empty.build_command(task, model=None, output_dir=None) == ["run", "--model", "--out"]


def test_marker_word_inside_a_sentence_is_not_an_operation():
    """#1306: only a line that starts with DOKIMI_OP is a marker (docs/coding-harnesses.md)."""
    out = (
        'DOKIMI_OP {"type":"subagent","name":"reviewer","status":"ok"}\n'
        '  DOKIMI_OP {"type":"tool","name":"indented"}\n'
        "The wrapper mentions DOKIMI_OP in its usage.\n"
        "DOKIMI_OPERATIONS_FILE=/tmp/x\n"
    )
    ops = load_operations(None, out, "")
    assert [(o.type, o.name) for o in ops] == [("subagent", "reviewer"), ("tool", "indented")]
    bad = load_operations(None, "DOKIMI_OP not json\n", "")
    assert [(o.type, o.name) for o in bad] == [("log_parse_error", "marker")]


def test_dry_run_cells_are_not_scored_pairs():
    """#1306: docs/coding-harnesses.md says McNemar pairs only cells both arms scored."""
    def row(harness, *, dry_run):
        return {"task": "t", "harness": harness, "passed": False, "reward": None, "operations": [],
                "elapsed_sec": 0.0, "metrics": {"dry_run": dry_run}}
    dry = summarize_task_results([row("a", dry_run=True), row("b", dry_run=True)], baseline_harness="a")
    assert dry["comparisons"]["b"]["mcnemar"] is None
    real = summarize_task_results([row("a", dry_run=False), row("b", dry_run=False)], baseline_harness="a")
    assert real["comparisons"]["b"]["mcnemar"]["n_both_failed"] == 1


def test_guide_states_the_discovery_and_marker_rules():
    """#1306: the guide says what the code does for an empty task.md, SWE-bench --tasks and tree scans."""
    guide = (Path(__file__).resolve().parents[1] / "docs" / "coding-harnesses.md").read_text(encoding="utf-8")
    flat = " ".join(guide.split())
    assert "nonempty BenchFlow document (an empty mapping `{}` is not one)" in flat
    assert "only the named ones with `--tasks`" in flat
    assert "A tree scan reports an unclaimed file only when it cannot be read or parsed" in flat
    assert "starts with `DOKIMI_OP` (after optional whitespace)" in flat
