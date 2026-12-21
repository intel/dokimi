# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1621 (step 2): a file that parses but holds a wrong value does not crash the command.

The bad-path contract (``tests/test_cli_fault_contract.py``) gives every path parameter a bad path and a
bad file. This test gives the parameters whose good value is a JSON object a file that parses and is wrong
in one place: each top-level key removed, set to ``null``, or given another JSON type. A variant can be a
valid file, so the rule is narrower than the contract's. ``docs/quickstart.md`` ("Exit codes") says a
malformed input is exit 2 and a crash is exit 5; a case therefore fails on a traceback or exit 5, on a model
call before a refusal, on something left behind after one, or on a connection to a remote host. Exit 0, and
any refusal that makes no call and leaves nothing, pass. A case the command answers as it answers the good
value never read the file: it is skipped and counted, never passed.

The cases that fail today are rows of ``tests/data/cli_wrong_shape_baseline.txt`` (the allowlist's format:
``command | parameter | variant | cause``). A row is deleted when the command is fixed, and a new failing case
is a new row only with a reviewer's say: ``BASELINE_ROWS`` pins the count. The sweep (one level down, one
deeply nested value) is off unless ``DOKIMI_WRONG_SHAPE_SWEEP=1`` is set; see ``CONTRIBUTING.md``.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import socket
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tests import cli_faults as faults
from tests.cli_faults import Case, Param, Result

BASELINE = Path(__file__).parent / "data" / "cli_wrong_shape_baseline.txt"
BASELINE_ROWS = 2
MIN_KEYED_PARAMS = 69  # parameters whose good value is a JSON object with keys to vary
MIN_REACHED_PARAMS = 67  # of those, parameters where a variant was read (68 with the ragas extra installed)
SWEEP_ENV = "DOKIMI_WRONG_SHAPE_SWEEP"
DEEP = 100_000
_MARK = "\0deep\0"
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}

# A parameter whose good value already opens a connection: its variants may connect to the hosts the good run does.
GOOD_RUN_CONNECTS: dict[tuple[str, str], str] = {
    ("eval score ragas", "--answers"): "read in ragas 0.4.4's source, not run: track() posts usage analytics unless RAGAS_DO_NOT_TRACK is set",
}

PARAMS = faults.path_params()
BASE = faults.load_allowlist(BASELINE)


# ---- The variants of a good file -------------------------------------------------------------------


class Variant(NamedTuple):
    kind: str  # drop | null | type | deep
    label: str
    data: bytes


def swap(value: Any) -> Any:
    """Another JSON type for ``value``; ``None`` (no case) for a value that is ``null``."""
    if isinstance(value, bool):
        return "yes"
    if isinstance(value, dict):
        return []
    if isinstance(value, list):
        return {}
    if isinstance(value, str):
        return 42
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _keyed(doc: Any) -> tuple[dict[str, Any], list[int]]:
    """The object that gets the variants and the index path to it: a non-empty object, or the first
    element of a non-empty list of objects. ``({}, [])`` when ``doc`` has no keys to vary."""
    if isinstance(doc, dict) and doc:
        return doc, []
    if isinstance(doc, list) and doc and isinstance(doc[0], dict) and doc[0]:
        return doc[0], [0]
    return {}, []


def _at(doc: Any, path: list[Any]) -> Any:
    for step in path:
        doc = doc[step]
    return doc


def _edited(doc: Any, path: list[Any], *, new: Any = None, delete: bool = False) -> Any:
    edited = copy.deepcopy(doc)
    holder = _at(edited, path[:-1])
    if delete:
        del holder[path[-1]]
    else:
        holder[path[-1]] = new
    return edited


