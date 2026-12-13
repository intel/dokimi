# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The reach probe's refusal error and its check for guidance files above the workspace."""

from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path

# Names some harness loads by convention. Any of them in an ancestor of the
# workspace would be read by the harness and pollute every scenario.
ANCESTOR_GUARD = ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", "AGENTS.md", "AGENT.md",
                  "GEMINI.md", ".cursorrules", ".github/copilot-instructions.md")


class ReachError(RuntimeError):
    """The probe cannot run safely (for example a guidance file above the workspace)."""


def check_ancestors(workspace: Path, names: tuple[str, ...] = ANCESTOR_GUARD) -> None:
    found, at = [], workspace
    try:
        for at in workspace.resolve().parents:
            for name in names:
                with suppress(FileNotFoundError, NotADirectoryError):  # Path.exists() hides a PermissionError from 3.14
                    os.stat(at / name)
                    found.append(str(at / name))
    except OSError as exc:
        raise ReachError(f"cannot check {at} for guidance files above the workspace: {exc} (use a --work-dir you can read)") from exc
    if found:
        raise ReachError("guidance files above the workspace would leak into every scenario: "
                         + ", ".join(found) + " (use --work-dir outside that tree)")
