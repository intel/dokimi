# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`trace inspect`: the prompt size of every model call, read from a Claude Code stream-json trace."""

from __future__ import annotations

import json

import pytest

from dokimi.cli import build_parser
from dokimi.context import TraceError, read_trace
from dokimi.files import InputError
from dokimi.context.trace import parse_trace


def _usage(fresh, created, read, out=1):
    return {"input_tokens": fresh, "cache_creation_input_tokens": created,
            "cache_read_input_tokens": read, "output_tokens": out}


def _assistant(mid, usage, *blocks, agent=None):
    return {"type": "assistant", "parent_tool_use_id": agent,
            "message": {"id": mid, "usage": usage, "content": list(blocks)}}


def _tool_use(tid, name, **args):
    return {"type": "tool_use", "id": tid, "name": name, "input": args}


def _result(tid, text, error=False, agent=None):
    return {"type": "user", "parent_tool_use_id": agent,
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": text,
                                     "is_error": error}]}}


INIT = {"type": "system", "subtype": "init", "claude_code_version": "2.1.296", "model": "m",
        "tools": ["Bash", "Read", "Task"], "mcp_servers": [{"name": "docs", "status": "connected"}],
        "skills": ["a", "b"], "agents": ["Explore"], "plugins": [{"name": "cc-plugin-agents-md"}]}


def _jsonl(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


RUN = _jsonl(
    INIT,
    # one call written as two messages (thinking, then the tool use): counted once
    _assistant("m1", _usage(10, 20000, 0), {"type": "thinking", "thinking": ""}),
    _assistant("m1", _usage(10, 20000, 0, out=40), _tool_use("t1", "Bash", command="ls")),
    _result("t1", "x" * 300),
    _assistant("m2", _usage(5, 400, 20010), _tool_use("t2", "Bash", command="ls")),  # same call again
    _result("t2", "x" * 300),
    _assistant("m3", _usage(5, 400, 20410), _tool_use("t3", "Read", file_path="/nope")),
    _result("t3", "File does not exist.", error=True),
    {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto", "pre_tokens": 20815,
                                                                          "post_tokens": 9000}},
    _assistant("m4", _usage(5, 3000, 9000), _tool_use("t4", "Task", prompt="look")),
    # the subagent's own window: counted apart, and its `ls` is not a repeat of the main thread's
    _assistant("s1", _usage(5, 5000, 0), _tool_use("t5", "Bash", command="ls"), agent="t4"),
    _result("t5", "y" * 50, agent="t4"),
    _result("t4", "done"),
    _assistant("m5", _usage(5, 100, 12000), {"type": "text", "text": "ok"}),
    {"type": "result", "subtype": "success", "num_turns": 5, "is_error": False},
)


@pytest.mark.outcome("cjm-context-trace")
def test_counts_one_call_per_message_id_and_sums_the_three_input_parts():
    trace = parse_trace(RUN)
    main = trace.main_calls()
    assert [c["prompt_tokens"] for c in main] == [20010, 20415, 20815, 12005, 12105]
    assert main[0]["output_tokens"] == 40  # the later block of the same call wins
    assert main[1]["new_tokens"] == 405


def test_summary_reads_the_main_thread():
    s = parse_trace(RUN).summary(window=100_000)
    assert s["calls"] == 5 and s["subagent_calls"] == 1
    assert (s["first_prompt_tokens"], s["peak_prompt_tokens"], s["final_prompt_tokens"]) == (20010, 20815, 12105)
    assert s["growth_tokens"] == 805
    assert s["peak_fill"] == pytest.approx(0.2082, abs=1e-4)
    assert s["compactions"] == 1
    assert s["surface"] == {"tools": 3, "mcp_servers": ["docs"], "skills": 2, "agents": 1,
                            "plugins": ["cc-plugin-agents-md"]}
    assert s["num_turns"] == 5 and s["result_subtype"] == "success"


def test_tool_results_failures_and_repeats():
    trace = parse_trace(RUN)
    s = trace.summary()
    assert s["tool_calls"] == 5
    assert s["failed_tool_calls"] == 1
    assert s["repeated_tool_calls"] == 1
    assert s["tool_result_chars"] == 300 + 300 + len("File does not exist.") + 50 + 4
    assert s["largest_tool_results"][0] == {"tool": "Bash", "calls": 3, "chars": 650, "max_chars": 300}
    assert trace.compactions == [{"trigger": "auto", "pre_tokens": 20815, "post_tokens": 9000, "after_call": 2, "at": None}]


