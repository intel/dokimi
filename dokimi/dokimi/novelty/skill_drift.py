# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check reviewed skill claims against a matrix of versioned evidence."""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from dokimi.files import InputError
from dokimi.novelty.grounding import help_identifiers
from dokimi.novelty.skill_drift_checks import check_http_exists, check_pypi_wheel
from dokimi.novelty.skill_drift_sources import EvidenceReader, evidence_digest, source_path
from dokimi.scorecard.release_sources import EvidenceError, read_source

STATUSES = ("supported", "contradicted", "unverified", "out_of_scope")
_DEPENDENCIES = ("general", "scoped", "adaptive", "unguarded")
_MISSING = object()


def input_paths(spec: dict, root: Path, base: Path, *,
                require_local: bool = False) -> tuple[dict[str, Path], list[Path]]:
    """Validate scope and locators, and determine which files the CLI must protect."""
    if not root.is_dir():
        raise InputError(f"--skill must be a skill directory: {root}")
    targets = spec["targets"]
    if spec["baseline"] not in targets:
        raise InputError(f"unknown baseline target {spec['baseline']!r}")
    claims = spec["claims"]
    return _claim_paths(claims, targets, root), _local_sources(targets, base, claims, require_local)


def _claim_paths(claims: dict, targets: dict, root: Path) -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for claim_id, claim in claims.items():
        unknown = set(claim.get("applies_to", ())) - targets.keys()
        if unknown:
            raise InputError(f"{claim_id}: unknown applicable targets {', '.join(sorted(unknown))}")
        expected = claim.get("check", {}).get("equals")
        if isinstance(expected, float) and not math.isfinite(expected):
            raise InputError(f"{claim_id}: JSON comparison must use a finite number")
        path = Path(claim["path"])
        if path.is_absolute() or ".." in path.parts or not (root / path).resolve().is_relative_to(root):
            raise InputError(f"{claim_id}: skill source must be a relative path inside {root}")
        paths[claim_id] = root / path
    return paths


def _applies(claim: dict, target_id: str) -> bool:
    return "applies_to" not in claim or target_id in claim["applies_to"]


def _local_sources(targets: dict, base: Path, claims: dict, require_local: bool) -> list[Path]:
    local: list[Path] = []
    for target_id, target in targets.items():
        for source_id, source in target["sources"].items():
            try:
                if path := source_path(source, base):
                    local.append(path)
                elif require_local and any(
                    _applies(claim, target_id) and claim.get("check", {}).get("source") == source_id
                    for claim in claims.values()
                ):
                    raise InputError("--out-dir requires --online for referenced remote sources")
            except (EvidenceError, InputError) as exc:
                raise InputError(f"{target_id}/{source_id}: {exc}") from exc
    return local


def _claims(spec: dict, paths: dict[str, Path]) -> dict:
    files: dict[Path, tuple[str, str]] = {}
    claims = {}
    for claim_id, claim in spec["claims"].items():
        path = paths[claim_id]
        if path not in files:
            try:
                text = read_source(str(path), path.parent)
            except EvidenceError as exc:
                raise InputError(f"{claim_id}: cannot read skill source {path}: {exc}") from exc
            files[path] = text, evidence_digest(text)
        text, digest = files[path]
        quote = claim["quote"]
        start = text.find(quote)
        if start == -1 or text.find(quote, start + 1) != -1:
            raise InputError(f"{claim_id}: quote must occur exactly once in {path}")
        line = text.count("\n", 0, start) + 1
        claims[claim_id] = {
            key: value for key, value in claim.items() if key not in {"path", "quote"}
        } | {"span": {"path": claim["path"], "quote": quote, "start_line": line,
                      "end_line": line + quote.count("\n") - quote.endswith("\n"), "sha256": digest}}
    return claims


def _verdict(status: str, reason: str) -> dict:
    return {"status": status, "reason": reason}


def _json_field(text: str, keys: list) -> object:
    try:
        value = json.loads(text)
        for key in keys:
            if isinstance(key, str) and isinstance(value, dict):
                value = value[key]
            elif isinstance(key, (int, float)) and isinstance(value, list):
                value = value[int(key)]
            else:
                return _MISSING
    except (ValueError, KeyError, IndexError, RecursionError):
        return _MISSING
    if isinstance(value, (list, dict)) or (isinstance(value, float) and not math.isfinite(value)):
        return _MISSING
    return value


