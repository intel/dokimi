# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Checks whose evidence has an ecosystem-specific format."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

_WHEEL_TAG = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")


def check_http_exists(receipt: dict) -> dict:
    status = receipt.get("http_status")
    if status is None:
        return {"status": "unverified", "reason": receipt.get("error", "no direct HTTP response was recorded")}
    verdict, reason = {
        200: ("supported", "endpoint returned HTTP 200"),
        404: ("contradicted", "endpoint returned HTTP 404"),
        410: ("contradicted", "endpoint returned HTTP 410"),
    }.get(status, ("unverified", f"endpoint returned HTTP {status}"))
    return {"status": verdict, "reason": reason, "observed": status}


def _files(text: str, project: str, version: Version) -> list | None:
    try:
        data = json.loads(text)
        info, files = data["info"], data["urls"]
        name = info["name"]
        if not isinstance(name, str) or not isinstance(files, list):
            return None
        if canonicalize_name(name) == project and Version(info["version"]) == version:
            return files
    except (TypeError, KeyError, ValueError, RecursionError):
        pass
    return None


def _wheel_files(files: list) -> Iterator[tuple[str, bool]]:
    for row in files:
        kind = row.get("packagetype") if isinstance(row, dict) else None
        if not isinstance(kind, str) or not kind.isidentifier():
            raise ValueError("invalid PyPI file type")
        if kind != "bdist_wheel":
            continue
        filename, yanked = row["filename"], row["yanked"]
        if not isinstance(filename, str) or not isinstance(yanked, bool):
            raise ValueError("invalid wheel listing")
        yield filename, yanked


def _wheel_tags(filename: str, project: str, version: Version) -> tuple[set[str], ...]:
    stem = filename.removesuffix(".whl")
    prefix, *tags = stem.rsplit("-", 3)
    if stem == filename or len(tags) != 3 or not all(_WHEEL_TAG.fullmatch(tag) for tag in tags):
        raise ValueError("invalid wheel filename")
    groups = tuple(set(tag.split(".")) for tag in tags)
    if not all(tag.isidentifier() for tag in groups[0]):
        raise ValueError("invalid wheel interpreter tag")
    # Use packaging to validate the prefix while keeping the real tag groups
    # compact. Parsing the full filename would expand their Cartesian product.
    name, wheel_version, _, _ = parse_wheel_filename(f"{prefix}-py3-none-any.whl")
    if name != project or wheel_version != version:
        raise ValueError("wheel does not belong to the requested release")
    return groups


def _wheel_matches(tags: tuple[set[str], ...], accepted: list[str]) -> bool:
    return any(all(part in options for part, options in zip(tag.split("-"), tags, strict=True))
               for tag in accepted)


def check_pypi_wheel(text: str, project: str, target: dict) -> dict:
    """Compare a PyPI release's published, unyanked wheels with accepted target tags."""
    accepted = target.get("wheel_tags")
    if not accepted:
        return {"status": "unverified", "reason": "target has no wheel tags"}
    try:
        version = Version(target["version"])
    except InvalidVersion:
        return {"status": "unverified", "reason": "target version is not a PyPI release version"}
    project = canonicalize_name(project)
    files = _files(text, project, version)
    if files is None:
        return {"status": "unverified", "reason": "evidence is not a matching PyPI release response"}
    match = None
    try:
        for wheel, yanked in _wheel_files(files):
            tags = _wheel_tags(wheel, project, version)
            if match is None and not yanked and _wheel_matches(tags, accepted):
                match = wheel
    except (TypeError, KeyError, ValueError):
        return {"status": "unverified", "reason": "invalid file listing in PyPI release response"}
    if match is not None:
        return {"status": "supported", "reason": "published wheel matches a target tag", "observed": match}
    return {"status": "contradicted", "reason": "release publishes no unyanked wheel matching the target tags"}
