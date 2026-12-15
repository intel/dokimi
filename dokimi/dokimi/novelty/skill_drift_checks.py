# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Checks whose evidence has an ecosystem-specific format."""

from __future__ import annotations

import json
import re

_PROJECT_SEPARATORS = re.compile(r"[-_.]+")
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


def _project(name: str) -> str:
    return _PROJECT_SEPARATORS.sub("-", name).lower()


def _files(text: str, project: str, version: str) -> list | None:
    try:
        data = json.loads(text)
        info, files = data["info"], data["urls"]
        if _project(info["name"]) == _project(project) and info["version"] == version.removeprefix("v"):
            return files if isinstance(files, list) else None
    except (TypeError, KeyError, ValueError, RecursionError):
        pass
    return None


def _available_wheels(files: list) -> list[str]:
    wheels = []
    for row in files:
        kind = row.get("packagetype") if isinstance(row, dict) else None
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("invalid PyPI file type")
        if kind != "bdist_wheel":
            continue
        filename, yanked = row["filename"], row["yanked"]
        if not isinstance(filename, str) or not isinstance(yanked, bool):
            raise ValueError("invalid wheel listing")
        if not yanked:
            wheels.append(filename)
    return wheels


def _wheel_tags(filename: str) -> tuple[set[str], ...] | None:
    stem = filename.removesuffix(".whl")
    prefix, *tags = stem.rsplit("-", 3)
    if stem == filename or "-" not in prefix or len(tags) != 3:
        return None
    if not all(_WHEEL_TAG.fullmatch(tag) for tag in tags):
        return None
    return tuple(set(tag.split(".")) for tag in tags)


def _wheel_matches(tags: tuple[set[str], ...], accepted: list[str]) -> bool:
    return any(all(part in options for part, options in zip(tag.split("-"), tags, strict=True))
               for tag in accepted)


def check_pypi_wheel(text: str, project: str, target: dict) -> dict:
    """Compare a PyPI release's published, unyanked wheels with accepted target tags."""
    accepted = target.get("wheel_tags")
    if not accepted:
        return {"status": "unverified", "reason": "target has no wheel tags"}
    files = _files(text, project, target["version"])
    if files is None:
        return {"status": "unverified", "reason": "evidence is not a matching PyPI release response"}
    try:
        for wheel in _available_wheels(files):
            tags = _wheel_tags(wheel)
            if tags is None:
                raise ValueError("invalid wheel filename")
            if _wheel_matches(tags, accepted):
                return {"status": "supported", "reason": "published wheel matches a target tag",
                        "observed": wheel}
    except (TypeError, KeyError, ValueError):
        return {"status": "unverified", "reason": "invalid file listing in PyPI release response"}
    return {"status": "contradicted", "reason": "release publishes no unyanked wheel matching the target tags"}
