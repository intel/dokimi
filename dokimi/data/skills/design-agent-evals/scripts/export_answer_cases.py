# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Export reviewed case notes as described in references/product-skill-intake.md."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt

_FIELDS = {"id", "prompt", "expected_output", "expectations", "files"}


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"{path}: cannot read UTF-8 input: {exc}") from exc


def _decode(text: str, location: str) -> Any:
    try:
        return json.loads(text, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{location}: cannot read JSON: {exc}") from exc


def _blocks(text: str, path: Path) -> Iterator[tuple[str, str]]:
    lines = text.split("\n")
    for token in MarkdownIt().parse(text):
        if token.type != "fence" or token.info.casefold().split(maxsplit=2)[:2] != ["json", "eval"]:
            continue
        assert token.map is not None
        start, end = token.map
        location = f"{path}:{start + 1}"
        if token.level or lines[start].startswith((" ", "\t")):
            raise ValueError(f"{location}: move this json eval fence to the top-level, unindented position")
        if token.markup != "```" or token.info.strip() != "json eval":
            raise ValueError(f"{location}: open case fences with ```json eval")
        if not re.fullmatch(r" {0,3}`{3,}[ \t]*", lines[end - 1]):
            raise ValueError(f"{location}: unclosed case fence")
        yield location, "\n".join(lines[start + 1 : end - 1])


def _case(text: str, location: str) -> dict[str, Any]:
    row = _decode(text, location)
    if not isinstance(row, dict):
        raise ValueError(f"{location}: each case must be a JSON object")
    if extra := row.keys() - _FIELDS:
        raise ValueError(f"{location}: unknown case fields {sorted(extra)}")
    if not _nonblank(row.get("expected_output")):
        raise ValueError(f"{location}: expected_output must be nonblank text")
    checks = row.get("expectations")
    if not isinstance(checks, list) or not checks or not all(map(_nonblank, checks)):
        raise ValueError(f"{location}: expectations must be a nonempty list of nonblank strings")
    files = row.setdefault("files", [])
    if not isinstance(files, list) or not all(map(_nonblank, files)):
        raise ValueError(f"{location}: files must be a list of nonblank strings")
    return row


def _index(rows: list[tuple[str, Any]]) -> dict[int, str]:
    cases: dict[int, str] = {}
    prompt_ids: dict[str, int] = {}
    for location, row in rows:
        if not isinstance(row, dict) or type(row.get("id")) is not int:
            raise ValueError(f"{location}: use a case object with an integer id")
        case_id = row["id"]
        if not _nonblank(row.get("prompt")):
            raise ValueError(f"{location}: prompt must be nonblank text")
        if case_id in cases:
            raise ValueError(f"{location}: duplicate id {case_id}")
        prompt = " ".join(row["prompt"].casefold().split())
        if prompt in prompt_ids:
            raise ValueError(f"{location}: duplicate prompt from eval {prompt_ids[prompt]}")
        cases[case_id] = prompt
        prompt_ids[prompt] = case_id
    return cases


def _compare(path: Path, name: str, cases: dict[int, str], against: Path) -> None:
    dev = _decode(_read_text(against), str(against))
    if not isinstance(dev, dict) or not isinstance(dev.get("evals"), list) or not dev["evals"]:
        raise ValueError(f"{against}: use a dev set with a nonempty evals list")
    paths = f"{path} and {against}"
    if dev.get("skill_name") != name:
        raise ValueError(f"{paths}: different skill_name values")
    dev_cases = _index([(f"{against}: row {number}", row) for number, row in enumerate(dev["evals"], 1)])
    shared_ids = cases.keys() & dev_cases.keys()
    if shared_ids:
        raise ValueError(f"{paths}: shared eval IDs {sorted(shared_ids)}")
    dev_prompts = {prompt: case_id for case_id, prompt in dev_cases.items()}
    for case_id, prompt in cases.items():
        if prompt in dev_prompts:
            raise ValueError(f"{paths}: shared prompt in evals {case_id} and {dev_prompts[prompt]}")


def _write(path: Path, data: bytes) -> None:
    created = False
    try:
        with path.open("xb") as output:
            created = True
            output.write(data)
    except OSError as exc:
        if created:
            try:
                path.unlink(missing_ok=True)
            except OSError as cleanup:
                raise ValueError(f"{exc}; could not remove incomplete export {path}: {cleanup}") from exc
        elif isinstance(exc, FileExistsError):
            raise ValueError(f"{path}: already exists. Choose a fresh output path") from exc
        raise ValueError(f"{path}: cannot write export: {exc}") from exc


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Export reviewed answer cases as skill-creator evals.json offline.")
    parser.add_argument("notes", type=Path, help="Markdown notes with one JSON object per `json eval` fence")
    parser.add_argument("--skill-name", required=True, help="Name of the skill this set evaluates")
    parser.add_argument("--out", required=True, type=Path, help="New file for the exported evals JSON")
    parser.add_argument("--against", type=Path, help="Require disjoint case IDs and prompts from this dev evals JSON")
    args = parser.parse_args(argv)
    name = args.skill_name.strip()
    if not name:
        parser.error("--skill-name must be nonblank text")
    try:
        rows = [(location, _case(text, location)) for location, text in _blocks(_read_text(args.notes), args.notes)]
        if not rows:
            raise ValueError(f"{args.notes}: provide at least one `json eval` case fence")
        cases = _index(rows)
        if args.against is not None:
            _compare(args.notes, name, cases, args.against)
        payload = {"skill_name": name, "evals": [row for _, row in rows]}
        output = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        _write(args.out, output.encode("utf-8", errors="strict"))
    except UnicodeError as exc:
        parser.error(f"{args.notes}: case text must be valid UTF-8: {exc}")
    except ValueError as exc:
        parser.error(str(exc))
    count = len(cases)
    print(f"Exported {count} {'case' if count == 1 else 'cases'} for {name} to {args.out}")


if __name__ == "__main__":
    main()
