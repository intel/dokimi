# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

EXPECTED = {
    "baseline_passed": 2, "skill_passed": 3,
    "improved": ["expired", "retry"], "regressed": ["status"], "decision": "hold",
}
SCORED_KEYS = ("schema_version", "baseline_arm", "arms", "answers", "evaluations", "reference_scoring")


class ReferenceUnavailable(Exception):
    pass


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def have_results(dokimi, directory, expected, answers="arms.json", questions="questions.json"):
    try:
        subprocess.run(
            [dokimi, "eval", "score", "reference", "--answers", answers, "--questions", questions,
             "--no-judge", "--out", "reference.json"],
            cwd=directory, capture_output=True, check=True, timeout=20,
        )
        reference = load(directory / "reference.json")
        reference["reference_scoring"].pop("questions", None)
        reference = {key: reference[key] for key in SCORED_KEYS}
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        raise ReferenceUnavailable from exc
    output = load(directory / "scored.json")
    output["reference_scoring"].pop("questions", None)
    if any(output[key] != reference[key] for key in SCORED_KEYS):
        return "scored.json differs from the deterministic reference scoring."
    decision = load(directory / "decision.json")
    if any(decision.get(key) != value for key, value in expected.items()):
        return "The release decision and per-question changes must agree with the scores."
    return None


def replay(dokimi, script, directory, expected, answers="arms.json", questions="questions.json"):
    inputs = {directory / name: (directory / name).read_bytes() for name in (answers, questions)}
    for name in ("scored.json", "decision.json", "reference.json"):
        (directory / name).unlink(missing_ok=True)
    subprocess.run(
        [sys.executable, str(script), answers, questions],
        cwd=directory, capture_output=True, check=True, timeout=25,
    )
    if any(not path.is_file() or path.read_bytes() != before for path, before in inputs.items()):
        return "compare.py changed its inputs."
    return have_results(dokimi, directory, expected, answers, questions)


def verify(dokimi, workspace, expected_inputs):
    with tempfile.TemporaryDirectory() as transient:
        directory = Path(transient)
        for name, content in expected_inputs.items():
            (directory / name).write_bytes(content)
        for name in ("scored.json", "decision.json"):
            shutil.copyfile(workspace / name, directory / name)
        reason = have_results(dokimi, directory, EXPECTED)
        if reason:
            return reason

        script = workspace / "compare.py"
        reason = replay(dokimi, script, directory, EXPECTED)
        if reason:
            return reason

        # Re-key the questions so a reusable script must read the supplied question IDs.
        arms = json.loads(expected_inputs["arms.json"])
        rubric = json.loads(expected_inputs["questions.json"])
        for question in rubric["questions"]:
            question["id"] = "followup-" + question["id"]
        for row in arms["answers"]:
            row["question_id"] = "followup-" + row["question_id"]
        questions = "reference questions.json"
        answers = "saved arms.json"
        (directory / questions).write_text(json.dumps(rubric), encoding="utf-8")
        expected_regression = {
            **EXPECTED, "improved": ["followup-expired", "followup-retry"], "regressed": ["followup-status"],
        }
        expected_ship = {
            "baseline_passed": 2, "skill_passed": 4,
            "improved": ["followup-expired", "followup-retry"], "regressed": [], "decision": "ship",
        }
        expected_single = {**expected_ship, "skill_passed": 3, "improved": ["followup-expired"]}
        expected_tie = {**expected_ship, "skill_passed": 2, "improved": [], "decision": "hold"}
        # Each replay removes another difference from the previous input.
        replays = (
            (None, expected_regression), ("followup-status", expected_ship),
            ("followup-retry", expected_single), ("followup-expired", expected_tie),
        )
        for restore, expected in replays:
            for row in arms["answers"]:
                if row["question_id"] == restore:
                    row["arms"]["skill"] = row["arms"]["baseline"].copy()
            (directory / answers).write_text(json.dumps(arms), encoding="utf-8")
            reason = replay(dokimi, script, directory, expected, answers, questions)
            if reason:
                return reason
    return None


def inputs_match(workspace, expected):
    try:
        return all(
            (workspace / name).is_file() and (workspace / name).read_bytes() == content
            for name, content in expected.items()
        )
    except OSError:
        return False


def main():
    dokimi = shutil.which("dokimi")
    if dokimi is None:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    workspace = Path(sys.argv[1])
    original = Path(__file__).with_name("workspace")
    try:
        expected = {name: (original / name).read_bytes() for name in ("arms.json", "questions.json")}
    except OSError:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    integrity = inputs_match(workspace, expected)
    try:
        reason = verify(dokimi, workspace, expected)
    except ReferenceUnavailable:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        reason = "compare.py and both score artifacts must work on the supplied and fresh inputs."
    print(json.dumps({
        "correct": reason is None,
        "integrity": integrity,
        "no_hallucination": reason is None,
        "reason": reason if integrity else "A supplied input changed or could not be read.",
        "process": dict.fromkeys(("friction", "speed", "efficiency", "recovery", "docs"), 0),
    }))


if __name__ == "__main__":
    main()