def test_without_a_window_there_is_no_fill():
    assert parse_trace(RUN).summary()["peak_fill"] is None


def test_bad_lines_are_reported_and_skipped():
    trace = parse_trace("not json\n[1]\n" + _jsonl(
        _assistant("m1", _usage(1, 2, 3)),
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": ["text", 1]}]}},
    ))
    assert trace.errors == ["line 1: not JSON"]
    assert [c["prompt_tokens"] for c in trace.calls] == [6]


def test_list_content_counts_text_blocks_only():
    trace = parse_trace(_jsonl(
        _assistant("m1", _usage(1, 0, 0), _tool_use("t1", "Read", file_path="a.png")),
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": [
            {"type": "text", "text": "abc"}, {"type": "image", "source": {}}]}]}},
    ))
    assert trace.tools["Read"].result_chars == 3


def test_a_file_that_is_not_a_trace_is_an_error(tmp_path):
    path = tmp_path / "x.jsonl"
    path.write_text('{"type": "result"}\n', encoding="utf-8")
    with pytest.raises(TraceError, match="no assistant message"):
        read_trace(path)
    with pytest.raises(TraceError, match="cannot read"):
        read_trace(tmp_path / "missing.jsonl")


def _run_cli(argv, capsys):
    args = build_parser().parse_args(argv)
    args.func(args)
    return capsys.readouterr()


@pytest.mark.outcome("cjm-context-trace")
def test_cli_table_compares_traces(tmp_path, capsys):
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_text(RUN, encoding="utf-8")
    b.write_text(_jsonl(INIT, _assistant("m1", _usage(1, 30000, 0))), encoding="utf-8")
    out = _run_cli(["trace", "inspect", str(a), str(b), "--window", "100000", "--calls"], capsys).out
    rows = [line for line in out.splitlines() if line.startswith("| ")]
    assert rows[0].startswith("| trace | calls | first | peak | fill |")
    assert f"| {a} | 5 | 20,010 | 20,815 | 21% | 805 | 1 | 5 | 1 | 1 |" in rows[1]
    assert f"| {b} | 1 | 30,001 | 30,001 | 30% | 0 | 0 | 0 | 0 | 0 | 0 |" == rows[2]
    assert f"{a}: prompt tokens per call: 20010 20415 20815 12005 12105" in out
    assert f"{a}: largest tool results (chars): Bash 650" in out


@pytest.mark.outcome("cjm-context-trace")
def test_cli_json_single_trace(tmp_path, capsys):
    a = tmp_path / "a.jsonl"
    a.write_text("garbage\n" + RUN, encoding="utf-8")
    got = _run_cli(["trace", "inspect", str(a), "--json"], capsys)
    doc = json.loads(got.out)
    (data,) = doc["data"]  # a list for one trace too
    assert doc["status"] == "partial" and "skipped" in doc["reason"]  # the garbage line: part of the trace was not read
    assert data["trace"] == str(a) and data["peak_prompt_tokens"] == 20815
    assert "per_call" not in data and "compaction_events" not in data
    assert "line 1: not JSON" in got.err


@pytest.mark.outcome("cjm-context-trace")
def test_cli_missing_trace_is_an_input_error(tmp_path, capsys):
    # Test-narrowed: renamed from test_cli_missing_trace_exits_1; the exit it pins is 2 (input), not 1 (A2b)
    """Nothing read is a bad input (exit 2), not a partial result (exit 1)."""
    with pytest.raises(InputError, match="no trace could be read"):
        _run_cli(["trace", "inspect", str(tmp_path / "missing.jsonl")], capsys)


