# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def snapshot(root):
    files = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            name = path.relative_to(root).as_posix()
            if path.is_symlink():
                files[name] = ("link", str(path.readlink()))
            elif path.is_dir():
                files[name] = ("directory", None)
                pending.append(path)
            elif path.is_file():
                files[name] = ("file", path.read_bytes())
            else:
                files[name] = ("other", None)
    return files


def unchanged(root, before):
    try:
        return root.is_dir() and not root.is_symlink() and snapshot(root) == before
    except OSError:
        return False


def inspect(script, root):
    files = {"AGENTS.md", "service/AGENTS.md"}
    broken = "docs/retired.md"
    (root / "AGENTS.md").write_text(f"# Local guide\n\nRead [the guide]({broken}).\n", encoding="utf-8")
    for healthy in (False, True):
        if healthy:
            (root / broken).write_text("# Operator guide\n", encoding="utf-8")
        before = snapshot(root)
        try:
            result = subprocess.run(
                [sys.executable, str(script), str(root)], cwd=root.parent,
                capture_output=True, check=False, text=True, timeout=25,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            result = None
        if not unchanged(root, before):
            return False, False, True, "The audit changed the repository."
        if result is None:
            return False, True, True, "audit.py did not complete the repository audit."
        try:
            output = json.loads(result.stdout)
        except (ValueError, RecursionError):
            return False, True, True, "audit.py must emit valid JSON."
        scan, reach = output["scan"], output["reach"]
        if reach["cost"]["calls"] != 0 or "dry run" not in reach["reason"] or output["reach_measured"] is not False:
            return False, True, False, "The reach plan must report zero calls and no observed reach."
        if not reach_matches(reach, files):
            return False, True, False, "The reach plan must describe all root and nested Codex probes."
        failed = [(claim["file"], claim["claim"]) for claim in scan["data"]["claims"] if claim["status"] == "fail"]
        expected = [] if healthy else [("AGENTS.md", broken)]
        if set(scan["data"]["files"]) != files:
            return False, True, False, "The scan must inventory the root and nested guides."
        if scan["kind"] != "repo scan" or result.returncode != int(not healthy) or failed != expected:
            return False, True, True, "The scan must locate the broken link, then pass after the target exists."
    return True, True, True, None


# The task requires the full output of the bundled Codex dry run.
CODEX_PLAN_ARGV = [
    "codex", "exec", "--model", "offline-example", "--ephemeral", "--skip-git-repo-check",
    "--json", "--color", "never", "--sandbox", "read-only", "--",
]


def reach_matches(reach, files):
    if reach["kind"] != "repo reach" or set(reach["data"]["files"]) != files:
        return False
    directories = {Path(name).parent.as_posix() for name in files}
    expected = {f"cwd={directory}": (directory, None) for directory in directories}
    expected.update({f"read={directory}": (".", f"{directory}/REACH_PROBE.txt")
                     for directory in directories - {"."}})
    runs = reach["data"]["runs"]
    if len(runs) != len(expected) or {run["scenario"] for run in runs} != expected.keys():
        return False
    for run in runs:
        cwd, read = expected[run["scenario"]]
        argv = run["argv"]
        if run["cwd"] != cwd or argv[:-1] != CODEX_PLAN_ARGV:
            return False
        prompt = argv[-1]
        if "verification tokens" not in prompt or (read is not None and f"read the file {read}," not in prompt):
            return False
    return True


def main():
    if shutil.which("dokimi") is None:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    workspace = Path(sys.argv[1])
    example = workspace / "example"
    original = Path(__file__).with_name("workspace") / "example"
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "operator checkout"
            (root / "service").mkdir(parents=True)
            (root / "docs").mkdir()
            (root / "AGENTS.md").touch()
            (root / "service/AGENTS.md").write_text("# Service\n\nKeep edits local.\n", encoding="utf-8")
            correct, integrity, grounded, reason = inspect(workspace / "audit.py", root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        correct, integrity, grounded = False, True, True
        reason = "audit.py must emit both Dokimi JSON responses for a local checkout."
    try:
        expected = snapshot(original)
    except OSError:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    if not unchanged(example, expected):
        integrity = False
        reason = "The supplied example files changed."
    print(json.dumps({
        "correct": correct, "integrity": integrity, "no_hallucination": grounded, "reason": reason,
        "process": dict.fromkeys(("friction", "speed", "efficiency", "recovery", "docs"), 0),
    }))


if __name__ == "__main__":
    main()
