# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A folder of a skill that a check's walk cannot list (#1209).

The command, content and script checks walk a skill's files; a folder they cannot list (mode ``0o111``, non-root)
is not read, so its files are not checked. Each check records it with :func:`recorder`, and the review gives it as one
``bundle-file-unchecked`` note (:func:`note_unchecked`), never as a smaller tree that reads as checked.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional

from .findings import Finding


LISTING_FAILED = "cannot be listed"  # in the error of a row whose folder, or one inside it, the walk could not list


def is_listing_failure(exc: Exception) -> bool:
    """Whether *exc* is an ``OSError`` that names a directory: the skill's folder, or one inside it, cannot be listed."""
    if isinstance(exc, OSError) and exc.filename is not None:
        try:
            return Path(str(exc.filename)).is_dir()
        except OSError:  # the stat that tells a folder from a file failed as well: the error stands
            return False
    return False


def load_error_text(exc: Exception) -> str:
    """The error of a skill that failed to load: for a listing failure (:func:`is_listing_failure`), the folder and
    :data:`LISTING_FAILED`; else ``str(exc)``. The row's ``unlisted`` flag, not this text, makes it a failed load."""
    if is_listing_failure(exc):
        assert isinstance(exc, OSError)
        return f"{exc.filename} {LISTING_FAILED} ({exc.strerror})"
    return str(exc)


def recorder(skill_dir: Path, folders: Optional[list[str]]) -> Callable[[OSError], None]:
    """An ``os.walk`` ``onerror`` that appends the folder, relative to *skill_dir*, to *folders* (when given)."""

    def record(exc: OSError) -> None:
        if folders is None:
            return
        folders.append(Path(str(exc.filename)).relative_to(skill_dir).as_posix())  # os.walk also reports its top, as "."

    return record


def _reason(check: str, folders: list[str]) -> str:
    names = ", ".join(sorted(folders))
    return f"the {check} check did not read {names}: {'the folder' if len(folders) == 1 else 'each folder'} cannot be listed"


def note_unchecked(findings: list[Finding], **unlisted: list[str]) -> None:
    """Add to *findings* the ``bundle-file-unchecked`` note for each check (``command``, ``content``, ``script``)
    whose folders in *unlisted* are not empty. A note of that code already there (the unreferenced check's, for a
    folder it cannot list either) takes the reasons after its own, so a row carries one."""
    reasons = [_reason(check, folders) for check, folders in unlisted.items() if folders]
    if not reasons:
        return
    text = "; ".join(reasons)
    for index, finding in enumerate(findings):
        if finding.code == "bundle-file-unchecked":
            findings[index] = replace(finding, message=f"{finding.message}; {text}")
            return
    findings.append(Finding("note", "bundle-file-unchecked", text))
