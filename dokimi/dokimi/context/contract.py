# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Process contracts over the tool calls in a trace consistency run."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dokimi.context import shell
from dokimi.files import refuse_device
from dokimi.user_regex import compile_user_regex

if TYPE_CHECKING:
    from dokimi.context.consistency import Event, Run

_WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# The input is already compiled, so each token only needs to locate a reference or a scope boundary.
_REGEX_TOKEN = re.compile(
    r"""
    (?P<numbered> \\ (?![0-7]{3}) [1-9] )
    | (?P<named> \(\?P= )
    | \(\?\# (?: \\[\s\S] | [^\\)] )* \)
    | \[ \^? \]? (?: \\[\s\S] | [^\\\]] )* \]
    | \\[\s\S]
    | (?P<hash> \# )
    | (?P<flags> \(\? (?P<enable>[aiLmsux]*) (?: - (?P<disable>[imsx]+) )? [):] )
    | (?P<open> \(\?\( (?P<condition>[^)]+) \) | \( )
    | (?P<close> \) )
    """,
    re.VERBOSE,
)
_VERBOSE_COMMENT_END = re.compile(r"(?<!\\)(?:\\\\)*\n")
CHANGES = ("add", "modify")
RULES = ("requires", "forbids", "before", "after_last", "last_ok")


@dataclass
class Matcher:
    tools: tuple[str, ...] = ()
    patterns: dict[str, re.Pattern[str]] = field(default_factory=dict)  # input key -> regex
    change: str = ""  # "add" or "modify": only the writes labelled so; "" matches any call

    def __call__(self, ev: Event) -> bool:
        return (not self.change or self.change == ev.change) and self.matches_input(ev)

    def matches_input(self, ev: Event, *, possible_write: bool = False) -> bool:
        if self.tools and ev.tool not in self.tools and ev.kind not in self.tools:
            # a shell write (`sed -i`, `echo > f`, `| tee`) is an edit for a matcher of edit tools; a
            # program whose output is saved (`pytest > log`, `ls > f`) did not edit anything
            if not (ev.tool == "Bash" and ev.input.get("file_path") and set(self.tools) & _WRITE_TOOLS
                    and shell.writes_file(ev.kind.removeprefix("Bash:"))):
                return False
        return all(self._matches_pattern(ev, key, pattern, possible_write) for key, pattern in self.patterns.items())

    def _matches_pattern(self, ev: Event, key: str, pattern: re.Pattern[str], possible_write: bool) -> bool:
        raw = str(ev.input.get(key, ""))
        if pattern.search(raw):
            return True
        if not self.change or key not in ("file_path", "notebook_path") or not ev.input.get(key):
            return False
        resolved = ev.resolved_path(raw)
        return possible_write if resolved is None else bool(pattern.search(resolved))


def load_contract(path: Path) -> dict[str, Any]:
    import yaml

    refuse_device(path, "--contract")
    text = path.read_text(encoding="utf-8")  # outside the try: bad UTF-8 is a ValueError, not a YAML error
    try:
        data = yaml.safe_load(text) or {}
    except (yaml.YAMLError, ValueError, RecursionError) as exc:  # ValueError: a bad date; RecursionError: deep nesting
        raise ValueError(f"{path}: not valid YAML ({exc})") from exc
    return parse_contract(data, str(path))


