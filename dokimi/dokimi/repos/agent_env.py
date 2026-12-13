# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The harness's environment inside the agent's container: what ``repo run`` cells and the sign-in check share."""

from __future__ import annotations

import os
from pathlib import Path

from .harness_profile import HarnessProfile

# Host values that mean nothing inside the image: the image's PATH and the per-run HOME win.
HOST_ONLY_ENV = frozenset({"PATH", "HOME", "SYSTEMROOT"})
# The host's library dirs, dropped too; a profile's own env_set value of one is kept.
HOST_LOADER_ENV = frozenset({"LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"})


def add_harness_env(profile: HarnessProfile, env: dict[str, str], config_dir: str) -> tuple[str, ...]:
    """Put the profile's environment in ``env``; return the names passed from the host by name only.

    Allow-listed host values (credentials among them) go by name only, never into ``env``; the rest are the
    framework's."""
    harness_env = profile.env(Path(config_dir)).resolve()
    dropped = HOST_ONLY_ENV | (HOST_LOADER_ENV - profile.env_set.keys())
    passed = tuple(k for k in profile.forwarded
                   if k in harness_env and k not in dropped and harness_env[k] == os.environ.get(k))
    env.update({k: v for k, v in harness_env.items() if k not in dropped and k not in passed})
    return passed
