# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run the bounded Dokimi models and check the exact expected counterexamples."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
FORMAL = PROJECT / "formal"
CHECKS = {
    "ArmsRun": {
        "ArmsRun": None,
        "ArmsRun3x3": None,
        "ArmsRunCompletionOrder": "PublishedRowsFollowInput",
    },
    "ArmsResume": {
        "ArmsResume": None,
        "ArmsResumeTrustFingerprint": "CompatibleResume",
    },
    "ArtifactPublication": {
        "ArtifactPublication": None,
        "ArtifactPublicationRejectedRace": "LatestRejectionSurvives",
        "ArtifactPublicationInPlace": "ReaderAlwaysSeesWhole",
    },
    "RunComparison": {
        "RunComparison": None,
        "RunComparisonIgnoreRubric": "OnlyComparableAccepted",
    },
    "ExecutableTask": {
        "ExecutableTask": None,
        "ExecutableTaskStartLeak": "RemovalAttempted",
    },
}


def check(java: str, jar: Path, module: str, config: str, invariant: str | None) -> bool:
    with tempfile.TemporaryDirectory(prefix="dokimi-tlc-") as states:
        command = [
            java, "-Xmx2g", "-XX:+UseParallelGC", "-cp", str(jar), "tlc2.TLC",
            "-metadir", states, "-workers", "1", "-noGenerateSpecTE",
            "-config", f"{config}.cfg", f"{module}.tla",
        ]
        result = subprocess.run(command, cwd=FORMAL, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120, check=False)
    if invariant is None:
        passed = result.returncode == 0
    else:
        passed = result.returncode == 12 and f"Invariant {invariant} is violated." in result.stdout
    details = (f"expected violation of {invariant}" if invariant
               else next((line for line in result.stdout.splitlines() if line[:1].isdigit()
                          and "distinct states found" in line), "passed"))
    print(f"{config}: {details}" if passed else f"{config}: FAILED", flush=True)
    if not passed:
        print(result.stdout, result.stderr, file=sys.stderr)
    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar", type=Path, default=os.environ.get("TLA2TOOLS_JAR"))
    args = parser.parse_args()
    if args.jar is None or not args.jar.is_file():
        parser.error("download tla2tools.jar and set TLA2TOOLS_JAR or pass --jar")
    java = shutil.which("java")
    if java is None:
        parser.error("Java 11 or newer must be on PATH")
    declared = {f"{config}.cfg" for variants in CHECKS.values() for config in variants}
    found = {path.name for path in FORMAL.glob("*.cfg")}
    if declared != found:
        parser.error(f"update CHECKS for configuration changes: {sorted(declared ^ found)}")
    results = [
        check(java, args.jar.resolve(), module, config, invariant)
        for module, variants in CHECKS.items() for config, invariant in variants.items()
    ]
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
