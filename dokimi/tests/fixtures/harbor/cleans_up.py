# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Simulate a Harbor trial that needs a moment to clean up on SIGTERM."""

import signal
import sys
import time
from pathlib import Path

trial = Path(sys.argv[-1])

def clean_up(*_):
    time.sleep(0.2)  # timing-ok: stand in for Harbor removing the trial container
    (trial / "removed").write_text("yes")
    raise SystemExit(143)

signal.signal(signal.SIGTERM, clean_up)
print("trial running", flush=True)
(trial / "up").write_text("u")
signal.pause()
