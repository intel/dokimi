# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A skill read through a pipe or a glob counts in ``skills_used`` (#2152): one table of command shapes, each with the reads
and glob operands the walker gives and whether ``skill_usage`` counts the skill on the events a Claude Code ``Bash`` call
of it makes (contract §4.1, the ``guidance_read`` row and ``skills_used``; docs/events-format.md, ``globbed``)."""

from __future__ import annotations

import json

import pytest

from dokimi.artifacts import schema_errors
from dokimi.repos.arms import skill_usage
from dokimi.repos.events import convert
from dokimi.repos.process_metrics import process_metrics
from dokimi.repos.shell_glob import glob_matches, glob_words, pattern, shell_glob_matches
from dokimi.repos.shell_walk import shell_walked
from dokimi.repos.transcript import Transcript

F = ".claude/skills/x/SKILL.md"
G = ".claude/skills/x/*"
WS = "/ws"
_HOOK = "PreToolUse:Bash hook error: refused"

# (command, the reads, the glob operands, whether skill x counts)
SHAPES = [
    (f"cat {F} | head -80", [F], [], True),
    (f"cat {F} | head", [F], [], True),
    (f"cat {F} | tail -n +1", [F], [], True),
    (f"head -n 100 {F} | cat", [F], [], True),
    (f"cat {F} | head -n 20 2>/dev/null", [F], [], True),
    (f"cat {F} |& head", [F], [], True),
    (f"ls; cat {F} | head -80; echo done", [F], [], True),  # the shape of the X078 run: other commands around it
    (f"time cat {F} | head", [F], [], True),
    (f"command cat {F} | head", [F], [], True),
    (f"if cat {F} | head; then :; fi", [F], [], True),
    ("cd .claude/skills/x && cat SKILL.md | head", [F], [], True),
    (f"POSIXLY_CORRECT=1 head {F} -n 0 | cat", [F], [], True),  # the options end at the file: -n 0 is no count
    (f"cat {G}", [], [G], True),
    ("cat .claude/skills/*/SKILL.md", [], [".claude/skills/*/SKILL.md"], True),
    ("cat .claude/skills/x/SKILL.m?", [], [".claude/skills/x/SKILL.m?"], True),
    ("cat .claude/skills/x/[S]KILL.md", [], [".claude/skills/x/[S]KILL.md"], True),
    ("cat .claude/skills/x/{SKILL,README}.md", [], [".claude/skills/x/{SKILL,README}.md"], True),
    ("cd .claude/skills/x && cat *", [], [G], True),
    ("cd .claude/skills/x && cat * | head", [], [G], True),
    (f"cat ./{G}", [], [G], True),
    (f"cat {G} | head -n 50", [], [G], True),
    (f"{{ cat {G}; }}", [], [G], True),
    (f"cat {G} 2>/dev/null", [], [G], True),
    ('cat ".claude/skills"/x/*', [], [G], True),  # a quoted part of a glob word is literal, its unquoted * is not
    ('cat .claude/skills/x/SKILL"?"*', [], [".claude/skills/x/SKILL[?]*"], False),  # a quoted ? is no glob
    ("cat .claude/skills/x/\\S*", [], [".claude/skills/x/S*"], True),  # an escaped letter, then a glob
    ("cat .claude/skills/x/\\**", [], [".claude/skills/x/[*]*"], False),  # an escaped * is literal
    ("cat .claude/skills/x/{SKILL,README}*", [], [".claude/skills/x/{SKILL,README}*"], True),
    ("cat .claude/skills/*?/SKILL.md", [], [".claude/skills/*?/SKILL.md"], True),
    ("cd .claude/skills/x && cat ../x/*", [], [".claude/skills/x/../x/*"], True),  # the .. is followed when the glob is matched
    ('cat ".claude/skills/x/{SKILL,README}"*', [], [".claude/skills/x/[{]SKILL,README[}]*"], False),  # a quoted brace is no brace
    ("cat .claude/skills/x/[^R]KILL.md", [], [".claude/skills/x/[^R]KILL.md"], True),  # Bash negates with ^ too
    ("cat .claude/skills/x/[^S]KILL.md", [], [".claude/skills/x/[^S]KILL.md"], False),
    (f"head -n 5 {F} | LC_ALL=C cat", [F], [], True),
    (f"cat {F} |", [], [], False),  # an empty stage passes nothing on
    (f"cat {F} | sed -n 1,80p", [], [], False),  # a sed stage is not read for what it prints
    (f"cat {F} | wc -l", [], [], False),
    (f"cat {F} | grep x", [], [], False),
    (f"cat {F} | cat -n", [], [], False),
    (f"cat() {{ :; }}; head -n 5 {F} | cat", [], [], False),  # the cat stage runs the function
    (f"cat {F} > /tmp/g", [], [], False),
    (f"cat {F} | tee /tmp/g > /dev/null", [], [], False),
    (f"cat {F} | head > /tmp/g", [], [], False),
    (f"cat {F} | head &", [], [], False),
    (f"! cat {F} | head", [], [], False),
    (f"cat --help {F} | head", [], [], False),
    (f"head {F} -n 0 | cat", [], [], False),
    (f"cat() {{ :; }}; cat {F} | head", [], [], False),
    (f"{{ cat {F}; }} | head", [], [], False),  # a group's output piped on is not followed
    (f"cat {G} | wc -l", [], [], False),
    (f"cat {G} > /tmp/g", [], [], False),
    (f"cat {G} | head &", [], [], False),
    (f"! cat {G}", [], [], False),
    (f"cat() {{ :; }}; cat {G}", [], [], False),
    ("cd $D && cat *", [], [], False),  # the directory is not known
    ("cat .claude/skills/y/*", [], [".claude/skills/y/*"], False),  # only x is installed
    ("cat .claude/skills/x/*.txt", [], [".claude/skills/x/*.txt"], False),
    ("cat */skills/x/SKILL.md", [], ["*/skills/x/SKILL.md"], False),  # a * matches no leading .
    ("cat .claude/skills/*", [], [".claude/skills/*"], False),  # a * matches no /
    (f"cat '{G}'", [G], [], False),  # quoted: a file named *, read as it is today
    ("cat .claude/skills/x/*.{1..3}", [], [], False),  # a range brace: its words are not known
    ("cat .claude/skills/{x,{y,z}}/SKILL.md", [], [".claude/skills/{x,{y,z}}/SKILL.md"], True),  # the outer brace has a comma of its own
    ("cat .claude/skills/{y,{x,z}}/SKILL.md", [], [".claude/skills/{y,{x,z}}/SKILL.md"], True),
    ("cat .claude/skills/{x,{1..3}}/SKILL.md", [], [], False),  # a range brace inside: its words are not known
    ("cat .claude/skills/{{x,y}}/SKILL.md", [], [".claude/skills/[{]{x,y}[}]/SKILL.md"], False),  # no comma of its own: ``{x}``, ``{y}``
    ("cat .claude/skills/{x,{y,z}/SKILL.md", [], [".claude/skills/[{]x,{y,z}/SKILL.md"], False),  # the outer brace is unclosed: literal
    (f"echo {G}", [], [], False),
    (f"grep -l x {G}", [], [], False),
    ('cat .claude/skills/x/[S"?"]KILL.md', [], [".claude/skills/x/[S?]KILL.md"], True),  # a quoted ? is a member of the class
    ('cat .claude/skills/x/[R"?"]KILL.md', [], [".claude/skills/x/[R?]KILL.md"], False),
    ('cat .claude/skills/x/[A"-"Z]KILL.md', [], [".claude/skills/x/[AZ-]KILL.md"], False),  # a quoted - is a member, no range A-Z
    ("cat .claude/skills/x/[A\\-Z]KILL.md", [], [".claude/skills/x/[AZ-]KILL.md"], False),  # an escaped one too
    ("cat .claude/skills/x/[A-Z]KILL.md", [], [".claude/skills/x/[A-Z]KILL.md"], True),
    ('cat .claude/skills/x/[S"]"]KILL.md', [], [".claude/skills/x/[]S]KILL.md"], True),  # a quoted ] does not close the class
    ('cat .claude/skills/x/["!"S]KILL.md', [], [".claude/skills/x/[S!]KILL.md"], True),  # a quoted ! negates nothing
    ('cat .claude/skills/x/["^"]KILL.md', [], [".claude/skills/x/^KILL.md"], False),
    ("cat .claude/skills/x/[[:upper:]]KILL.md", [], [".claude/skills/x/[[:upper:]]KILL.md"], True),  # a POSIX class
    ("cat .claude/skills/x/[[:lower:]]KILL.md", [], [".claude/skills/x/[[:lower:]]KILL.md"], False),
    ("cat .claude/skills/x/[![:lower:]]KILL.md", [], [".claude/skills/x/[![:lower:]]KILL.md"], True),
    ("cat .claude/skills/x/[[:digit:]x]KILL.md", [], [".claude/skills/x/[[:digit:]x]KILL.md"], False),
    (f"cat {F} .claude/skills/y/* | cat", [F], [".claude/skills/y/*"], True),  # a literal operand beside a glob is a read
    (f"cat .claude/skills/y/* {F} | cat", [F], [".claude/skills/y/*"], True),
    (f"cat {F} .claude/skills/y/*", [F], [".claude/skills/y/*"], True),
]


def _line(rec: dict) -> str:
    return json.dumps(rec)


def _claude(*calls: tuple[str, str]) -> list[dict]:
    """The events of a Claude Code trace whose Bash calls are ``(command, result)``: ``ok``, ``error`` or ``denied`` (by a hook)."""
    lines = [{"type": "system", "subtype": "init", "timestamp": "2026-01-01T00:00:00Z"}]
    for n, (command, result) in enumerate(calls):
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"c{n}", "name": "Bash", "input": {"command": command}}]}})
        lines.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"c{n}", "is_error": result != "ok",
                                                               "content": _HOOK if result == "denied" else "text"}]}})
    return convert("claude-stream-json", "\n".join(map(_line, lines)), WS).events


def _used(events: list[dict], installed: tuple[str, ...] = ("x",), expected: str | None = None) -> dict:
    return skill_usage(events, list(installed), expected)


@pytest.mark.parametrize(("command", "reads", "globbed", "used"), SHAPES)
def test_each_shape_gives_its_reads_and_glob_operands(command, reads, globbed, used):
    walked = shell_walked(command)
    assert (walked.reads, walked.globbed) == (reads, globbed)


@pytest.mark.parametrize(("command", "reads", "globbed", "used"), SHAPES)
def test_each_shape_counts_the_skill_when_it_shows_its_skill_md(command, reads, globbed, used):
    events = _claude((command, "ok"))
    assert [e["path"] for e in events if e["kind"] == "read"] == reads
    assert [e.get("globbed", []) for e in events if e["kind"] == "command"] == [globbed]
    assert _used(events)["skills_used"] == (["x"] if used else [])
    assert _used(events)["skill_invoked"] is used


def test_a_failed_call_of_a_one_file_read_shows_no_skill():
    assert _used(_claude((f"cat {F}", "error")))["skills_used"] == []


@pytest.mark.parametrize("command", [f"cat {G}", "cd .claude/skills/x && cat *", f"set -o pipefail; cat {G} | head -80"])
def test_a_failed_claude_code_call_keeps_its_glob_as_cat_exits_1_on_a_subfolder(command):
    events = _claude((command, "error"))
    assert [e.get("globbed") for e in events if e["kind"] == "command"] == [[G]]
    assert _used(events)["skills_used"] == ["x"]


@pytest.mark.parametrize("command", [f"cat {F}", f"cat {F} | head -80", f"cat {G}", f"head -n 100 {F} | cat"])
def test_a_refused_call_shows_no_skill(command):
    events = _claude((command, "denied"))
    assert _used(events)["skills_used"] == []
    assert not any("globbed" in e for e in events)


def test_a_piped_read_stays_on_a_claude_code_error_whose_exit_is_not_known():
    # under pipefail the pipeline's exit may be cat's 141, stopped by head after it showed its lines
    events = _claude((f"cat {F} | head -80", "error"))
    assert [e.get("path") for e in events if e["kind"] == "read"] == [F]
    assert _used(events)["skills_used"] == ["x"]


def test_a_globbed_pipe_into_head_stays_on_a_claude_code_error_whose_exit_is_not_known():
    events = _claude((f"cat {G} | head -80", "error"))
    assert [e.get("globbed") for e in events if e["kind"] == "command"] == [[G]]
    assert _used(events)["skills_used"] == ["x"]


def _codex_trace(command: str, rc: int) -> Transcript:
    started = {"type": "item.started", "item": {"id": "1", "type": "command_execution", "command": command}}
    done = {"type": "item.completed", "item": {"id": "1", "type": "command_execution", "command": command,
                                               "aggregated_output": "x", "exit_code": rc}}
    return convert("codex-json", "\n".join(map(_line, [started, done])), WS)


def _codex(command: str, rc: int) -> list[dict]:
    return _codex_trace(command, rc).events


@pytest.mark.parametrize(("command", "rc", "reads"), [
    (f"cat {F} | head -80", 0, [F]),  # also a missing file, whose cat fails: head's exit is the pipeline's
    (f"cat {F} | head -80", 141, [F]),  # pipefail: cat stopped by the closed pipe
    (f"cat {F} | head -80", 1, []),  # pipefail: cat failed
    (f"cat {F}", 141, []),
])
def test_a_piped_read_fails_only_on_a_known_exit_of_1(command, rc, reads):
    assert [e["path"] for e in _codex(command, rc) if e["kind"] == "read"] == reads


@pytest.mark.parametrize(("command", "rc", "used"), [
    (f"cat {G} | head -80", 0, ["x"]),
    (f"cat {G} | head -80", 141, ["x"]),  # pipefail: cat stopped by the closed pipe after it showed the skill
    (f"cat {G} | head -80", 1, ["x"]),  # pipefail: cat showed the skill and exited 1 on a subfolder
    (f"cat {G} | head -80", 2, ["x"]),
    (f"cat {G}", 1, ["x"]),  # cat prints SKILL.md, then "Is a directory"
    (f"head -n 100 {G}", 1, ["x"]),
    (f"cat {G}; make test", 2, ["x"]),  # the exit is make's, after cat showed the files
    (f"ls; cat {G}", 2, ["x"]),  # a part before that is no cd: its exit may be the one
    (f"cat {G}", 141, []),
    (f"cat {G}", 2, []),
    ("cd .claude/skills/x && cat *", 2, []),
    (f"sed -n 1,5p {G}", 4, []),  # sed stops at a subfolder
])
def test_a_globbed_command_keeps_its_glob_unless_its_exit_says_no_file_was_shown(command, rc, used):
    events = _codex(command, rc)
    assert [e.get("globbed") for e in events if e["kind"] == "command"] == [[G] if used else None]
    assert _used(events)["skills_used"] == used


@pytest.mark.parametrize("command", ["", "}"])
def test_a_failed_command_with_no_part_is_read_whole(command):
    # no part sets the pipeline flag the failed-read rule reads: the walk starts with it unset
    trace = _codex_trace(command, 1)
    assert (trace.dropped_lines, [e["kind"] for e in trace.events]) == (0, ["command"])


def test_a_codex_command_carries_its_glob_operands():
    assert [e.get("globbed") for e in _codex("cd .claude/skills/x && cat * | head", 0)] == [[G]]


def test_a_copilot_bash_call_carries_its_glob_operands_and_a_piped_read_survives_an_inferred_failure():
    lines = [{"type": "tool.execution_start", "data": {"toolName": "bash", "toolCallId": call, "arguments": {"command": command}}}
             for call, command in (("a", f"cat {F} | head"), ("b", f"cat {G}"))]
    lines += [{"type": "tool.execution_complete", "data": {"toolCallId": "a", "success": False}},  # no exit code: rc_from success
              {"type": "tool.execution_complete", "data": {"toolCallId": "b", "success": True}}]
    events = convert("copilot-json", "\n".join(map(_line, lines)), WS).events
    assert [(e["kind"], e.get("path"), e.get("globbed")) for e in events] == [
        ("read", F, None), ("command", None, None), ("command", None, [G])]


@pytest.mark.parametrize(("command", "success", "code", "globbed"), [
    (f"cat {G} | head", False, None, [G]),
    (f"cat {G} | head", False, 141, [G]),
    (f"cat {G}", False, None, [G]),  # only the success flag: read as exit 1
    (f"cat {G}", False, 1, [G]),
    (f"cat {G}", False, 2, None),
])
def test_a_copilot_globbed_command_keeps_its_glob_on_an_inferred_failure_or_exit_1(command, success, code, globbed):
    lines = [{"type": "tool.execution_start", "data": {"toolName": "bash", "toolCallId": "a", "arguments": {"command": command}}},
             {"type": "tool.execution_complete", "data": {"toolCallId": "a", "success": success,
                                                          **({"shellExecution": {"exitCode": code}} if code else {})}}]
    events = convert("copilot-json", "\n".join(map(_line, lines)), WS).events
    assert [e.get("globbed") for e in events if e["kind"] == "command"] == [globbed]


def test_a_relative_glob_after_an_earlier_call_moved_the_shell_is_dropped_and_an_absolute_one_kept():
    events = _claude(("cd sub", "ok"), (f"cat {G}", "ok"), (f"cat {WS}/{G}", "ok"))
    assert [e.get("globbed") for e in events if e["kind"] == "command"] == [None, None, [G]]
    assert _used(events)["skills_used"] == ["x"]


def test_a_glob_of_several_skills_uses_them_in_path_order():
    got = _used(_claude(("cat .claude/skills/*/SKILL.md", "ok")), installed=("y", "x", "z"), expected="x")
    assert got["skills_used"] == ["x", "y", "z"]
    assert got["skill_selected_correct"] is True


def test_the_operands_of_one_command_give_their_skills_in_the_command_order():
    got = _used(_claude((f"cat .claude/skills/y/* {G}", "ok")), installed=("x", "y"), expected="y")
    assert got["skills_used"] == ["y", "x"]
    assert got["skill_selected_correct"] is True


def test_the_alternatives_of_a_brace_give_their_skills_in_the_order_written():
    got = _used(_claude(("cat .claude/skills/{y,x}/SKILL.md", "ok")), installed=("x", "y"), expected="y")
    assert got["skills_used"] == ["y", "x"]
    assert got["skill_selected_correct"] is True


def test_the_matches_of_one_alternative_are_listed_by_name_and_the_alternatives_in_order():
    got = _used(_claude(("cat .claude/skills/{z,[ab]}/SKILL.md", "ok")), installed=("b", "z", "a"))
    assert got["skills_used"] == ["z", "a", "b"]


def test_a_brace_inside_a_brace_names_its_skills_in_order_with_the_whole_path_to_attribution():
    got = _used(_claude(("cat .claude/skills/{z,{y,x}}/SKILL.md", "ok")), installed=("x", "y", "z"), expected="z")
    assert got["skills_used"] == ["z", "y", "x"]
    assert got["skill_selected_correct"] is True


def test_a_brace_of_more_alternatives_than_a_path_is_read_with_still_names_each_skill():
    names = [chr(ord("a") + n) for n in range(17)]
    got = _used(_claude((f"cat .claude/skills/{{{','.join(names)}}}/SKILL.md", "ok")), installed=tuple(reversed(names)))
    assert got["skills_used"] == names


def test_a_brace_of_the_cap_of_alternatives_is_expanded_and_one_over_it_is_literal():
    def brace(n: int) -> str:
        return "x/{" + ",".join(f"a{i}" for i in range(n)) + "}"

    assert shell_glob_matches(brace(256), "x/a255")
    assert not shell_glob_matches(brace(257), "x/a256")


def test_a_command_with_a_glob_and_an_unclosed_quote_has_no_glob_words():
    assert glob_words("cat x/* 'unclosed") is None
    assert glob_words("cat x/*") == ["cat", "x/\ue000"]


def test_a_brace_with_a_space_is_no_comma_brace():
    assert glob_words("cat x/{a, b}") is None
    assert glob_words("cat x/{a,b}") == ["cat", "x/\ue003a\ue004b\ue005"]


Y_GLOB, X_READ = ".claude/skills/y/*", ".claude/skills/x/SKILL.md"
MIXED = [(f"cat {Y_GLOB}; cat {X_READ}", ["y", "x"]), (f"cat {X_READ}; cat {Y_GLOB}", ["x", "y"]),
         (f"cat {X_READ} && cat {Y_GLOB}", ["x", "y"]), (f"cat {Y_GLOB} && cat {X_READ}", ["y", "x"]),
         (f"cat {X_READ} {Y_GLOB} | cat", ["x", "y"]), (f"cat {Y_GLOB} {X_READ} | cat", ["y", "x"]),
         (f"cat {X_READ} {Y_GLOB}", ["x", "y"]), (f"cat {Y_GLOB} {X_READ}", ["y", "x"])]


def _kinds(events: list[dict]) -> list[str]:
    return [e["kind"] if e["kind"] != "command" else "glob" if "globbed" in e else "command" for e in events]


@pytest.mark.parametrize(("command", "order"), MIXED)
def test_a_glob_and_a_read_of_one_command_are_used_in_the_order_the_command_names_them(command, order):
    events = _claude((command, "ok"))
    assert _used(events, installed=("x", "y"), expected=order[0])["skills_used"] == order
    assert _used(events, installed=("x", "y"), expected=order[0])["skill_selected_correct"] is True


@pytest.mark.parametrize(("command", "order"), MIXED)
def test_a_glob_and_a_read_keep_their_order_in_a_codex_command_started_or_not(command, order):
    started = _codex_trace(command, 0).events
    unstarted = convert("codex-json", _line({"type": "item.completed", "item": {
        "id": "1", "type": "command_execution", "command": command, "aggregated_output": "x", "exit_code": 0}}), WS).events
    for events in (started, unstarted):
        assert _used(events, installed=("x", "y"))["skills_used"] == order


@pytest.mark.parametrize(("command", "order"), MIXED)
def test_a_glob_and_a_read_keep_their_order_in_a_copilot_bash_call(command, order):
    lines = [{"type": "tool.execution_start", "data": {"toolName": "bash", "toolCallId": "a", "arguments": {"command": command}}},
             {"type": "tool.execution_complete", "data": {"toolCallId": "a", "success": True}}]
    events = convert("copilot-json", "\n".join(map(_line, lines)), WS).events
    assert _used(events, installed=("x", "y"))["skills_used"] == order


def test_the_command_event_stands_between_the_reads_before_and_after_its_first_glob():
    events = _claude((f"cat {X_READ}; cat {Y_GLOB}; cat .claude/skills/z/SKILL.md", "ok"))
    assert _kinds(events) == ["read", "glob", "read"]
    assert shell_walked(f"cat {X_READ}; cat {Y_GLOB}; cat a").glob_at == 1
    assert shell_walked("cat a b").glob_at == 2
    assert shell_walked(f"cat {Y_GLOB}").glob_at == 0


def test_a_search_before_the_first_glob_is_not_counted_among_the_reads_before_it():
    assert shell_walked(f"grep x AGENTS.md; cat {X_READ}; cat {Y_GLOB}").glob_at == 1


def test_a_literal_brace_of_a_glob_word_is_no_brace_expansion():
    glob = ".claude/skills/x/[{]SKILL,README[}]*"
    assert not shell_glob_matches(glob, F)
    assert shell_glob_matches(glob, ".claude/skills/x/{SKILL,README}.md")
    assert shell_glob_matches(".claude/skills/x/{SKILL,README}*", F)


@pytest.mark.parametrize(("word", "matches", "misses"), [
    ('[A"-"Z]KILL.md', ["AKILL.md", "-KILL.md"], ["SKILL.md"]),  # Bash prints only AKILL.md and -KILL.md of the three
    ('["a-z"]KILL.md', ["aKILL.md", "-KILL.md"], ["SKILL.md", "bKILL.md"]),
    ('[!"-"]KILL.md', ["SKILL.md"], ["-KILL.md"]),
    ('["-"]KILL.md', ["-KILL.md"], ["SKILL.md"]),
    ('[A"-^"]KILL.md', ["AKILL.md", "-KILL.md", "^KILL.md"], ["SKILL.md"]),  # the quoted - is no range up to ^
    ('["^-"]KILL.md', ["^KILL.md", "-KILL.md"], ["SKILL.md"]),
    ('["!-"]KILL.md', ["!KILL.md", "-KILL.md"], ["SKILL.md"]),  # a ! first would negate the class
    ('[S"]"]KILL.md', ["SKILL.md", "]KILL.md"], ["AKILL.md"]),
    ('["!"S]KILL.md', ["SKILL.md", "!KILL.md"], ["AKILL.md"]),
    ("[[:upper:]]KILL.md", ["SKILL.md", "AKILL.md"], ["sKILL.md", "1KILL.md"]),
    ("[[:lower:][:digit:]]KILL.md", ["sKILL.md", "1KILL.md"], ["SKILL.md"]),
    ("[[:punct:]]KILL.md", ["-KILL.md", "!KILL.md", "]KILL.md", "[KILL.md", "~KILL.md"], ["SKILL.md", "1KILL.md", " KILL.md"]),
    ("[[:alnum:]]KILL.md", ["SKILL.md", "1KILL.md"], ["-KILL.md"]),
    ("[[:space:]]KILL.md", [" KILL.md"], ["SKILL.md"]),
    ("[[:print:]]KILL.md", ["SKILL.md", " KILL.md"], ["\tKILL.md"]),
    ("[[:graph:]]KILL.md", ["SKILL.md", "!KILL.md"], [" KILL.md"]),
    ("[[:xdigit:]]KILL.md", ["AKILL.md", "fKILL.md", "1KILL.md"], ["SKILL.md"]),
    ("[[:blank:]]KILL.md", ["\tKILL.md"], ["SKILL.md"]),
    ("[[:cntrl:]]KILL.md", ["\tKILL.md"], ["SKILL.md"]),
    ("[[:alpha:]]KILL.md", ["SKILL.md", "sKILL.md"], ["1KILL.md"]),
])
def test_a_bracket_class_matches_the_names_bash_lists(word, matches, misses):
    got = pattern(glob_words(f"cat {word}")[1])
    assert [n for n in (*matches, *misses) if glob_matches(got, n)] == matches


@pytest.mark.parametrize(("command", "unknown"), [
    ("cd $D && cat a.md *", 1),  # a literal operand beside a glob, at a directory not known, is an unknown read
    ("cd $D && cat a.md b.md *", 2),
    ("cd $D && cat *", 0),  # the glob alone is dropped and not counted: unknown counts reads
    ("cat a.md *", 0),
])
def test_a_literal_operand_beside_a_glob_at_an_unknown_directory_counts_as_an_unknown_read(command, unknown):
    assert shell_walked(command).unknown == unknown


def test_a_dotdot_of_the_literal_directories_follows_the_workspace_links():
    links = {".claude/skills/link/../x": "elsewhere/x"}  # ``link`` is a link to a directory elsewhere
    assert shell_glob_matches(".claude/skills/x/../x/*", F)
    assert shell_glob_matches(".claude/skills/link/../x/*", F)
    assert not shell_glob_matches(".claude/skills/link/../x/*", F, links.get)
    assert not shell_glob_matches(".claude/skills/*/../x/*", F)  # past a glob part the .. is kept
    assert not shell_glob_matches("../skills/x/*", F)


def test_a_piped_read_is_guidance_read_and_a_glob_is_not():
    events = _claude(("cat AGENTS.md | head -80", "ok"), ("cat */AGENTS.md", "ok"))
    got = process_metrics(events, lambda p: p.endswith("AGENTS.md"))
    assert got["guidance_read"] == ["AGENTS.md"]
    assert got["tool_calls"] == 3  # the piped read's read event, and two commands: the glob adds no read


@pytest.mark.parametrize(("command", "confirmed"), [
    (f"cat {F}", {F}),
    (f"cat {F} .claude/skills/y/*", {F}),  # one command, its read split off before the glob
    (f"cat {F} | head -80", set()),  # its exit is head's, so the read is not confirmed for strict scoring
])
def test_only_a_standalone_command_confirms_its_reads_for_strict_scoring(command, confirmed):
    item = {"id": "1", "type": "command_execution", "command": command, "aggregated_output": "x", "exit_code": 0}
    unstarted = convert("codex-json", _line({"type": "item.completed", "item": item}), WS)
    for got in (unstarted, _codex_trace(command, 0)):
        assert got.completed_read_paths == confirmed
        assert got.reads() == {F}


@pytest.mark.parametrize(("command", "searched"), [
    ("grep warn AGENTS.md | cat", ["AGENTS.md"]),  # a bare cat passes every line on
    ("grep warn AGENTS.md | head -n 5 | cat", ["AGENTS.md"]),
    ("grep warn AGENTS.md | cat -n", []),
    ("grep warn AGENTS.md | cat other.md", []),
    ("cat() { :; }; grep warn AGENTS.md | cat", []),
])
def test_a_search_piped_into_a_bare_cat_is_a_search(command, searched):
    assert shell_walked(command).searched == searched


def test_the_event_schema_admits_globbed_as_a_list_of_paths():
    event = {"v": 2, "kind": "command", "t": None, "text": f"cat {G}", "rc": 0}
    assert schema_errors("repo_event.v2", {**event, "globbed": [G]}) == []
    assert schema_errors("repo_event.v2", {**event, "globbed": G}) != []