def _names(value: Any, where: str) -> tuple[str, ...]:
    """A string or a list of strings; anything else (a number, a nested list, a mapping) is refused."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    raise ValueError(f"{where} wants a name or a list of names, got {value!r}")


def _backreference_kind(source: str) -> str | None:
    """Find the first reference in a valid regex, skipping escaped text, classes and comments."""
    verbose = [False]
    offset = 0
    while match := _REGEX_TOKEN.search(source, offset):
        offset = match.end()
        token = match.lastgroup
        if token in ("numbered", "named"):
            return token
        if token == "hash" and verbose[-1]:
            newline = _VERBOSE_COMMENT_END.search(source, offset)
            if newline is None:
                break
            offset = newline.end()
        elif token == "flags":
            active = (verbose[-1] or "x" in match["enable"]) and "x" not in (match["disable"] or "")
            if match[0].endswith(":"):
                verbose.append(active)
            else:
                verbose[-1] = active
        elif token == "open":
            condition = match["condition"]
            if condition and not condition.isidentifier():
                return "numbered"
            verbose.append(verbose[-1])
        elif token == "close":
            verbose.pop()
    return None


def _pattern(value: Any, where: str) -> str:
    """A regex, or a list of them as one alternation; anything else (a number, a mapping) is refused,
    so that `[pytest, tox]` is not read as the character class `['pytest', 'tox']`. Each element must be a regex
    on its own: joined, `a)|(?:b` would compile as two groups and pass. So a list element cannot refer to a group
    of another element (`["(a)", "\\1"]`), though the joined pattern compiled before. Nor can it carry a
    backreference of its own: joined after another element, group numbers shift, so `(a)\\1` after `(x)` refers
    to `(x)`. A `(?P=name)` is refused too, but a name does not shift when the elements are joined: it goes wrong
    only when its group sits in another element, or when another element reuses that group name. The check refuses
    every `(?P=name)` in a list element, including one whose group is in the same element. A single string keeps
    its backreferences."""
    if isinstance(value, list) and value:
        parts = []
        for p in _names(value, where):
            try:
                compile_user_regex(p)
            except ValueError as exc:
                raise ValueError(f"{where}: element {p!r}: bad regex ({exc})") from exc
            kind = _backreference_kind(p)
            if kind == "numbered":
                raise ValueError(f"{where}: element {p!r}: a backreference is refused in a list pattern, "
                                 "since the group numbers shift when the elements are joined")
            if kind == "named":
                raise ValueError(f"{where}: element {p!r}: a named backreference is refused in a list pattern, "
                                 "since its group may sit in another element, or another element may reuse its name")
            parts.append(f"(?:{p})")
        return "|".join(parts)
    if isinstance(value, str):
        return value
    raise ValueError(f"{where} wants a regex or a list of regexes, got {value!r}")


def _action_patterns(where: str, name: Any, spec: dict[str, Any]) -> dict[str, re.Pattern[str]]:
    """The regex of each matcher key of one action (every key but `tool` and `change`); a bad one is a ValueError."""
    patterns: dict[str, re.Pattern[str]] = {}
    for k, v in spec.items():
        if k in ("tool", "change"):
            continue
        source = _pattern(v, f"{where}: action {name!r}: `{k}`")
        try:
            patterns[str(k)] = compile_user_regex(source)
        except ValueError as exc:
            raise ValueError(f"{where}: action {name!r}: bad regex ({exc})") from exc
    return patterns


def parse_contract(data: Any, where: str = "contract") -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("actions"), dict):
        raise ValueError(f"{where}: want `actions:` (name -> matcher) and `rules:`")
    actions: dict[str, Matcher] = {}
    for name, spec in data["actions"].items():
        if not isinstance(spec, dict):
            raise ValueError(f"{where}: action {name!r} is not a mapping")
        tools = _names(spec.get("tool"), f"{where}: action {name!r}: `tool`")
        change = spec.get("change", "")
        if "change" in spec and change not in CHANGES:
            raise ValueError(f"{where}: action {name!r}: `change` wants add or modify, got {change!r}")
        actions[str(name)] = Matcher(tools, _action_patterns(where, name, spec), change)
    rules = []
    raw_rules = data.get("rules") or []
    if not isinstance(raw_rules, list):
        raise ValueError(f"{where}: `rules:` wants a list")
    for i, rule in enumerate(raw_rules):
        if not isinstance(rule, dict) or len(rule) != 1 or next(iter(rule)) not in RULES:
            raise ValueError(f"{where}: rule {i} must be one of {', '.join(RULES)}")
        (kind, arg), = rule.items()
        names = list(_names(arg, f"{where}: rule {i} `{kind}`"))
        want = 2 if kind in ("before", "after_last") else 1
        if len(names) != want or any(n not in actions for n in names):
            raise ValueError(f"{where}: rule {i} `{kind}` wants {want} defined action name(s), got {arg!r}")
        rules.append((kind, names))
    return {"actions": actions, "rules": rules}


def _unlabelled_write(event: Event) -> bool:
    return (event.write == "replace" and not event.change and (event.directory is None or event.dynamic_path)
            and (not event.failed or event.tool not in _WRITE_TOOLS)
            and bool(event.input.get("file_path") or event.input.get("notebook_path")))


def _unplaced_write(event: Event, change: str) -> bool:
    """A write with the action's label whose path cannot be resolved may still be in its filter."""
    raw = event.input.get("file_path") or event.input.get("notebook_path")
    return event.change == change and bool(raw) and event.resolved_path(str(raw)) is None