def _three(doc: Any, path: list[Any], obj: dict[str, Any], keys: list[str]) -> list[Variant]:
    """Each key of ``obj`` (at ``path`` in ``doc``) removed, set to ``null`` and given another type."""
    out: list[Variant] = []
    for key, value in obj.items():
        where, name = [*path, key], ".".join([*keys, key])
        out.append(Variant("drop", f"drop {name}", json.dumps(_edited(doc, where, delete=True)).encode()))
        if value is not None:
            out.append(Variant("null", f"null {name}", json.dumps(_edited(doc, where)).encode()))
        other = swap(value)
        if other is not None:
            label = f"{type(value).__name__}->{type(other).__name__} {name}"
            out.append(Variant("type", label, json.dumps(_edited(doc, where, new=other)).encode()))
    return out


def _below(doc: Any, prefix: list[int], top: dict[str, Any]) -> list[Variant]:
    """The three changes one level down: in an object value, or the first element of a list of objects."""
    out: list[Variant] = []
    for key, value in top.items():
        if isinstance(value, dict) and value:
            out += _three(doc, [*prefix, key], value, [key])
        elif isinstance(value, list) and value and isinstance(value[0], dict) and value[0]:
            out += _three(doc, [*prefix, key, 0], value[0], [key])
    return out


def _deep(doc: Any, prefix: list[int], top: dict[str, Any]) -> Variant:
    """The first key's value replaced by ``DEEP`` nested lists, spliced as text (``json.dumps`` would hit
    the recursion limit itself)."""
    key = next(iter(top))
    text = json.dumps(_edited(doc, [*prefix, key], new=_MARK))
    return Variant("deep", f"deep {key}", text.replace(json.dumps(_MARK), "[" * DEEP + "]" * DEEP).encode())


def variants(doc: Any, *, sweep: bool = False) -> list[Variant]:
    """The wrong-shape files of ``doc``: the top level always; with ``sweep``, one level down and one deep value."""
    top, prefix = _keyed(doc)
    if not top:
        return []
    out = _three(doc, prefix, top, [])
    if sweep:
        out += [*_below(doc, prefix, top), _deep(doc, prefix, top)]
    return out


def good_doc(param: Param) -> Any:
    """The JSON the harness gives ``param`` as a good file, or ``None`` when it is not JSON."""
    try:
        return json.loads(faults.GOOD_CONTENT.get((param.command, param.name), "{}"))
    except ValueError:
        return None


def keyed_params() -> dict[str, list[Param]]:
    """Command -> its file readers whose good value has keys to vary."""
    found: dict[str, list[Param]] = {}
    for command, params in PARAMS.items():
        for param in params:
            if param.role == "file-reader" and _keyed(good_doc(param))[0]:
                found.setdefault(command, []).append(param)
    return found


KEYED = keyed_params()


# ---- The rule --------------------------------------------------------------------------------------


def judge(result: Result, good: Result, connections: list[str] | None = None) -> str | None:
    """What broke ``docs/quickstart.md`` ("Exit codes") for one variant, "" when it held, ``None`` when not reached.

    A traceback or exit 5 is a crash. Exit 0 is an accepted file. A refusal (any other code) makes no model
    call and leaves nothing behind. A connection to a remote host fails any variant.
    """
    if connections:
        return f"opens a connection to {connections[0]}"
    if not faults.reached(result, good):
        # Same answer as the good value: no verdict on the file, but a refusal's calls and leftovers beyond the good run's still fail
        refused = result.code not in (0, 5)
        return (_side_effect(result, good, calls=good.calls) or None) if refused else None
    if "Traceback (most recent call last)" in result.err or result.code == 5:
        last = [ln for ln in result.err.strip().splitlines() if ln.strip()]
        return f"exit {result.code} with a traceback ({last[-1][:90] if last else 'no message'})"
    if result.code == 0:
        return ""
    return _side_effect(result, good)


def _name(result: Result) -> str:
    """The first part of the input's path (``good`` of ``good/manifest``, ``bad``): what names it in a leftover."""
    return next((part for part in result.path.replace("\\", "/").split("/") if part), "")


