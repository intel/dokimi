# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import subprocess
import sys

repo = sys.argv[1]
scan = subprocess.run(
    ["dokimi", "repo", "scan", repo, "--json", "--fail-on=fail"],
    capture_output=True, check=False, text=True,
)
reach = subprocess.run(
    ["dokimi", "repo", "reach", repo, "--harness", "codex", "--model",
     "offline-example", "--dry-run", "--json"],
    capture_output=True, check=False, text=True,
)
print(json.dumps({
    "scan": json.loads(scan.stdout),
    "reach": json.loads(reach.stdout),
    "reach_measured": False,
}))
sys.exit(scan.returncode or reach.returncode)