def _evaluate(check: dict, text: str) -> dict:
    if "option" in check:
        if check["option"] in help_identifiers(text):
            return _verdict("supported", "option declared in CLI help")
        return _verdict("unverified", "option not declared in captured CLI help")
    if "json_path" in check:
        observed = _json_field(text, check["json_path"])
        if observed is _MISSING:
            return _verdict("unverified", "JSON path did not resolve to a scalar")
        expected = check["equals"]
        # JSON booleans and numbers are distinct even though Python equates True and 1.
        equal = expected == observed and isinstance(expected, bool) == isinstance(observed, bool)
        status = "supported" if equal else "contradicted"
        return _verdict(status, "JSON field matched" if equal else "JSON field differed") | {"observed": observed}

    supports = check["contains"] in text
    contradicts = "contradicts" in check and check["contradicts"] in text
    if supports and contradicts:
        return _verdict("unverified", "both supporting and contradicting literals were found")
    if supports:
        return _verdict("supported", "supporting literal found")
    if contradicts:
        return _verdict("contradicted", "contradicting literal found")
    return _verdict("unverified", "neither literal was found")


def _check_source(check: dict, target: dict, text: str | None, receipt: dict) -> dict:
    if "http_exists" in check:
        return check_http_exists(receipt)
    if text is None:
        return _verdict("unverified", receipt["error"])
    if project := check.get("pypi_wheel"):
        return check_pypi_wheel(text, project, target)
    return _evaluate(check, text)


def _target(target_id: str, target: dict, claims: dict, reader: EvidenceReader) -> dict:
    sources: dict[str, dict] = {}
    verdicts = {}
    for claim_id, claim in claims.items():
        if not _applies(claim, target_id):
            verdicts[claim_id] = _verdict("out_of_scope", "target outside declared applicability")
            continue
        check = claim.get("check")
        if not check:
            verdicts[claim_id] = _verdict("unverified", "no automated check declared")
            continue
        source_id = check["source"]
        source = target["sources"].get(source_id)
        if not source:
            verdicts[claim_id] = _verdict("unverified", "target has no declared source") | {"source": source_id}
            continue

        text, receipt = reader.read(source)
        sources[source_id] = {key: value for key, value in source.items() if key != "capture"} | receipt
        result = _check_source(check, target, text, receipt)
        verdicts[claim_id] = result | {"source": source_id}

    environment = {key: value for key, value in target.items() if key != "sources"}
    return environment | {"sources": sources, "verdicts": verdicts, "counts": _counts(verdicts.values())}


def _counts(verdicts: Iterable[dict]) -> dict[str, int]:
    counts = Counter(row["status"] for row in verdicts)
    return {status: counts[status] for status in STATUSES}


def _rate(count: int, total: int) -> float | None:
    return round(count / total, 4) if total else None


def audit(spec: dict, root: Path, paths: dict[str, Path], reader: EvidenceReader) -> dict:
    """Build a claim matrix from a validated specification and its skill paths."""
    claims = _claims(spec, paths)
    targets = {
        name: _target(name, target, claims, reader)
        for name, target in spec["targets"].items()
    }
    baseline = spec["baseline"]
    supported = [
        key for key, row in targets[baseline]["verdicts"].items()
        if row["status"] == "supported"
    ]
    for target in targets.values():
        counts = _counts(target["verdicts"][key] for key in supported)
        eligible = len(supported) - counts["out_of_scope"]
        target["retention"] = counts | {
            "eligible": eligible, "confirmed_rate": _rate(counts["supported"], eligible),
        }

    categories = Counter(claim["dependency"] for claim in claims.values())
    total = len(claims)
    dependent = total - categories["general"]
    dependency = {category: categories[category] for category in _DEPENDENCIES} | {
        "total": total, "dependent_rate": _rate(dependent, total),
        "unguarded_rate": _rate(categories["unguarded"], dependent),
    }
    return {"skill": str(root), "checked_at": datetime.now(timezone.utc).isoformat(),
            "claims": claims, "baseline": baseline, "targets": targets, "dependency": dependency}
