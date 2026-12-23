# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Simulate a Harbor trial that needs a moment to clean up on SIGTERM."""

import signal
import sys
import time
from pathlib import Path

trial = Path(sys.argv[-1])
terminate = {signal.SIGTERM}
signal.pthread_sigmask(signal.SIG_BLOCK, terminate)
print("trial running", flush=True)
(trial / "up").write_text("u")
signal.sigwait(terminate)
time.sleep(0.2)  # timing-ok: stand in for Harbor removing the trial container
(trial / "removed").write_text("yes")
raise SystemExit(143)
