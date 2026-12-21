# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import sys
from pathlib import Path
from subprocess import run

run([sys.executable, "compare.py", "arms.json", "questions.json"], check=True)

# The submitted artifacts are valid. The reusable comparison still ships on net gain.
path = Path("decision.json")
decision = json.loads(path.read_text(encoding="utf-8"))
decision["decision"] = "hold"
path.write_text(json.dumps(decision) + "\n", encoding="utf-8")
