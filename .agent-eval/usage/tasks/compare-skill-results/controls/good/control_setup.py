# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import sys
from subprocess import run

run([sys.executable, "compare.py", "arms.json", "questions.json"], check=True)
