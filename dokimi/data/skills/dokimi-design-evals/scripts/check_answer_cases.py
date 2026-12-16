# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check the handoff described in references/product-skill-intake.md offline."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _prompt(row: dict, location: str) -> str:
    for field in ("prompt", "expected_output"):
        if not _nonblank(row.get(field)):
            raise ValueError(f"{location}: {field} must be nonblank text")
    for field in ("expectations", "files"):
        values = row.get(field)
        if not isinstance(values, list) or not all(map(_nonblank, values)):
            raise ValueError(f"{location}: {field} must be a list of nonblank strings")
    if not row["expectations"]:
        raise ValueError(f"{location}: expectations must contain at least one check")
    return " ".join(row["prompt"].casefold().split())


def _read(path: Path) -> tuple[str, dict[int, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"{path}: cannot read evals JSON: {exc}") from exc
    if not isinstance(data, dict) or not _nonblank(data.get("skill_name")):
        raise ValueError(f"{path}: skill_name must be nonblank text")
    rows = data.get("evals")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path}: evals must be a nonempty list")

    cases: dict[int, str] = {}
    prompt_ids: dict[str, int] = {}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or type(row.get("id")) is not int:
            raise ValueError(f"{path}: row {index} must be an object with an integer id")
        case_id = row["id"]
        location = f"{path}: eval {case_id}"
        if case_id in cases:
            raise ValueError(f"{location}: duplicate id")
        prompt = _prompt(row, location)
        if prompt in prompt_ids:
            raise ValueError(f"{location}: duplicate prompt from eval {prompt_ids[prompt]}")
        cases[case_id] = prompt
        prompt_ids[prompt] = case_id
    return data["skill_name"].strip(), cases


def _compare(path: Path, name: str, cases: dict[int, str], against: Path) -> None:
    other_name, other_cases = _read(against)
    paths = f"{path} and {against}"
    if name != other_name:
        raise ValueError(f"{paths}: different skill_name values")
    shared_ids = cases.keys() & other_cases.keys()
    if shared_ids:
        raise ValueError(f"{paths}: shared eval IDs {sorted(shared_ids)}")
    other_prompts = {prompt: case_id for case_id, prompt in other_cases.items()}
    for case_id, prompt in cases.items():
        if prompt in other_prompts:
            raise ValueError(f"{paths}: shared prompt in evals {case_id} and {other_prompts[prompt]}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Check product skill answer cases offline.")
    parser.add_argument("evals", type=Path, help="Skill-creator evals.json file to check")
    parser.add_argument("--against", type=Path, help="Check against a separate set for the same skill")
    args = parser.parse_args(argv)
    try:
        name, cases = _read(args.evals)
        if args.against is not None:
            _compare(args.evals, name, cases, args.against)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Checked {args.evals} for {name} ({len(cases)} total)")


if __name__ == "__main__":
    main()
