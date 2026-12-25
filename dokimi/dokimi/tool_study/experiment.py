# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Generate repo run patch arms from interface graphs and score their graded trials."""

from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath

from dokimi.artifacts import save_artifact
from dokimi.atomic_write import write_bytes_atomic
from dokimi.files import InputError, refuse_device
from dokimi.repos.workspace import PrepError, parse_arm

from .collect import collect_arm, read_batch
from .compare import optimize
from .interface_graph import check_graph, public_names, read_graph, variants
from .study_spec import CollectionSpec


def graph_spec(graph: dict, key: str, holdout: tuple[str, ...], controls: tuple[str, ...]) -> CollectionSpec:
    operations = check_graph(graph)
    if key not in operations:
        raise InputError(f"interface graph has no operation ID {key!r}")
    name, *aliases = public_names(operations[key])
    competitors = tuple(name for op in operations.values() if op["id"] != key for name in public_names(op))
    return CollectionSpec(graph["interface"], name, tuple(aliases), competitors, holdout, controls, key)


def _patch_path(path: str) -> str:
    relative = PurePosixPath(path)
    if (not relative.parts or relative.is_absolute() or ".." in relative.parts
            or any(ch in path for ch in ":\\\r\n\t\0")):
        raise InputError("--patch-path must be a repository-relative POSIX path without control characters")
    return relative.as_posix()


def _patch(old: bytes, new: bytes, path: str) -> bytes:
    name = path.encode("utf-8", errors="strict")
    lines = difflib.diff_bytes(difflib.unified_diff, old.splitlines(keepends=True), new.splitlines(keepends=True),
                               b"a/" + name + b"\t", b"b/" + name + b"\t")
    return b"".join(line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n" for line in lines)


def _graph_bytes(graph: dict) -> bytes:
    return (json.dumps(graph, indent=2, ensure_ascii=True) + "\n").encode("utf-8", errors="strict")


def write_variants(graph_path: Path, target: str, study: dict, out_dir: Path, patch_path: str | None) -> dict:
    try:
        refuse_device(graph_path)
        original = graph_path.read_bytes()
        graph = json.loads(original)
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f"{graph_path}: {exc}") from exc
    candidates = variants(graph, target, study)
    path = _patch_path(patch_path) if patch_path is not None else None
    return {label: _write_variant(out_dir, label, candidate, original, path) for label, candidate in candidates.items()}


def _write_variant(out_dir: Path, label: str, graph: dict, original: bytes, path: str | None) -> dict:
    content = _graph_bytes(graph)
    patch = _patch(original, content, path) if path is not None else None
    stem = f"{label}-{hashlib.sha256(patch or content).hexdigest()[:12]}"
    graph_path = out_dir / f"{stem}.json"
    try:
        save_artifact("tool_interface", graph, graph_path)
        result = {"graph": str(graph_path)}
        if patch is not None:
            patch_file = out_dir / f"{stem}.patch"
            write_bytes_atomic(patch_file, patch)
            spec = f"patch:{patch_file}"
            result.update(patch=str(patch_file), run_arm=spec, recorded_arm=str(parse_arm(spec)))
    except (OSError, PrepError) as exc:
        raise InputError(f"{out_dir}: {exc}") from exc
    return result


def optimize_batch(batch: Path, base_arm: str, base: CollectionSpec, variants_by_arm: list[tuple[str, Path]],
                   codes: list[int], trace_format: str | None, resource: str) -> dict:
    if base.operation_id is None:
        raise InputError("batch optimization requires a graph operation ID")
    cells = read_batch(batch)
    baseline = collect_arm(batch, cells, base_arm, base, codes, trace_format)
    candidates = []
    for arm, graph_path in variants_by_arm:
        spec = graph_spec(read_graph(graph_path), base.operation_id, base.holdout, base.controls)
        if spec.interface != base.interface:
            raise InputError(f"{graph_path}: candidate and baseline graph interfaces differ")
        candidates.append(collect_arm(batch, cells, arm, spec, codes, trace_format, check_tasks=False))
    return optimize(baseline, candidates, resource)
