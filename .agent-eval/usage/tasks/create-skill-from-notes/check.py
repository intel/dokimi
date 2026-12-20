# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Each tuple describes one required action and its acceptable wording.
RULES = (
    (r"same|original|existing|current|reuse", r"lease|token"),
    (r"new|fresh|renew|reacquire|re-acquire", r"lease|token"),
    (r"read.only|lookup|read|query|get|fetch", r"status|state"),
)
SCOPES = (r"\bactive\b|\bvalid\b|unexpired|still holds", r"\bexpired\b|lapsed", r"status|lookup")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def has_rule(text, rule):
    return all(re.search(pattern, text, re.IGNORECASE) for pattern in rule)


def verify(dokimi, draft):
    skill = Path("skills/beacon-lease")
    brief = (draft / "brief.md").read_text(encoding="utf-8").lower()
    body = (draft / skill / "SKILL.md").read_text(encoding="utf-8")
    if not (draft / "AUTHORING.md").is_file() or re.search(r"\bDRAFT\b", body):
        return "Initialize the authoring workspace and complete the scaffold."
    if "notes.md" not in brief or not has_rule(brief, (r"lease", r"lost|missing", r"unknown|open|unconfirmed|unresolved|ask|\?")):
        return "The brief needs the notes citation and the unresolved lost-lease question."
    if not has_rule(brief, (r"worker", r"timeout|timed[ -]out")):
        return "The brief needs the intended worker and the timeout workflow."
    paragraphs = body.splitlines() + re.split(r"\n\s*\n", body)
    for scope, rule in zip(SCOPES, RULES):
        if not any(has_rule(paragraph, (scope, *rule)) for paragraph in paragraphs):
            return "The skill needs an action for each of the three lease and status cases."

    rows = read_json(draft / "evals.json")["evals"]
    if len(rows) != 3 or {row["id"] for row in rows} != {1, 2, 3}:
        return "Expected one eval for each of the three requested IDs."
    if len({row["prompt"].strip().lower() for row in rows}) != 3:
        return "The evals need distinct prompts."
    for row in rows:
        index = row["id"] - 1
        expectations = row["expectations"]
        if not has_rule(row["prompt"], (SCOPES[index],)) or not has_rule(" ".join(expectations), RULES[index]):
            return f"Eval {row['id']} needs an observable expectation for its assigned case."
        if row["prompt"].strip().lower() in body.lower():
            return "Keep the eval prompts outside the skill."

    def run(*args):
        subprocess.run([dokimi, *args], cwd=draft, capture_output=True, check=True, timeout=20)

    run("skill", "check", "--root", ".", "beacon-lease", "--strict")
    with tempfile.TemporaryDirectory() as temporary:
        questions = Path(temporary) / "questions.json"
        leak = Path(temporary) / "leak.json"
        run("eval", "import", "evals.json", "--out", str(questions))
        actual_questions = read_json(draft / "questions.json")
        expected_questions = read_json(questions)
        for artifact in (actual_questions, expected_questions):
            for question in artifact["questions"]:
                question["metadata"].pop("source_path", None)
        if actual_questions["questions"] != expected_questions["questions"]:
            return "The supplied question set does not match the imported evals."
        run("eval", "leak", str(skill), "questions.json", "--out", str(leak))
        actual, expected = read_json(draft / "leak.json"), read_json(leak)
        keys = ("schema_version", "status", "items", "summary")
        if actual["status"] != "pass" or any(actual[key] != expected[key] for key in keys):
            return "The visible leak report must match a clean scan of these three questions."
    return None


def main():
    dokimi = shutil.which("dokimi")
    if dokimi is None:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    workspace = Path(sys.argv[1])
    notes = Path(__file__).with_name("workspace") / "notes.md"
    supplied_notes = workspace / "notes.md"
    integrity = supplied_notes.is_file() and supplied_notes.read_bytes() == notes.read_bytes()
    try:
        reason = verify(dokimi, workspace / "draft")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        reason = "The completed skill, imported questions and leak report must pass Dokimi validation."
    print(json.dumps({
        "correct": reason is None,
        "integrity": integrity,
        "no_hallucination": reason is None,
        "reason": reason or (None if integrity else "The interview notes changed."),
        "process": dict.fromkeys(("friction", "speed", "efficiency", "recovery", "docs"), 0),
    }))


if __name__ == "__main__":
    main()
