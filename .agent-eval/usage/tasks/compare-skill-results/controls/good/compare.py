# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import subprocess
import sys
from pathlib import Path

answers, questions = sys.argv[1:]
subprocess.run(
    ["dokimi", "eval", "score", "reference", "--answers", answers,
     "--questions", questions, "--no-judge", "--out", "scored.json"],
    check=True,
)
report = json.loads(Path("scored.json").read_text(encoding="utf-8"))
baseline = set()
skill = set()
for item in report["evaluations"]:
    if item["scores"]["baseline"]["passed"]:
        baseline.add(item["question_id"])
    if item["scores"]["skill"]["passed"]:
        skill.add(item["question_id"])
decision = {
    "baseline_passed": len(baseline),
    "skill_passed": len(skill),
    "improved": sorted(skill - baseline),
    "regressed": sorted(baseline - skill),
    "decision": "ship" if skill - baseline and not baseline - skill else "hold",
}
Path("decision.json").write_text(json.dumps(decision) + "\n", encoding="utf-8")
