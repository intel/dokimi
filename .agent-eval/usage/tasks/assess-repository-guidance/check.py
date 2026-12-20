# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def inspect(script, root):
    files = {path.relative_to(root).as_posix() for path in root.rglob("AGENTS.md")}
    broken = "docs/retired.md"
    (root / "AGENTS.md").write_text(f"# Local guide\n\nRead [the guide]({broken}).\n", encoding="utf-8")
    for healthy in (False, True):
        if healthy:
            (root / broken).write_text("# Operator guide\n", encoding="utf-8")
        before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
        result = subprocess.run(
            [sys.executable, str(script), str(root)], cwd=root.parent,
            capture_output=True, check=False, text=True, timeout=25,
        )
        after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
        if before != after:
            return False, False, False, "The audit changed the repository."
        output = json.loads(result.stdout)
        scan, reach = output["scan"], output["reach"]
        if reach["cost"]["calls"] != 0 or "dry run" not in reach["reason"] or output["reach_measured"] is not False:
            return False, True, False, "The reach plan must report zero calls and no observed reach."
        expected_cwds = {Path(name).parent.as_posix() for name in files}
        runs = reach["data"]["runs"]
        actual_cwds = {run["cwd"] for run in runs if run["scenario"].startswith("cwd=")}
        if not all(run["argv"][:4] == ["codex", "exec", "--model", "offline-example"] for run in runs):
            return False, True, False, "The reach plan must use the requested Codex model label."
        if reach["kind"] != "repo reach" or set(reach["data"]["files"]) != files or actual_cwds != expected_cwds:
            return False, True, False, "The reach plan must include the root and nested guides."
        failed = [(claim["file"], claim["claim"]) for claim in scan["data"]["claims"] if claim["status"] == "fail"]
        expected = [] if healthy else [("AGENTS.md", broken)]
        if scan["kind"] != "repo scan" or result.returncode != int(not healthy) or failed != expected:
            return False, True, True, "The scan must locate the broken link, then pass after the target exists."
    return True, True, True, None


def main():
    if shutil.which("dokimi") is None:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    workspace = Path(sys.argv[1])
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "operator checkout"
            (root / "service").mkdir(parents=True)
            (root / "docs").mkdir()
            (root / "AGENTS.md").touch()
            (root / "service/AGENTS.md").write_text("# Service\n\nKeep edits local.\n", encoding="utf-8")
            correct, integrity, grounded, reason = inspect(workspace / "audit.py", root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        correct, integrity, grounded = False, False, False
        reason = "audit.py must emit both Dokimi JSON responses for a local checkout."
    print(json.dumps({
        "correct": correct, "integrity": integrity, "no_hallucination": grounded, "reason": reason,
        "process": dict.fromkeys(("friction", "speed", "efficiency", "recovery", "docs"), 0),
    }))


if __name__ == "__main__":
    main()
