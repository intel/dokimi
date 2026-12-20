# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from subprocess import run

run(["dokimi", "skill", "init", "beacon-lease", "--out-dir", "draft"], check=True)
