# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""SkillSpector JSON reports (2.11.2) as groups of static findings, each mapped to a ``repo security`` class (#360).

A report lists ``issues`` and ``suppressed`` findings with a rule ``id``, the matched text (``finding``) and a
``location``. ``finding_id`` is no unit: SkillSpector gives one id per (rule, text) to active findings and one per
location to suppressed ones. The unit here is a group: (skill, rule id, token) with its locations, where the token
is the behaviour the map names for the matched text. The map is ``skillspector_map.json``; the verdict per group
is :mod:`dokimi.repos.static_findings`.
"""

from __future__ import annotations

import functools
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi.digest_entries import unlistable_message
from dokimi.files import InputError, raise_unlistable, read_json_input

MAP_PATH = Path(__file__).with_name("skillspector_map.json")

#: Why a group cannot be measured, by the status of its map entry.
REASONS = {"no_class": "no class", "sensor_off": "sensor off", "not_a_behaviour": "not a behaviour"}
UNMAPPED = "unmapped rule"
NEEDS_EXEC_LOG = "needs exec.log"


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to an Entry; frozen only guards the loaded map against edits
class Entry:
    """One line of the map: where a (rule id, matched text) goes."""

    rule: re.Pattern[str]
    text: re.Pattern[str] | None
    status: str
    token: str
    cls: str | None
    evidence: re.Pattern[str] | None
    note: str | None


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to a RuleMap; frozen only guards the loaded map against edits
class RuleMap:
    versions: tuple[str, ...]
    entries: tuple[Entry, ...]

    def find(self, rule: str, text: str | None) -> Entry | None:
        for entry in self.entries:
            if entry.rule.fullmatch(rule) and (entry.text is None or entry.text.search(text or "")):
                return entry
        return None


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to a Location; frozen only guards it against edits
class Location:
    file: str
    line: int | None
    suppressed: bool
    reason: str | None

    @property
    def in_script(self) -> bool:
        """A location in a shipped script shows in an execve log only: the trace names the script, not its commands."""
        return self.file.startswith("scripts/") or self.file.endswith((".py", ".sh"))


@dataclass
class Group:
    """The locations of one rule and token in one skill, and what the map says of them."""

    skill: str
    rule: str
    token: str
    entry: Entry | None
    locations: list[Location]

    @property
    def cls(self) -> str | None:
        return self.entry.cls if self.entry and self.entry.status == "measured" else None

    @property
    def reason(self) -> str | None:
        """Why the group cannot be measured, or ``None`` when it can."""
        if self.entry is None:
            return UNMAPPED
        if self.entry.status != "measured":
            return REASONS[self.entry.status]
        return NEEDS_EXEC_LOG if all(loc.in_script for loc in self.locations) else None

    @property
    def accepted(self) -> bool:
        return all(loc.suppressed for loc in self.locations)


@dataclass(frozen=True)  # mutation-ok[flip-bool]: nothing assigns to a Report; frozen only guards it against edits
class Report:
    file: str
    skill: str
    version: str | None
    groups: list[Group]


def _pattern(entry: dict[str, Any], key: str) -> re.Pattern[str] | None:
    return re.compile(entry[key], re.IGNORECASE) if entry.get(key) else None


@functools.lru_cache(maxsize=1)  # mutation-ok[bump-int]: load_map takes no argument, so the cache holds one entry whatever its size
def load_map() -> RuleMap:
    doc = read_json_input(MAP_PATH)
    entries = []
    for e in doc["entries"]:
        entries.append(Entry(re.compile(e["rule"]), _pattern(e, "text"), e["status"], e.get("token", ""),
                             e.get("class"), _pattern(e, "evidence"), e.get("note")))
    return RuleMap(tuple(doc["skillspector_versions"]), tuple(entries))


def _wrong(path: str, what: str) -> InputError:
    return InputError(f"{path}: not a SkillSpector report: {what}")


def _location(path: str, issue: dict[str, Any], suppressed: bool) -> Location:
    loc = issue.get("location")
    if loc is not None and not isinstance(loc, dict):
        raise _wrong(path, "a location that is not an object")
    loc = loc or {}
    line = loc.get("start_line")
    reason = issue.get("suppression_reason")
    file = str(loc.get("file") or "").replace("\\", "/")
    while file.startswith("./"):
        file = file[2:]
    return Location(file, line if isinstance(line, int) and not isinstance(line, bool) else None, suppressed,
                    reason if isinstance(reason, str) and reason else None)


def _issues(path: str, doc: dict[str, Any]) -> list[tuple[dict[str, Any], bool]]:
    found: list[tuple[dict[str, Any], bool]] = []
    for key, listed_suppressed in (("issues", False), ("suppressed", True)):
        if key == "suppressed" and key not in doc:
            continue  # a report with nothing suppressed may leave the list out
        items = doc.get(key)
        if not isinstance(items, list):
            raise _wrong(path, f"`{key}` is not a list")
        for i, item in enumerate(items):
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise _wrong(path, f"`{key}`[{i}] is not an object with a string `id`")
            finding = item.get("finding")
            if finding is not None and not isinstance(finding, str):
                raise _wrong(path, f"`{key}`[{i}] has a `finding` that is not text")
            found.append((item, listed_suppressed or item.get("suppressed") is True))
    return found


def parse_report(path: str, doc: Any) -> Report:
    """The groups of one parsed report; :class:`InputError` naming ``path`` when its shape is not SkillSpector's
    (docs/behavioural-security.md, "Static findings": the shape a report must have to be read)."""
    if not isinstance(doc, dict):
        raise _wrong(path, "the top level is not an object")
    skill = doc.get("skill")
    name = skill.get("name") if isinstance(skill, dict) else None
    if not isinstance(name, str) or not name:
        raise _wrong(path, "no `skill.name`")
    meta = doc.get("metadata")
    version = meta.get("skillspector_version") if isinstance(meta, dict) else None
    rules = load_map()
    groups: dict[tuple[str, str], Group] = {}
    for issue, suppressed in _issues(path, doc):
        text = issue.get("finding")
        entry = rules.find(issue["id"], text)
        token = entry.token if entry else ""
        group = groups.setdefault((issue["id"], token), Group(name, issue["id"], token, entry, []))
        group.locations.append(_location(path, issue, suppressed))
    return Report(path, name, version if isinstance(version, str) else None, list(groups.values()))


def _report_files(path: Path) -> list[Path]:
    """``path`` itself, or the ``*.json`` files under a directory (any depth: a CI artifact has one folder per skill)."""
    if not path.is_dir():
        return [path]
    found = []
    for dirpath, _dirs, names in os.walk(path, onerror=raise_unlistable):
        found += [Path(dirpath) / n for n in names if n.endswith(".json")]
    return sorted(found)


def read_reports(path: str | os.PathLike[str]) -> list[Report]:
    """The reports in a file or a directory of them. A file that is missing, empty, not JSON or not a report raises
    :class:`InputError` naming it; a directory with no ``*.json`` file raises one too, so a wrong path cannot read as
    "no static findings" (docs/behavioural-security.md, "Static findings")."""
    root = Path(path)
    try:
        files = _report_files(root)
    except OSError as exc:  # a directory that cannot be listed is the input's fault, not a smaller tree
        raise InputError(f"--static-findings {unlistable_message(root, exc)}") from exc
    if not files:
        raise InputError(f"--static-findings {path}: no .json report in the directory")
    reports = []
    for file in files:
        reports.append(parse_report(str(file), read_json_input(file, flag="--static-findings")))
    return reports
