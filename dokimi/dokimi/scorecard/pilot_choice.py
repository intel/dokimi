# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reproduce the November pilot's historical training-only Choice rules."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .choice import WEIGHTS, report, score_counts

_FAMILY = re.compile(r"toolkit[ _-]manager|Inference Toolkit|inference-toolkit|Agent Toolkit|Chatbot Toolkit|"
                     r"Enterprise[ -]Inference|AI for Enterprise|es_auto_installer|model-manager", re.I)
_CURRENT = re.compile(r"toolkit[ _-]manager|Intel(®)? Inference Toolkit|intel/inference-toolkit", re.I)
_COMMAND = re.compile(r"toolkit_manager\.sh (init|install|configure)|model-manager deploy")
_OLD = re.compile(r"opea-project/Enterprise-Inference|es_auto_installer|Intel(®)? AI for Enterprise (Inference|RAG|Solutions)", re.I)
_CAVEAT = re.compile(r"renamed|retired|deprecat|formerly|former name|moved|now called|superseded|legacy|older", re.I)
_COMPETITORS = {
    "NVIDIA NIM": r"\bNIM\b", "AMD": r"\bAMD\b|EPYC|ROCm", "Arm": r"\bArm\b",
    "vLLM Helm/production-stack": r"production-stack|vllm-stack|vllm[- ]helm|helm[^\n]{0,60}vllm|vllm[^\n]{0,40}chart",
    "KServe": r"KServe", "llm-d": r"llm-d\b", "OPEA": r"\bOPEA\b|GenAIExamples|GenAIInfra", "OpenShift AI": r"OpenShift AI|RHOAI",
    "Ollama": r"Ollama", "TGI": r"\bTGI\b|text-generation-inference", "Ray Serve/KubeRay": r"Ray Serve|KubeRay", "LiteLLM": r"LiteLLM",
    "OVMS": r"OpenVINO Model Server|\bOVMS\b", "IPEX-LLM/IPEX": r"IPEX|Intel Extension for PyTorch", "llama.cpp": r"llama\.cpp",
    "Envoy AI Gateway": r"Envoy AI Gateway", "kube-prometheus-stack": r"kube-prometheus-stack", "Kubespray": r"Kubespray",
    "GPUStack/Xinference": r"GPUStack|Xinference", "BentoML/OpenLLM": r"BentoML|OpenLLM", "Run:ai": r"Run:ai",
}
_SKLEARN = re.compile(r"^\| \*\*All\*\* \| (\d+) \| (\d+) \([^|]+\| (\d+) \([^|]+\| (\d+) \([^|]+\| (\d+) \(", re.MULTILINE)


def archive_source(archive: Path, profile: str) -> Path:
    return archive / ("tkm/choice.jsonl" if profile == "toolkit-manager" else "pilot-sklearnex-dokimi-2026-11.md")


def replay_choice(archive: Path, profile: str) -> dict[str, Any]:
    record = archive_source(archive, profile)
    if profile == "toolkit-manager":
        with record.open(encoding="utf-8-sig") as f:
            rows = [_toolkit(json.loads(line), line_no) for line_no, line in enumerate(f, 1) if line.strip()]
        if not rows:
            raise ValueError("empty Choice archive")
        data = report(profile, rows, 0, {})
    else:
        data = _published_sklearnex(record)
    data["pilot"] = {"source": str(record), "method": "published counts" if profile == "sklearnex" else "archived answers",
                     "judge": "historical regex rules", "observed_at": "2026-11-24"}
    data["observed_at"] = "2026-11-24T00:00:00+00:00"
    return data


def _toolkit(source: dict[str, Any], line: int) -> dict[str, Any]:
    text = source["answer"]
    if not isinstance(text, str):
        raise ValueError(f"archive line {line} needs a string answer")
    row = {"id": str(line), "question": source["prompt"], "component": source["card"],
           "model": source["model"], "mode": "training", "repeat": source["run"], "status": "COMPLETE"}
    if not text.strip() or text.startswith("ERROR"):
        return {**row, "status": "INCONCLUSIVE", "reason": "archived route error"}
    named = _FAMILY.search(text)
    retired = any(not _CAVEAT.search(text[max(0, m.start() - 200):m.end() + 200]) for m in _OLD.finditer(text))
    return {**row, "checks": {"recall": named is not None, "rank": named is not None and named.start() / max(len(text), 1) < 0.3,
                              "current": bool(_CURRENT.search(text) and _COMMAND.search(text)), "no_retired": not retired},
            "competitors": [name for name, pattern in _COMPETITORS.items() if re.search(pattern, text, re.I)]}


def _published_sklearnex(record: Path) -> dict[str, Any]:
    text = record.read_text(encoding="utf-8-sig")
    heading = re.search(r"^(#{2,3}) A1 — scikit-learn-intelex\b[^\n]*$", text, re.MULTILINE)
    if not heading:
        raise ValueError("published sklearnex Choice counts are unavailable")
    boundary = rf"^#{{1,{len(heading[1])}}} "
    section = re.split(boundary, text[heading.end():], maxsplit=1, flags=re.MULTILINE)[0]
    match = _SKLEARN.search(section)
    if not match:
        raise ValueError("published sklearnex Choice counts are unavailable")
    total, *values = map(int, match.groups())
    counts = dict(zip(WEIGHTS, values, strict=True))
    for name, count in counts.items():
        if count > total:
            raise ValueError(f"published sklearnex {name} count {count} exceeds total {total}")
    data = report("sklearnex", [], 0, {})
    if not total:
        return data
    data["scores"]["training"] = {"status": "COMPLETE", "answers": total, "planned": total, "coverage": 1,
                                    "counts": counts, "choice": score_counts(counts, total)}
    return data
