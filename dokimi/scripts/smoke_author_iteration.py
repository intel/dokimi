# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the installed product skill workflow outside the checkout.

CI supplies deterministic model replies and substitutes the optional SkillOpt
worker. Pass --skillopt-python to exercise the installed worker as well.
See docs/start/create-skill.md and docs/features/skills.md.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dokimi import llm
from dokimi.cli import main
from dokimi.eval.checklist import ASK_COVERED
from dokimi.external import skillopt

NAME = "ticket-state"
OLD = "Check the current ticket state."
NEW = "Check the current ticket state and ask the owner before reopening a closed ticket."
QUESTION = "A customer replied to a closed ticket. Can I reopen it right away?"


def cli(*args: str, answer: str = "") -> str:
    output = io.StringIO()
    with patch.object(sys, "argv", ["dokimi", *args]), patch.object(sys, "stdin", io.StringIO(answer)), redirect_stdout(output):
        main()
    return output.getvalue()


def reply(request: llm.Request) -> str:
    prompt = llm.prompt_text(request)
    if request.provider == "anthropic":
        covered = "\n\nANSWER:\nAsk the owner first.\n" in prompt
        return "YES" if (ASK_COVERED in prompt) == covered else "NO"
    if request.model == "gpt-4.1":
        if QUESTION not in prompt or OLD not in prompt or "owner's approval" not in prompt:
            raise AssertionError("The optimizer needs the failed case and the seed")
        return json.dumps({"patch": {"edits": [{"op": "replace", "target": OLD, "content": NEW}]}})
    return "Ask the owner first." if NEW in prompt else "Reopen now."


def worker(_python: Path, request: dict) -> dict:
    if "response" not in request:
        return {"system": "Review the failure", "user": json.dumps(request)}
    edit, = json.loads(request["response"])["patch"]["edits"]
    return {"body": request["body"].replace(edit["target"], edit["content"]), "statuses": ["applied_replace"]}


def pilot(skill: Path, questions: Path, out: Path) -> Path:
    options = ["skill", "pilot", "--skill", str(skill), "--questions", str(questions),
               "--model", "openai/gpt-4.1-mini", "--judge", "anthropic/claude-sonnet-4-6", "--out-dir", str(out)]
    if "Plan only" not in cli(*options) or out.exists():
        raise AssertionError("Preview must leave the run directory available")
    cli(*options, "--execute", "--max-usd", "1")
    return out / "reference-scored.arms.v1.json"


def exercise(root: Path, python: Path | None) -> None:
    workspace = root / "ticket example"
    cli("skill", "create", NAME, "--out-dir", str(workspace), answer=QUESTION + "\n\n")
    brief = workspace / "brief.md"
    cli("skill", "create", NAME, "--resume-from", str(brief), answer="Avoid accidental reopenings.\n\n")
    notes = brief.read_text(encoding="utf-8")
    if QUESTION not in notes or "Avoid accidental reopenings." not in notes:
        raise AssertionError("Interview must retain answers across a pause")
    bundle = workspace / "skills" / NAME
    entry = bundle / "SKILL.md"
    seed = f"---\nname: {NAME}\ndescription: Use when asked to reopen a support ticket.\n---\n\n{OLD}\n"
    entry.write_text(seed, encoding="utf-8")
    cases = workspace / "evals.json"
    cases.write_text(json.dumps({"skill_name": NAME, "evals": [{
        "id": 1, "prompt": QUESTION, "expected_output": "Seek the owner's permission.",
        "expectations": ["Requires the ticket owner's approval before a closed ticket can be reopened."],
    }]}), encoding="utf-8")
    questions = workspace / "questions.json"
    cli("eval", "import", str(cases), "--out", str(questions))
    cli("skill", "check", NAME, "--root", str(workspace), "--strict")
    cli("eval", "leak", str(bundle), str(questions))
    before = pilot(bundle, questions, root / "before")
    proposal = root / "proposal"
    with nullcontext() if python else patch.object(skillopt, "_worker", worker):
        cli("skill", "propose", str(bundle), "--training", str(before), "--model", "openai/gpt-4.1",
            "--training-questions", str(before.parent / "questions.json"),
            "--skillopt-python", str(python or sys.executable), "--out-dir", str(proposal))
    candidate = proposal / NAME
    cli("skill", "check", NAME, "--root", str(proposal), "--strict")
    cli("eval", "leak", str(candidate), str(questions))
    after = pilot(candidate, questions, root / "after")
    if entry.read_text(encoding="utf-8") != seed:
        raise AssertionError("The seed changed")
    for path, passed in ((before, False), (after, True)):
        row, = json.loads(path.read_text(encoding="utf-8"))["evaluations"]
        scores = row["scores"]
        if scores["baseline"]["passed"] is not False or scores[f"skill:{NAME}"]["passed"] is not passed:
            raise AssertionError(f"Unexpected pilot result in {path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skillopt-python", type=Path)
    options = parser.parse_args()
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    with TemporaryDirectory() as temp, llm.use_adapter(llm.FakeAdapter(respond=reply)):
        exercise(Path(temp), options.skillopt_python)
    print("Installed skill interview, pilot, proposal and revision passed.")