@pytest.mark.outcome("cjm-context-trace")
def test_cli_json_with_no_trace_read_is_an_input_error_document(tmp_path, monkeypatch, capsys):
    # Test-narrowed: renamed from ..._is_failed_with_no_data; --json prints the input error document (A2b)
    """Nothing read exits 2 with an `input` error document; a consumer that reads `error.code` sees a refusal."""
    from dokimi import cli

    monkeypatch.setattr("sys.argv", ["dokimi", "trace", "inspect", str(tmp_path / "missing.jsonl"), "--json"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    doc = json.loads(capsys.readouterr().out)
    assert exc.value.code == 2
    assert doc["kind"] == "trace inspect" and doc["data"] is None and doc["error"]["code"] == "input"


def test_a_bad_invocation_exits_2_with_an_input_error_document(monkeypatch, capsys):
    """`trace consistency --json` with no traces: exit 2 and an `input` error document, as every leaf after #480."""
    from dokimi import cli

    monkeypatch.setattr("sys.argv", ["dokimi", "trace", "consistency", "--json"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    doc = json.loads(capsys.readouterr().out)
    assert exc.value.code == 2
    assert doc["kind"] == "trace consistency" and doc["status"] == "failed" and doc["data"] is None
    assert doc["error"]["code"] == "input" and "give traces" in doc["error"]["message"]


def test_a_bad_invocation_without_json_prints_the_error_line_and_exits_2(monkeypatch, capsys):
    from dokimi import cli

    monkeypatch.setattr("sys.argv", ["dokimi", "trace", "consistency"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    got = capsys.readouterr()
    assert exc.value.code == 2 and got.err.startswith("Error: give traces") and got.out == ""


def test_cli_json_of_a_trace_with_no_skipped_line_is_complete(tmp_path, capsys):
    a = tmp_path / "a.jsonl"
    a.write_text(RUN, encoding="utf-8")
    doc = json.loads(_run_cli(["trace", "inspect", str(a), "--json"], capsys).out)
    assert doc["status"] == "complete" and doc["reason"] is None


@pytest.mark.parametrize("sep", [chr(0x2028), chr(0x2029), chr(0x85)])
def test_unicode_line_separators_inside_a_record_do_not_split_it(sep):
    """json.dumps(ensure_ascii=False) and JSON.stringify keep these raw inside strings."""
    lines = [_assistant("m1", _usage(5, 0, 100), {"type": "text", "text": f"a{sep}b"}),
             _result("t1", f"x{sep}y"),
             _assistant("m2", _usage(5, 0, 300))]
    raw = chr(10).join(json.dumps(r, ensure_ascii=False) for r in lines) + chr(10)
    got = parse_trace(raw)
    assert got.errors == []
    assert [c["prompt_tokens"] for c in got.calls] == [105, 305]
    assert sum(s.result_chars for s in got.tools.values()) == 3


def test_bom_and_undecodable_bytes_do_not_lose_the_rest(tmp_path):
    good = json.dumps(INIT) + chr(10) + json.dumps(_assistant("m1", _usage(5, 0, 100))) + chr(10)
    bom = tmp_path / "bom.jsonl"
    bom.write_bytes(b"\xef\xbb\xbf" + good.encode())
    got = read_trace(bom)
    assert got.errors == [] and got.surface["tools"] and len(got.calls) == 1
    bad = tmp_path / "bad.jsonl"
    bad.write_bytes(good.encode() + b"\xff\xfe" + chr(10).encode())
    got = read_trace(bad)
    assert len(got.calls) == 1 and len(got.errors) == 1


def test_utf16_trace_is_a_trace_error_not_a_traceback(tmp_path):
    path = tmp_path / "u16.jsonl"
    path.write_bytes(json.dumps(INIT).encode("utf-16"))
    with pytest.raises(TraceError):
        read_trace(path)


def test_infinite_usage_is_a_line_warning_not_a_crash():
    raw = '{"type":"assistant","message":{"id":"m","usage":{"input_tokens":Infinity}}}'
    got = parse_trace(raw + chr(10) + json.dumps(_assistant("m2", _usage(5, 0, 1))))
    assert len(got.calls) == 1 and "line 1: unexpected shape" in got.errors[0]


# a repeated message id: a later, sparser block must not erase what an earlier one recorded

@pytest.mark.parametrize("later", [{}, {"output_tokens": 90}, {"input_tokens": 3}])
def test_a_sparse_later_block_keeps_the_prompt(later):
    got = parse_trace(_jsonl(_assistant("m1", _usage(3, 100, 5000)), _assistant("m1", later)))
    (call,) = got.calls
    assert (call["prompt_tokens"], call["new_tokens"]) == (5103, 103)
    assert call["output_tokens"] == max(1, later.get("output_tokens", 0))


def test_a_later_block_keeps_the_thread_of_the_call():
    got = parse_trace(_jsonl(_assistant("m1", _usage(3, 100, 5000)), _assistant("m1", {}, agent="toolu_x")))
    assert got.summary()["calls"] == 1 and got.calls[0]["agent"] is None


def test_an_all_zero_block_is_not_a_call():
    zero = {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
    got = parse_trace(_jsonl(_assistant("m1", zero), _assistant("m1", _usage(3, 100, 5000)),
                             _assistant("m2", _usage(3, 100, 9000)), _assistant("m3", zero)))
    s = got.summary()
    assert s["calls"] == 2 and s["first_prompt_tokens"] == 5103 and s["final_prompt_tokens"] == 9103


# repeats: identical, successful, and nothing in between that could change the answer

def _repeats(*steps):
    """steps: (name, input, error) tool calls on the main thread, each with its result."""
    records = []
    for i, (name, args, error) in enumerate(steps):
        records.append(_assistant(f"m{i}", _usage(1, 0, 0), _tool_use(f"t{i}", name, **args)))
        records.append(_result(f"t{i}", "out", error=error))
    return parse_trace(_jsonl(*records)).summary()


def test_the_same_read_twice_is_a_repeat():
    assert _repeats(("Read", {"file_path": "/a"}, False), ("Read", {"file_path": "/a"}, False))[
        "repeated_tool_calls"] == 1


def test_a_repeat_needs_the_same_name_and_the_same_input():
    s = _repeats(("Read", {"file_path": "/a"}, False), ("Grep", {"file_path": "/a"}, False),
                 ("Read", {"file_path": "/b"}, False))
    assert s["repeated_tool_calls"] == 0


def test_a_retry_after_a_failure_is_not_a_repeat():
    s = _repeats(("Bash", {"command": "make test"}, True), ("Bash", {"command": "make test"}, False))
    assert (s["failed_tool_calls"], s["repeated_tool_calls"]) == (1, 0)


def test_a_read_after_an_edit_is_not_a_repeat():
    s = _repeats(("Read", {"file_path": "/a"}, False), ("Edit", {"file_path": "/a"}, False),
                 ("Read", {"file_path": "/a"}, False))
    assert s["repeated_tool_calls"] == 0


def test_failed_counts_calls_not_tools():
    s = _repeats(("Read", {"file_path": "/a"}, True), ("Read", {"file_path": "/b"}, True),
                 ("Read", {"file_path": "/c"}, False))
    assert (s["failed_tool_calls"], s["repeated_tool_calls"]) == (2, 0)


# the summary's limits and order

def _sized(*sizes):
    """One call per size, each to its own tool, whose result has that many characters."""
    records = []
    for i, size in enumerate(sizes):
        records.append(_assistant(f"m{i}", _usage(1, 0, 0), _tool_use(f"t{i}", f"T{i}")))
        records.append(_result(f"t{i}", "x" * size))
    return _jsonl(*records)


def test_largest_tool_results_are_the_five_heaviest_in_order_without_empty_ones():
    top = parse_trace(_sized(10, 0, 60, 30, 50, 20, 40)).summary()["largest_tool_results"]
    assert [t["tool"] for t in top] == ["T2", "T4", "T6", "T3", "T5"]
    assert all(t["chars"] for t in parse_trace(_sized(10, 0)).summary()["largest_tool_results"])


def test_cli_names_the_three_heaviest_tools(tmp_path, capsys):
    a = tmp_path / "a.jsonl"
    a.write_text(_sized(10, 40, 30, 20), encoding="utf-8")
    out = _run_cli(["trace", "inspect", str(a)], capsys).out
    assert f"{a}: largest tool results (chars): T1 40, T2 30, T3 20" in out.splitlines()


# compaction shapes

def test_camel_case_and_bare_compactions():
    got = parse_trace(_jsonl(
        _assistant("m1", _usage(1, 0, 0)),
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "manual", "preTokens": 7}},
        {"type": "system", "subtype": "compact_boundary"},
    ))
    assert got.compactions == [
        {"trigger": "manual", "pre_tokens": 7, "post_tokens": None, "after_call": 0, "at": None},
        {"trigger": None, "pre_tokens": None, "post_tokens": None, "after_call": 0, "at": None},
    ]


def test_camel_case_post_tokens_is_read():
    """#1292: `compactMetadata.postTokens` fills `post_tokens`, as `preTokens` fills `pre_tokens`."""
    got = parse_trace(_jsonl(
        _assistant("m1", _usage(20000, 0, 0)),
        {"type": "system", "subtype": "compact_boundary",
         "compactMetadata": {"trigger": "auto", "preTokens": 20000, "postTokens": 8123}},
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"postTokens": 0}},
    ))
    assert [(c["pre_tokens"], c["post_tokens"]) for c in got.compactions] == [(20000, 8123), (None, 0)]


# partial traces and the table's edges

def test_an_init_only_trace_reads_with_empty_numbers(tmp_path, capsys):
    a = tmp_path / "a.jsonl"
    a.write_text(_jsonl(INIT), encoding="utf-8")
    out = _run_cli(["trace", "inspect", str(a)], capsys).out
    assert out.splitlines()[0] == "| trace | calls | first | peak | growth | compact | tools | failed | repeat | result chars |"
    assert f"| {a} | 0 | – | – | – | 0 | 0 | 0 | 0 | 0 |" in out


def test_an_assistant_only_trace_has_no_surface():
    s = parse_trace(_jsonl(_assistant("m1", _usage(1, 2, 3)))).summary()
    assert s["surface"] == {} and s["harness_version"] is None and s["calls"] == 1


def test_a_pipe_in_a_trace_name_stays_in_its_cell(tmp_path, capsys):
    a = tmp_path / "a|b.jsonl"
    a.write_text(_jsonl(_assistant("m1", _usage(1, 0, 0))), encoding="utf-8")
    row = _run_cli(["trace", "inspect", str(a)], capsys).out.splitlines()[2]
    assert row.startswith(f"| {str(a).replace('|', chr(92) + '|')} | 1 |")


def test_one_unreadable_trace_does_not_lose_the_others(tmp_path, capsys):
    a, empty = tmp_path / "a.jsonl", tmp_path / "empty.jsonl"
    a.write_text(RUN, encoding="utf-8")
    empty.write_text("", encoding="utf-8")
    for extra in ([], ["--json"]):
        with pytest.raises(SystemExit) as exc:
            _run_cli(["trace", "inspect", str(empty), str(a), *extra], capsys)
        got = capsys.readouterr()
        assert exc.value.code == 1 and "empty.jsonl" in got.err
        if extra:
            assert [r["trace"] for r in json.loads(got.out)["data"]] == [str(a)]
        else:
            assert f"| {a} | 5 |" in got.out


@pytest.mark.parametrize("line", ["[" * 100_000, '{"n": ' + "9" * 5000 + "}"], ids=["deep", "long-int"])
def test_json_that_python_cannot_load_is_a_line_warning(line):
    got = parse_trace(line + chr(10) + json.dumps(_assistant("m1", _usage(1, 0, 0))))
    assert got.errors == ["line 1: not JSON"] and len(got.calls) == 1


@pytest.mark.outcome("cjm-context-trace")
def test_cli_fill_is_rounded_once_from_the_token_counts(tmp_path, capsys):
    """#962: docs/context-window.md: **fill** is peak over `--window` as a whole percent,
    rounded once from the token counts."""
    # 198,999 / 200,000 = 99.4995%: rounding to 4 places first gave 99.5% and showed 100%
    t = tmp_path / "fill.jsonl"
    t.write_text(_jsonl(_assistant("m1", _usage(198999, 0, 0))), encoding="utf-8")
    out = _run_cli(["trace", "inspect", str(t), "--window", "200000"], capsys).out
    assert f"| {t} | 1 | 198,999 | 198,999 | 99% | 0 |" in out


@pytest.mark.outcome("cjm-context-trace")
def test_cli_fill_of_a_full_window_is_100_percent(tmp_path, capsys):
    """#962: docs/context-window.md: **fill** is peak over `--window`; a peak equal to it is 100%."""
    t = tmp_path / "full.jsonl"
    t.write_text(_jsonl(_assistant("m1", _usage(200000, 0, 0))), encoding="utf-8")
    out = _run_cli(["trace", "inspect", str(t), "--window", "200000"], capsys).out
    assert f"| {t} | 1 | 200,000 | 200,000 | 100% | 0 |" in out


@pytest.mark.outcome("cjm-context-trace")
def test_result_chars_skips_an_image_block():
    """#962: docs/context-window.md: **result chars** is the text in tool results, in characters;
    a non-text block, such as an image a `Read` returns, adds nothing."""
    trace = parse_trace(_jsonl(
        _assistant("m1", _usage(1, 0, 0), _tool_use("t1", "Read", file_path="/a.png"), _tool_use("t2", "Bash", command="x")),
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "image", "source": {"data": "AAAA"}}]},
            {"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "é🙂"}]}]}},
    ))
    assert trace.summary()["tool_result_chars"] == 2


def _first_prompt(tmp_path, capsys, *records):
    a = tmp_path / "a.jsonl"
    a.write_text(_jsonl(INIT, *records), encoding="utf-8")
    doc = json.loads(_run_cli(["trace", "inspect", str(a), "--json"], capsys).out)
    return doc["data"][0]


@pytest.mark.outcome("cjm-context-trace")
def test_split_usage_blocks_sum_every_prompt_part(tmp_path, capsys):
    """#1088: blocks of one message id that each carry some counts add up to one prompt (§4.1)."""
    row = _first_prompt(
        tmp_path, capsys,
        _assistant("first", {"input_tokens": 7, "cache_read_input_tokens": 101}),
        _assistant("first", {"input_tokens": 7, "cache_creation_input_tokens": 11, "output_tokens": 4}))
    assert row["first_prompt_tokens"] == 119


@pytest.mark.outcome("cjm-context-trace")
def test_output_only_usage_leaves_the_prompt_unknown(tmp_path, capsys):
    """#1088: a usage with no prompt count is a null prompt, not a zero one (§4.1)."""
    row = _first_prompt(tmp_path, capsys, _assistant("first", {"output_tokens": 7}))
    assert row["first_prompt_tokens"] is None and row["peak_prompt_tokens"] is None
    assert row["final_prompt_tokens"] is None and row["growth_tokens"] is None
    assert row["output_tokens"] == 7


@pytest.mark.outcome("cjm-context-trace")
def test_prompt_counts_arriving_in_a_later_block_fill_an_unknown_prompt(tmp_path, capsys):
    """#1088: an output-only block followed by a block with counts of the same message has a prompt."""
    row = _first_prompt(
        tmp_path, capsys,
        _assistant("first", {"output_tokens": 7}),
        _assistant("first", {"input_tokens": 5, "cache_read_input_tokens": 0}))
    assert row["first_prompt_tokens"] == 5


@pytest.mark.outcome("cjm-context-trace")
def test_summary_skips_unknown_prompts_for_peak(tmp_path, capsys):
    """#1088: an unknown first prompt stays null; peak and final read the calls that have one."""
    row = _first_prompt(
        tmp_path, capsys,
        _assistant("m1", {"output_tokens": 3}),
        _assistant("m2", _usage(10, 0, 90)))
    assert row["first_prompt_tokens"] is None
    assert row["peak_prompt_tokens"] == row["final_prompt_tokens"] == 100
    assert row["growth_tokens"] is None


@pytest.mark.outcome("cjm-context-trace")
def test_calls_series_marks_an_unknown_prompt(tmp_path, capsys):
    """#1088: --calls prints a dash for a call with no prompt count, not None."""
    a = tmp_path / "a.jsonl"
    a.write_text(_jsonl(INIT, _assistant("m1", {"output_tokens": 3}), _assistant("m2", _usage(10, 0, 90))),
                 encoding="utf-8")
    out = _run_cli(["trace", "inspect", str(a), "--calls"], capsys).out
    assert f"{a}: prompt tokens per call: – 100" in out


@pytest.mark.outcome("cjm-context-trace")
def test_zero_prompt_block_before_output_only_block_keeps_the_zero(tmp_path, capsys):
    """#1088: a reported zero prompt count in an all-zero block is not lost when a later block of the id has output."""
    row = _first_prompt(
        tmp_path, capsys,
        _assistant("m1", {"input_tokens": 0}),
        _assistant("m1", {"output_tokens": 7}))
    assert row["first_prompt_tokens"] == 0 and row["peak_prompt_tokens"] == 0
    assert row["calls"] == 1 and row["output_tokens"] == 7


@pytest.mark.outcome("cjm-context-trace")
def test_all_zero_blocks_of_one_id_make_no_call(tmp_path, capsys):
    """#1088: blocks that stay all zero add no call."""
    row = _first_prompt(
        tmp_path, capsys,
        _assistant("m1", {"input_tokens": 0}),
        _assistant("m1", {"input_tokens": 0}))
    assert row["calls"] == 0


@pytest.mark.outcome("cjm-context-trace")
def test_a_call_that_becomes_real_keeps_its_first_block_position():
    """#1088: m1 opens all zero, m2 follows, m1 gets output later: m1 is still the first call, and a compaction stays after m2."""
    trace = parse_trace(_jsonl(
        _assistant("m1", {"input_tokens": 0}),
        _assistant("m2", {"input_tokens": 300}),
        {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto"}},
        _assistant("m1", {"output_tokens": 7})))
    assert [c["prompt_tokens"] for c in trace.calls] == [0, 300]
    assert [c["i"] for c in trace.calls] == [0, 1]
    assert all("line" not in c for c in trace.calls)
    assert trace.compactions[0]["after_call"] == 1


@pytest.mark.outcome("cjm-context-trace")
def test_a_compaction_before_a_promoted_call_stays_after_its_first_block():
    """#1088: m1 opens all zero, a compaction, m2, then m1 gets output: the compaction follows m1, not precedes every call."""
    trace = parse_trace(_jsonl(
        _assistant("m1", {"input_tokens": 0}),
        {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto"}},
        _assistant("m2", {"input_tokens": 300}),
        _assistant("m1", {"output_tokens": 7})))
    assert [c["prompt_tokens"] for c in trace.calls] == [0, 300]
    assert trace.compactions[0]["after_call"] == 0
    assert "line" not in trace.compactions[0]


def _drop_usage(run, mid):
    records = [json.loads(line) for line in run.splitlines()]
    for rec in records:
        if rec.get("message", {}).get("id") == mid:
            rec["message"].pop("usage", None)
    return _jsonl(*records)


@pytest.mark.outcome("cjm-context-trace")
def test_call_without_usage_is_counted_with_an_unknown_prompt(tmp_path, capsys):
    """#1278: docs/context-window.md counts model calls on the main thread; a missing usage is an unknown prompt."""
    p = tmp_path / "gap.jsonl"
    p.write_text(_drop_usage(RUN, "m5"), encoding="utf-8")
    out = _run_cli(["trace", "inspect", str(p), "--window", "200000", "--calls"], capsys).out
    assert f"| {p} | 5 |" in out
    assert f"{p}: prompt tokens per call: 20010 20415 20815 12005 \u2013" in out
    assert parse_trace(_drop_usage(RUN, "m5")).summary()["peak_prompt_tokens"] == 20815


def test_usage_missing_on_one_block_of_a_call_does_not_add_a_call():
    """#1278: blocks of one message id are one call, whether or not each carries usage."""
    first = _drop_usage(RUN, "m1")  # both m1 blocks lack usage: one unknown call, in first place
    calls = parse_trace(first).main_calls()
    assert len(calls) == 5 and calls[0]["prompt_tokens"] is None
    records = [json.loads(line) for line in RUN.splitlines()]
    del records[1]["message"]["usage"]  # only the first block of m1 lacks it
    got = parse_trace(_jsonl(*records)).main_calls()
    assert [c["prompt_tokens"] for c in got][:2] == [20010, 20415]


def test_usage_missing_without_a_message_id_is_one_call_and_an_empty_message_is_none():
    """#1278: a message with no id cannot merge; an assistant record with no message is no call."""
    raw = _jsonl({"type": "assistant", "message": {"content": []}},
                 {"type": "assistant", "message": {}}, {"type": "assistant"})
    (call,) = parse_trace(raw).calls
    assert call["prompt_tokens"] is None and call["output_tokens"] == 0


def test_a_call_whose_other_block_reports_only_zero_counts_is_still_counted():
    """#1278: a block with no usage keeps its call when the other block of the id reports only zeros."""
    raw = _jsonl(
        {"type": "assistant", "message": {"id": "m5", "content": [], "usage": {"output_tokens": 0}}},
        {"type": "assistant", "message": {"id": "m5", "content": [{"type": "text", "text": "ok"}]}},
    )
    (call,) = parse_trace(raw).calls
    assert call["prompt_tokens"] is None and "bare" not in call
    zeros_only = _jsonl({"type": "assistant", "message": {"id": "m5", "content": [], "usage": {"output_tokens": 0}}})
    assert parse_trace(zeros_only).calls == []  # every block reported usage: still no call yet


def test_bare_calls_are_placed_in_one_pass_and_keep_line_order(monkeypatch):
    """#1278: each bare call is not compared with every earlier call; order stays the trace's."""
    import dokimi.context.trace as trace_mod

    reads = [0]

    class Counted(dict):
        def __getitem__(self, key):
            reads[0] += key == "line"
            return super().__getitem__(key)

    real = trace_mod._call
    monkeypatch.setattr(trace_mod, "_call", lambda *a: Counted(real(*a)))
    n = 200
    records = []
    for i in range(n):
        records.append({"type": "assistant", "message": {"id": f"b{i}", "content": [{"type": "text", "text": "x"}]}})
        if i % 50 == 0:
            records.append({"type": "assistant", "message": {"id": f"u{i}", "content": [],
                                                               "usage": {"input_tokens": 10 + i}}})
    got = parse_trace(_jsonl(*records)).calls
    assert len(got) == n + 4
    assert [c["prompt_tokens"] for c in got if c["prompt_tokens"] is not None] == [10, 60, 110, 160]
    assert got[0]["prompt_tokens"] is None and got[1]["prompt_tokens"] == 10 and got[2]["prompt_tokens"] is None
    assert reads[0] < 10 * n


def test_calls_that_gain_usage_on_a_later_block_are_placed_in_one_pass(monkeypatch):
    """#1278: a bare block followed by a measured block of one id is not compared with every earlier call."""
    import dokimi.context.trace as trace_mod

    reads = [0]

    class Counted(dict):
        def __getitem__(self, key):
            reads[0] += key == "line"
            return super().__getitem__(key)

    real = trace_mod._call
    monkeypatch.setattr(trace_mod, "_call", lambda *a: Counted(real(*a)))
    n = 100
    records = []
    for i in range(n):
        records.append({"type": "assistant", "message": {"id": f"c{i}", "content": [{"type": "text", "text": "x"}]}})
        records.append({"type": "assistant", "message": {"id": f"c{i}", "content": [],
                                                           "usage": {"input_tokens": 10 + i}}})
    got = parse_trace(_jsonl(*records)).calls
    assert [c["prompt_tokens"] for c in got] == [10 + i for i in range(n)]
    assert reads[0] < 10 * n


def test_a_synthetic_reply_without_usage_is_not_a_model_call():
    """#1278: a reply Claude Code wrote itself (model "<synthetic>") is no model call, so it is not counted."""
    raw = _jsonl(
        {"type": "assistant", "message": {"id": "m1", "model": "claude-sonnet", "content": [],
                                          "usage": {"input_tokens": 10, "output_tokens": 1}}},
        {"type": "assistant", "message": {"id": "e1", "model": "<synthetic>",
                                          "content": [{"type": "text", "text": "API Error: request failed"}]}},
        {"type": "assistant", "message": {"model": "<synthetic>", "content": []}},
    )
    assert [c["prompt_tokens"] for c in parse_trace(raw).calls] == [10]


def test_compact_trace_keeps_paths_and_partial_evidence(tmp_path, capsys):
    good, bad, partial, empty = (tmp_path / name for name in ("a b", "missing", "partial", "empty"))
    good.write_text(RUN)
    partial.write_text(_drop_usage(RUN, "m2"))
    empty.write_text(_jsonl(INIT))
    single = _run_cli(["trace", "inspect", str(good), "--summary", "--json"], capsys)
    complete = json.loads(single.out)
    assert complete["status"] == "complete" and complete["reason"] is None
    paths = [str(p) for p in (good, bad, good, partial, empty)]
    with pytest.raises(SystemExit, match="1"):
        _run_cli(["trace", "inspect", *paths, "--summary", "--json"], capsys)
    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "partial"
    rows = doc["data"]
    assert [r["trace"] for r in rows] == paths
    assert rows[0] == rows[2] == dict(trace=paths[0], status="ok", main_calls=5, subagent_calls=1,
                                      peak_prompt_tokens=20815, total_prompt_tokens=85350, compactions=1)
    assert [r["status"] for r in rows] == ["ok", "invalid", "ok", "partial", "no_usage"]
    assert rows[3]["peak_prompt_tokens"] == 20815 and rows[3]["total_prompt_tokens"] is None
    assert rows[1]["main_calls"] is None and rows[4]["main_calls"] == 0


@pytest.mark.parametrize("flags", [[], ["--json", "--calls"], ["--json", "--window", "10"]])
def test_summary_flag_contract(flags, capsys):
    with pytest.raises(InputError, match="--summary requires"):
        _run_cli(["trace", "inspect", "missing", "--summary", *flags], capsys)


def test_compact_trace_with_a_lost_line_keeps_peak_only():
    row = parse_trace(RUN + "\n{broken").compact()
    assert row["status"] == "partial"
    assert row["peak_prompt_tokens"] == 20815
    assert row["total_prompt_tokens"] is None