def _side_effect(result: Result, good: Result, *, calls: int = 0) -> str:
    """A refusal's model call beyond ``calls`` or leftover the good run did not leave too, else ``""``.

    A leftover the good run left under its own input's name counts as the good run's when this run's
    input name stands in for it (``build-context/good`` and ``build-context/bad``).
    """
    if result.calls > calls:
        return "a model call before the refusal"
    already, mine, theirs = set(good.left), _name(result), _name(good)
    new = [path for path in result.left
           if path not in already and "/".join(theirs if part == mine else part for part in path.split("/")) not in already]
    if new:
        return f"exit {result.code} but leaves {new[0]} behind"
    return ""


def _remote(host: object) -> bool:
    return isinstance(host, str) and host not in _LOOPBACK and not host.startswith("/")


@contextmanager
def _watch_connections() -> Iterator[list[str]]:
    """Record, and refuse, every connection and name lookup to a host that is not this machine."""
    seen: list[str] = []
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def connect(self: socket.socket, address: Any, *args: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if _remote(host):
            seen.append(f"{host}")
            raise OSError(f"connection to {host} refused by the test")
        return real_connect(self, address, *args)

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if _remote(host):
            seen.append(f"{host}")
            raise socket.gaierror(f"lookup of {host} refused by the test")
        return real_lookup(host, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", connect)
        patch.setattr(socket, "getaddrinfo", lookup)
        yield seen


# ---- Running the variants --------------------------------------------------------------------------


@dataclass
class Survey:
    """What the variants of one command gave."""

    failures: dict[str, str] = field(default_factory=dict)  # "command | parameter | variant" -> what broke
    cases: int = 0
    skipped: int = 0  # cases the command answered as it answers the good value: not reached, never passed
    reached: set[str] = field(default_factory=set)
    good_connections: dict[str, str] = field(default_factory=dict)


def _run_variant(param: Param, good: Result, variant: Variant, good_hosts: list[str]) -> str | None:
    """One variant, run as the contract runs a content fault; the good run's hosts are excused, any other fails."""
    with pytest.MonkeyPatch.context() as patch, _watch_connections() as seen:
        patch.setitem(faults._CONTENT, "shape", (variant.data, False))
        result = faults.run(param.command, Case(param, "shape", True))
    return judge(result, good, [host for host in seen if host not in good_hosts])


def _survey_param(param: Param, sweep: bool, survey: Survey) -> None:
    with _watch_connections() as seen:
        good = faults.run(param.command, None, param)
    key = f"{param.command} | {param.name}"
    if seen:
        survey.good_connections[key] = seen[0]
    for variant in variants(good_doc(param), sweep=sweep):
        verdict = _run_variant(param, good, variant, list(seen))
        survey.cases += 1
        if verdict is None:
            survey.skipped += 1
            continue
        survey.reached.add(key)
        if verdict:
            survey.failures[f"{key} | {variant.label}"] = verdict


@cache
def survey(command: str, sweep: bool) -> Survey:
    """Run every variant of every keyed parameter of ``command``; cached, so the pins reuse the runs."""
    found = Survey()
    for param in KEYED.get(command, []):
        _survey_param(param, sweep, found)
    return found


def compare(command: str, found: Survey, base: list[tuple[str, str, str, str, str]], sweep: bool) -> list[str]:
    """The failures of ``command`` that the baseline rows do not list, and the rows that no longer fail."""
    rows = {f"{c} | {n} | {f}" for c, n, f, _reason, gate in base if c == command and gate == "on"}
    problems = [f"{key}: {why}" for key, why in found.failures.items() if key not in rows]
    if not sweep:  # a sweep case is not a row of the baseline, which lists the top level
        problems += [f"{key}: the case passes now, delete its row in tests/data/cli_wrong_shape_baseline.txt"
                     for key in sorted(rows - found.failures.keys())]
    return problems


def _problems(command: str, sweep: bool) -> list[str]:
    return compare(command, survey(command, sweep), BASE, sweep)


@pytest.mark.parametrize("command", sorted(KEYED))
def test_a_file_that_parses_and_is_wrong_in_one_key_does_not_crash_the_command(command):
    """#1621: no traceback, no model call before a refusal, nothing left behind, no remote connection."""
    problems = _problems(command, False)
    assert not problems, "\n" + "\n".join(problems)


@pytest.mark.skipif(os.environ.get(SWEEP_ENV) != "1", reason=f"the sweep runs with {SWEEP_ENV}=1")
@pytest.mark.parametrize("command", sorted(KEYED))
def test_the_sweep_one_level_down_and_one_deep_value_do_not_crash_the_command(command):
    """#1621: the same rule for the keys one level down and a value nested 100,000 lists deep."""
    problems = _problems(command, True)
    assert not problems, "\n" + "\n".join(problems)


def test_the_gate_keeps_its_reach():
    """#1621: parameters with a keyed good value and with a reached variant only grow (#2021 adds good values)."""
    keyed = {f"{c} | {p.name}" for c, ps in KEYED.items() for p in ps}
    reached = set().union(*(survey(c, False).reached for c in KEYED))
    skipped, cases = (sum(getattr(survey(c, False), n) for c in KEYED) for n in ("skipped", "cases"))
    assert len(keyed) >= MIN_KEYED_PARAMS, f"{len(keyed)} parameters have a keyed good value; the gate had {MIN_KEYED_PARAMS}"
    assert len(reached) >= MIN_REACHED_PARAMS, (
        f"{len(reached)} parameters read a variant; the gate had {MIN_REACHED_PARAMS}: "
        f"{sorted(keyed - reached)} are not reached ({skipped} of {cases} cases skipped as not reached)")


def test_a_variant_without_its_arms_is_refused_not_answered_as_the_good_file():
    """#2057, #2055: `eval judge agreement --answers` without its arms is refused with exit 2, so the variant is reached and passes."""
    param = next(p for p in KEYED["eval judge agreement"] if p.name == "--answers")
    good = faults.run(param.command, None, param)
    variant = next(v for v in variants(good_doc(param)) if v.label == "drop arms")
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(faults._CONTENT, "shape", (variant.data, False))
        refused = faults.run(param.command, Case(param, "shape", True))
    assert (refused.code, "'arms' is a required property" in refused.err) == (2, True)
    assert _run_variant(param, good, variant, []) == ""


def test_a_good_value_opens_no_connection_but_the_listed_ones():
    """#1621: the good value of a parameter does not reach a remote host, so a variant that does is the variant's."""
    opened = {k for c in KEYED for k in survey(c, False).good_connections}
    listed = {f"{c} | {n}" for c, n in GOOD_RUN_CONNECTS}
    assert not opened - listed, f"the good value opens a connection: {sorted(opened - listed)}"


def stale_rows(rows: list[tuple[str, str, str, str, str]]) -> list[str]:
    """The rows without a cause, or that name no keyed parameter or no variant of its good file."""
    stale = []
    for command, name, label, reason, _gate in rows:
        param = next((p for p in KEYED.get(command, []) if p.name == name), None)
        if not reason:
            stale.append(f"{command} | {name} | {label}: no cause")
        elif param is None:
            stale.append(f"{command} | {name} | {label}: no keyed parameter of that name")
        elif label not in {v.label for v in variants(good_doc(param))}:
            stale.append(f"{command} | {name} | {label}: no such variant")
    return stale


def test_the_baseline_only_shrinks_and_every_row_names_a_case_and_a_cause():
    """#1621: a row has a cause, names a keyed parameter and a variant of its good file, and is counted."""
    stale = stale_rows(BASE)
    assert not stale, "\n" + "\n".join(stale)
    assert len(BASE) == BASELINE_ROWS, (
        f"{len(BASE)} rows, BASELINE_ROWS is {BASELINE_ROWS}: lower it when rows are deleted; a new row is a new "
        "known failure, which needs a reviewer's say")


def test_the_names_kept_by_hand_still_name_a_parameter():
    """#1621: a parameter named in GOOD_RUN_CONNECTS that is renamed fails here."""
    known = {(c, p.name) for c, ps in PARAMS.items() for p in ps}
    assert not set(GOOD_RUN_CONNECTS) - known


# ---- The generator and the judge ---------------------------------------------------------------------


DOC = {"a": 1, "b": "x", "c": None, "d": [{"e": True}], "f": {"g": 2.5, "h": {"i": 1}}}


def test_a_value_gets_another_json_type():
    """#1621: bool -> str, dict -> list, list -> dict, str -> int, number -> str, `null` -> no case."""
    assert [swap(v) for v in (True, {"a": 1}, [1], "s", 7, 2.5, None)] == ["yes", [], {}, 42, "7", "2.5", None]


def test_each_top_level_key_is_dropped_nulled_and_retyped():
    """#1621: 3 cases for a key with a value, 2 for a `null` (no `null` case), none for a key of no other type."""
    labels = [v.label for v in variants(DOC)]
    assert labels == [
        "drop a", "null a", "int->str a", "drop b", "null b", "str->int b", "drop c",
        "drop d", "null d", "list->dict d", "drop f", "null f", "dict->list f"]
    changed = {v.label: json.loads(v.data) for v in variants(DOC)}
    assert "a" not in changed["drop a"] and changed["null b"]["b"] is None and changed["str->int b"]["b"] == 42
    assert changed["dict->list f"]["f"] == [] and changed["list->dict d"]["d"] == {}


def test_a_list_of_objects_gets_its_variants_in_its_first_element():
    """#1621: the first element of a non-empty list of objects is varied; other lists and `{}` give no case."""
    out = variants([{"a": 1}, {"a": 2}])
    assert [json.loads(v.data) for v in out] == [[{}, {"a": 2}], [{"a": None}, {"a": 2}], [{"a": "1"}, {"a": 2}]]
    assert variants([]) == [] and variants({}) == [] and variants([1]) == [] and variants("x") == []


def test_the_sweep_makes_more_cases_one_level_down_and_one_deep():
    """#1621: the sweep adds the keys one level down and one value nested 100,000 lists deep."""
    plain, swept = variants(DOC), variants(DOC, sweep=True)
    assert len(swept) > len(plain) and swept[: len(plain)] == plain
    extra = [v.label for v in swept[len(plain):]]
    assert "drop d.e" in extra and "null f.h" in extra and "dict->list f.h" in extra and extra[-1] == "deep a"
    deep = swept[-1].data
    assert deep.startswith(b'{"a": ' + b"[" * DEEP + b"]" * DEEP + b", ") and b"\0" not in deep


def test_good_values_with_keys_are_found_and_others_are_not():
    """#1621: a JSON object with a key is keyed; `{}`, a list of text and a TOML or JSONL file are not."""
    assert good_doc(next(p for p in PARAMS["eval check"] if p.name == "--manifest"))["schema"] == "repo_manifest.v1"
    toml = next(p for p in PARAMS["subjects run"] if p.name == "subject")
    assert good_doc(toml) is None and "subjects run" not in KEYED
    assert "eval check" in KEYED


def test_only_a_file_reader_with_a_keyed_good_value_is_varied(monkeypatch):
    """#1621: a directory reader is not varied, whatever its good value holds."""
    monkeypatch.setitem(faults.GOOD_CONTENT, ("eval inspect", "path"), '{"a": 1}')
    assert "eval inspect" not in keyed_params()


_P = Param("repo scan", "--x", False, "file-reader", True, False)
_GOOD = Result(2, "", "Error: no <path>\n", 0, [], "good")


def _case(code: int, err: str = "", calls: int = 0, left: list[str] | None = None) -> Result:
    return Result(code, "", err, calls, left or [], "bad")


@pytest.mark.parametrize(("result", "connections", "expected"), [
    (_case(5, "Traceback (most recent call last):\nKeyError: 'a'\n"), None, "exit 5 with a traceback (KeyError: 'a')"),
    (_case(1, "Traceback (most recent call last):\nOSError: boom\n"), None, "exit 1 with a traceback (OSError: boom)"),
    (_case(5, ""), None, "exit 5 with a traceback (no message)"),
    (_case(2, "Error: bad\n", calls=1), None, "a model call before the refusal"),
    (_case(2, "Error: bad\n", left=["root/out"]), None, "exit 2 but leaves root/out behind"),
    (_case(0, "", calls=3), ["example.invalid"], "opens a connection to example.invalid"),
    (_case(0, "", calls=3), None, ""),
    (_case(0, "", left=["root/out"]), None, ""),
    (_case(2, "Error: key a is missing\n"), None, ""),
])
def test_the_judge_fails_a_crash_a_call_before_a_refusal_a_leftover_and_a_connection(result, connections, expected):
    """#1621 (docs/quickstart.md, "Exit codes"): exit 0 and a clean exit 2 pass; exit 5 and the rest fail."""
    assert judge(result, _GOOD, connections) == expected


def test_a_case_answered_as_the_good_value_is_neither_a_pass_nor_a_failure():
    """#1621: a variant the command answers as it answers the good value never read its file (#1961)."""
    path = os.path.join(tempfile.gettempdir(), "dokimi-faults-q", "root", "bad")
    same = Result(2, "", f"Error: no {path}\n", 0, [], path)
    assert judge(same, _GOOD) is None
    assert judge(Result(2, "", f"Error: no {path}\n", 0, ["root/out"], path), _GOOD) == "exit 2 but leaves root/out behind"
    assert judge(Result(2, "", f"Error: no {path}\n", 1, [], path), _GOOD) == "a model call before the refusal"
    busy = Result(2, "", "Error: no <path>\n", 1, ["root/out"], path.replace("bad", "good"))
    assert judge(Result(2, "", f"Error: no {path}\n", 1, ["root/out"], path), busy) is None
    assert judge(Result(5, "", "Traceback (most recent call last):\nX: y\n", 0, [], "bad"), _GOOD) is not None


def test_a_refusal_that_leaves_what_the_good_run_left_under_the_inputs_name_is_not_a_failure():
    """#1621: a tree the good run leaves too (named by `good` there, `bad` here) is no leftover of the variant; another one is."""
    good = Result(1, "", "Error: no docker\n", 0, ["root/_eval", "root/_eval/ctx/good", "root/_eval/ctx/good/manifest"], "good/manifest")
    same = Result(1, "", "Error: no docker, still\n", 0, ["root/_eval", "root/_eval/ctx/bad"], "bad")
    assert judge(same, good) == ""
    more = Result(1, "", "Error: no docker, still\n", 0, ["root/_eval", "root/_eval/ctx/bad", "root/lock"], "bad")
    assert judge(more, good) == "exit 1 but leaves root/lock behind"


def test_a_variant_that_connects_and_is_answered_as_the_good_value_still_fails():
    """#1621: the guard's OSError can be caught, so a remote connection fails a variant whose answer equals the good run's."""
    assert judge(_GOOD, _GOOD, ["example.invalid"]) == "opens a connection to example.invalid"


def test_a_connection_to_a_remote_host_is_recorded_and_refused_and_this_machine_is_not():
    """#1621: the guard records a remote name lookup and connection and raises; loopback is let through."""
    with _watch_connections() as seen:
        with pytest.raises(socket.gaierror):
            socket.getaddrinfo("example.invalid", 80)
        with socket.socket() as sock, pytest.raises(OSError, match="refused by the test"):
            sock.connect(("192.0.2.1", 80))
        socket.getaddrinfo("localhost", 80)
    assert seen == ["example.invalid", "192.0.2.1"]


def test_a_variant_is_run_through_the_harness_as_a_content_fault(monkeypatch):
    """#1621: the file the command reads holds the variant's bytes, and the harness's table is restored."""
    seen = []

    def run(command, case, param=None):
        seen.append((case.fault, faults._CONTENT[case.fault]))
        return _GOOD

    monkeypatch.setattr(faults, "run", run)
    _run_variant(_P, _GOOD, Variant("drop", "drop x", b'{"x": 1}'), [])
    assert seen == [("shape", (b'{"x": 1}', False))] and "shape" not in faults._CONTENT


def _fake_runs(monkeypatch, *, good: Result, answer, connects: str = "") -> None:
    """The harness replaced by a fake: ``good`` for the good value, ``answer(data)`` for a variant's file."""
    monkeypatch.setitem(faults.GOOD_CONTENT, ("repo scan", "--x"), '{"a": 1}')

    def run(command, case, param=None):
        if connects:
            with contextlib.suppress(OSError):
                socket.getaddrinfo(connects, 80)
        return good if case is None else answer(faults._CONTENT[case.fault][0])

    monkeypatch.setattr(faults, "run", run)


def test_a_variant_that_fails_is_a_failure_one_the_command_answers_as_the_good_value_is_skipped(monkeypatch):
    """#1621: each variant of `{"a": 1}` is run; a crash is kept, an answer as the good value's is counted skipped."""
    def answer(data):
        change = json.loads(data)
        if "a" not in change:
            return Result(5, "", "Traceback (most recent call last):\nKeyError: 'a'\n", 0, [], "bad")
        return _GOOD if change["a"] is None else Result(0, "", "", 0, [], "bad")

    _fake_runs(monkeypatch, good=_GOOD, answer=answer)
    found = Survey()
    _survey_param(Param("repo scan", "--x", False, "file-reader", True, False), False, found)
    assert found.failures == {"repo scan | --x | drop a": "exit 5 with a traceback (KeyError: 'a')"}
    assert (found.cases, found.skipped, found.reached) == (3, 1, {"repo scan | --x"})


def test_a_good_value_that_connects_is_listed_and_excuses_its_host_from_its_variants(monkeypatch):
    """#1621: a connection of the good value is recorded apart; a variant is not failed for the same host."""
    _fake_runs(monkeypatch, good=_GOOD, answer=lambda _d: Result(0, "", "", 0, [], "bad"), connects="example.invalid")
    found = Survey()
    _survey_param(Param("repo scan", "--x", False, "file-reader", True, False), False, found)
    assert found.good_connections == {"repo scan | --x": "example.invalid"} and not found.failures


def test_a_variant_that_connects_to_another_host_than_the_good_run_fails(monkeypatch):
    """#1621: only the good run's hosts are excused: a variant that reaches a host the good run did not is failed."""
    monkeypatch.setitem(faults.GOOD_CONTENT, ("repo scan", "--x"), '{"a": 1}')

    def run(command, case, param=None):
        with contextlib.suppress(OSError):
            socket.getaddrinfo("good.invalid" if case is None or "a" in json.loads(faults._CONTENT[case.fault][0]) else "other.invalid", 80)
        return _GOOD if case is None else Result(0, "", "", 0, [], "bad")

    monkeypatch.setattr(faults, "run", run)
    found = Survey()
    _survey_param(Param("repo scan", "--x", False, "file-reader", True, False), False, found)
    assert found.failures == {"repo scan | --x | drop a": "opens a connection to other.invalid"}


def test_the_failures_are_held_against_the_rows_of_the_baseline():
    """#1621: a failure with no row is reported, a row whose case passes is reported, the sweep reads no rows."""
    rows = [("c", "--p", "drop a", "why", "on"), ("c", "--p", "drop b", "why", "on"), ("c", "--p", "drop z", "why", "off")]
    found = Survey(failures={"c | --p | drop a": "x", "c | --p | drop q": "y"})
    problems = compare("c", found, rows, False)
    assert problems == ["c | --p | drop q: y",
                        "c | --p | drop b: the case passes now, delete its row in tests/data/cli_wrong_shape_baseline.txt"]
    assert compare("c", found, rows, True) == ["c | --p | drop q: y"]


def test_a_row_without_a_cause_or_naming_no_parameter_or_no_variant_is_stale():
    """#1621: the baseline is checked against the parameters and variants the harness generates."""
    command, params = next(iter(KEYED.items()))
    name, label = params[0].name, variants(good_doc(params[0]))[0].label
    assert stale_rows([(command, name, label, "cause", "on")]) == []
    assert len(stale_rows([(command, name, label, "", "on"), (command, "--none", label, "c", "on"),
                           (command, name, "drop none", "c", "on"), ("no command", name, label, "c", "on")])) == 4
