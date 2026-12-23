# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
from shutil import move
from subprocess import run

run(["dokimi", "skill", "init", "beacon-lease", "--out-dir", "draft"], check=True)
draft = Path("draft")
for name in ("brief.md", "evals.json"):
    move(name, draft / name)
move("SKILL.md", draft / "skills/beacon-lease/SKILL.md")
run(["dokimi", "eval", "import", "evals.json", "--out", "questions.json"], cwd=draft, check=True)
run(["dokimi", "eval", "leak", "skills/beacon-lease", "questions.json", "--out", "leak.json"], cwd=draft, check=True)