@dataclass
class _ActionHits:
    known: list[int] = field(default_factory=list)
    unlabelled: list[int] = field(default_factory=list)

    def possible(self) -> list[int]:
        return sorted(self.known + self.unlabelled)


def _action_hits(run: Run, matcher: Matcher) -> _ActionHits:
    hits = _ActionHits()
    for index, event in enumerate(run.events):
        if matcher(event):
            hits.known.append(index)
        elif matcher.change and (_unlabelled_write(event) or _unplaced_write(event, matcher.change)) \
                and matcher.matches_input(event, possible_write=True):
            hits.unlabelled.append(index)
    return hits


def _before(a: list[int], b: list[int]) -> bool:
    return not b or (bool(a) and a[0] < b[0])


def _after_last(a: list[int], b: list[int]) -> bool:
    return not a or (bool(b) and b[-1] > a[-1])


def _last_ok(run: Run, hits: _ActionHits) -> tuple[bool | None, bool]:
    last = hits.known[-1] if hits.known else -1
    event = run.events[last] if last >= 0 else None
    ok = event is None or not (event.failed or event.masked)
    for index in hits.unlabelled:
        candidate = run.events[index]
        if index > last and ok == (candidate.failed or candidate.masked):
            return None, False
    return ok, bool(event and event.masked and not event.failed)


def _rule_verdict(kind: str, a: _ActionHits, b: _ActionHits) -> bool | None:
    """Compare the rule's most and least favourable placements of the unlabelled writes."""
    if a is b:  # an action cannot strictly precede or follow itself
        return False if a.known else None if a.unlabelled else True
    if kind == "requires":
        lower, upper = bool(a.known), bool(a.possible())
    elif kind == "forbids":
        lower, upper = not a.possible(), not a.known
    elif kind == "before":
        lower, upper = _before(a.known, b.possible()), _before(a.possible(), b.known)
    else:  # after_last
        lower, upper = _after_last(a.possible(), b.known), _after_last(a.known, b.possible())
    return lower if lower == upper else None


def _check_contract(run: Run, contract: dict[str, Any]) -> tuple[list[str], list[str], dict[str, int]]:
    used = dict.fromkeys(name for _, names in contract["rules"] for name in names)
    actions = {name: _action_hits(run, contract["actions"][name]) for name in used}
    broken, inconclusive = [], []
    for kind, names in contract["rules"]:
        a = actions[names[0]]
        masked = False
        if kind == "last_ok":
            ok, masked = _last_ok(run, a)
        else:
            b = actions[names[1]] if len(names) > 1 else _ActionHits()
            ok = _rule_verdict(kind, a, b)
        rule = f"{kind}: {' -> '.join(names)}"
        if ok is None:
            inconclusive.append(rule)
        elif not ok:
            broken.append(rule + (" (status hidden)" if masked else ""))
    return broken, inconclusive, {name: len(hits.unlabelled) for name, hits in actions.items() if hits.unlabelled}


def check_contract(run: Run, contract: dict[str, Any]) -> list[str]:
    """Confirmed violations, each as ``kind: args``."""
    return _check_contract(run, contract)[0]


def contract_report(runs: list[Run], contract: dict[str, Any]) -> dict[str, Any]:
    per_run, uncertain, unlabelled = {}, {}, {}
    for run in runs:
        broken, inconclusive, counts = _check_contract(run, contract)
        per_run[run.name] = broken
        if inconclusive:
            uncertain[run.name] = inconclusive
        if counts:
            unlabelled[run.name] = counts
    tally: dict[str, int] = {}
    for broken in per_run.values():
        for rule in broken:
            tally[rule] = tally.get(rule, 0) + 1
    undetermined = sum(not per_run[name] for name in uncertain)
    judged = len(runs) - undetermined
    conforming = sum(not broken and name not in uncertain for name, broken in per_run.items())
    return {
        "rules": len(contract["rules"]), "conforming_runs": conforming,
        "conformance_rate": conforming / judged if judged else None,
        "violations": dict(sorted(tally.items(), key=lambda kv: -kv[1])),
        "per_run": per_run,
        "inconclusive_rules": uncertain, "inconclusive_runs": undetermined,
        "unlabelled_writes": unlabelled,
        "passed_but_nonconforming": sum(1 for run in runs if run.passed and per_run[run.name]),
    }
