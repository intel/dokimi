# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read and archive the evidence used by a skill drift audit."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from dokimi.atomic_write import write_json_atomic
from dokimi.files import InputError
from dokimi.scorecard.release_sources import EvidenceError, read_http_source, read_source, source_url


def evidence_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def source_path(source: dict, base: Path) -> Path | None:
    location = source["location"]
    remote = source_url(location)
    if "origin" in source and not source_url(source["origin"]):
        raise InputError("origin must be an HTTP(S) URL")
    if remote and "capture" in source:
        raise InputError("capture metadata requires a local evidence path")
    return None if remote else base / location


class EvidenceReader:
    def __init__(self, base: Path, *, online: bool):
        self._base = base
        self._online = online
        self._cache: dict[str, tuple[str | None, dict]] = {}

    def read(self, source: dict) -> tuple[str | None, dict]:
        capture = source.get("capture", {})
        if "error" in capture:
            return None, capture
        location = source["location"]
        if location not in self._cache:
            self._cache[location] = self._read(location)
        text, receipt = self._cache[location]
        if capture and capture["sha256"] != receipt.get("sha256"):
            return None, {"error": receipt.get("error", "snapshot digest does not match the manifest")}
        return text, receipt | capture

    def _read(self, location: str) -> tuple[str | None, dict]:
        remote = source_url(location)
        if remote and not self._online:
            return None, {"error": "remote source requires --online"}
        try:
            text, status = read_http_source(location) if remote else (read_source(location, self._base), None)
        except EvidenceError as exc:
            return None, {"error": str(exc)} | _status(exc.http_status)
        text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        return text, {"sha256": evidence_digest(text)} | _status(status)

    def write_snapshot(self, out: Path, spec: dict, audit: dict) -> None:
        """Write a replay manifest and the unique bodies read by an audit."""
        out.mkdir(parents=True, exist_ok=False)
        try:
            targets = {}
            for name, target in spec["targets"].items():
                used = audit["targets"][name]["sources"]
                sources = {key: self._archive(out, target["sources"][key]) for key in used}
                targets[name] = target | {"sources": sources}
            manifest = spec | {"targets": targets}
            write_json_atomic(out / "manifest.json", manifest)
        except BaseException:
            shutil.rmtree(out, ignore_errors=True)
            raise

    def _archive(self, out: Path, source: dict) -> dict:
        text, receipt = self.read(source)
        location = "unavailable.txt" if text is None else f"{receipt['sha256']}.txt"
        if text is not None and not (out / location).exists():
            (out / location).write_text(text, encoding="utf-8", errors="surrogatepass", newline="\n")
        result = {"location": location, "capture": receipt}
        origin = source.get("origin", source["location"])
        if source_url(origin):
            result["origin"] = origin
        return result


def _status(status: int | None) -> dict:
    return {} if status is None else {"http_status": status}
