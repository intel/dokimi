# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Import the static release checks from a Sandbox v0.4 scanner result."""

import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from dokimi.files import InputError, read_json_input

_VERDICTS = {"PASS", "FAIL", "WARN", "NOT RUN", "INCONCLUSIVE"}


def import_release(scan_path: Path, manifest_path: Path, profile: str) -> dict[str, Any]:
    scan = read_json_input(scan_path)
    try:
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        return _convert(scan, manifest, profile, scan_path.name)
    except InputError:
        raise
    except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError, yaml.YAMLError):
        raise InputError("invalid Sandbox v0.4 scan or product manifest") from None


def _convert(scan: dict, manifest: dict, profile: str, source: str) -> dict[str, Any]:
    version = scan["scanner_version"]
    if not re.fullmatch(r"0\.4(?:\.\d+)?", version):
        raise InputError("expected a Sandbox v0.4 scanner result")
    product, manifest_product = scan["product"], manifest["product"]
    if not isinstance(product, str) or not isinstance(manifest_product, str):
        raise InputError("Sandbox scan and manifest product names must be strings")
    if product != manifest_product:
        raise InputError("Sandbox scan and manifest identify different products")
    matches = [entry for entry in manifest["profiles"] if entry["id"] == profile]
    if profile not in scan["profiles"] or len(matches) != 1:
        raise InputError("profile must occur in both the scan and the manifest")
    metadata = scan["profile_meta"].get(profile, {})
    eligible = matches[0].get("badge", True)
    if type(eligible) is not bool or metadata.get("badge", eligible) is not eligible:
        raise InputError("invalid or conflicting Sandbox badge eligibility")

    items = _release_items(scan, profile, source)
    actions = {}
    for action in range(1, 5):
        verdicts = {item["source_verdict"] for item in items if item["action"] == action}
        actions[str(action)] = _aggregate(verdicts)
        if not verdicts:
            items.append({"action": action, "item": "No Sandbox checks recorded",
                          "status": "INCONCLUSIVE", "reason": "no items declared"})
    observed = date.fromisoformat(metadata.get("date", scan["date"]))
    return {
        "product": product, "profile": profile, "items": items, "actions": actions,
        "badge_eligible": eligible, "source_version": version, "observed_at": f"{observed.isoformat()}T00:00:00Z",
    }


def _release_items(scan: dict, profile: str, source: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index, check in enumerate(scan["checks"]):
        action = check["action"]
        if type(action) is not int:
            raise ValueError("invalid action")
        if action not in range(1, 5) or check["profile"] not in (None, profile):
            continue
        verdict, name = check["verdict"], check["check"]
        if verdict not in _VERDICTS or not isinstance(name, str) or not name.strip():
            raise InputError("invalid Sandbox release check")
        items.append({
            "action": action, "item": name, "status": verdict if verdict in {"PASS", "FAIL"} else "INCONCLUSIVE",
            "source_verdict": verdict, "location": f"{source}#/checks/{index}",
        })

    return items


def _aggregate(verdicts: set[str]) -> str:
    if "FAIL" in verdicts:
        return "FAIL"
    if "PASS" in verdicts and verdicts <= {"PASS", "WARN"}:
        return "PASS"
    return "INCONCLUSIVE"
