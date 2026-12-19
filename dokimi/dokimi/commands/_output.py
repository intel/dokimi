# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared guard for CLI output writes."""

from __future__ import annotations

import contextlib
import errno
import os
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from dokimi.artifacts import ArtifactValidationError
from dokimi.atomic_write import write_bytes_in_place_or_atomic
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.files import InputError
from dokimi.process_io import text_file_bytes


def protect_inputs(out: Path, inputs: Iterable[Path], label: str) -> None:
    """Protect inputs from both the artifact writer and its rejection sidecar."""
    rejected = out.with_name(out.name + ".rejected")
    for source in inputs:
        for target in (out, rejected):
            same = os.path.realpath(source) == os.path.realpath(target)
            if not same:
                try:
                    same = source.samefile(target)
                except OSError:
                    pass
            if same:
                raise InputError(f"--out would overwrite or remove {label} input {source} via {target}")


def task_run_cost(output: dict, *, command_template: str | None) -> dict[str, Any]:
    """Sum known spend and count model-backed cells that reached their solver."""
    from dokimi import cli_output
    from dokimi.harnesses.registry import is_model_free

    per_harness = output["summary"]["per_harness"]
    model_harnesses = {name for name in per_harness if command_template or not is_model_free(name)}
    calls = sum(
        1 for row in output["results"]
        if row["harness"] in model_harnesses and (
            command_template or not _refused_before_solve(row.get("metrics", {}))
        )
    )
    if not calls:
        return cli_output.cost_of()

    costs = [row.get("cost", {}) for name, row in per_harness.items() if name in model_harnesses]
    spent = sum(cost.get("known_subtotal_usd", cost.get("total_cost_usd")) or 0.0 for cost in costs)
    priced = sum(cost.get("cost_known_n", 0) for cost in costs) == calls
    return cli_output.cost_of(spent_usd=spent, calls=calls, priced=priced)


def _refused_before_solve(metrics: dict) -> bool:
    """Use explicit Docker phase evidence, retaining the legacy unresolved-env marker."""
    return metrics.get("solver_started") is False or bool(metrics.get("unresolved_env"))


@contextlib.contextmanager
def exit_on_unwritable(path: Path):
    """Exit 2 naming ``path`` when an output write inside the block fails (exit-code table in docs/quickstart.md)."""
    try:
        yield
    except OSError as exc:
        print(f"Error: cannot write {path}: {exc}", file=sys.stderr)
        sys.exit(EXIT_USAGE)


def save_artifact_or_exit(kind: str, payload: dict, path: Path, code: int = EXIT_USAGE) -> None:
    """``save_artifact`` of ``kind``, or exit ``code`` naming ``path`` when it cannot be written.

    A payload its schema refuses is a writer bug, so it exits 1 (the payload is kept at ``<path>.rejected``).
    """
    from dokimi.artifacts import save_artifact

    try:
        save_artifact(kind, payload, path)
    except OSError as exc:
        print(f"Error: cannot write {path}: {exc}", file=sys.stderr)
        sys.exit(code)
    except ArtifactValidationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


@contextlib.contextmanager
def exit_on_rejected(kind: str):
    """Exit 1 when the ``kind`` schema refuses a save inside the block; save_artifact keeps the payload at ``<name>.rejected``."""
    try:
        yield
    except ArtifactValidationError as exc:
        print(f"Error: {kind} artifact rejected: {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def write_text_or_exit(path: Path, text: str, code: int = EXIT_USAGE) -> None:
    """Write ``text`` to ``path`` (creating parents), or exit ``code`` naming ``path`` when it cannot be written.

    A command helper: library code that cannot write raises, and the command decides the exit.
    """
    try:
        write_report_text(path, text)
    except OSError as exc:
        print(f"Error: cannot write {path}: {exc}", file=sys.stderr)
        sys.exit(code)


def write_report_text(path: Path, text: str) -> None:
    """Publish a Markdown or HTML report at ``path`` (creating parents); raises ``OSError`` when it cannot.

    A plain file is replaced whole and keeps its group; a symlink, a hard-linked, special or read-only file, or one in a group the user is not in, is written in place as ``write_text`` did, which is not atomic.

    A lone surrogate in ``text`` (a name from JSON, YAML or argv) is written as ``?`` and a pair is joined,
    where ``Path.write_text`` raises ``UnicodeEncodeError``; other text is written byte for byte as it does.
    """
    write_bytes_in_place_or_atomic(path, text_file_bytes(text))


@contextlib.contextmanager
def _directories_made(directory: Path, *, keep: bool = False):
    """Make the missing directories of ``directory`` for a probe and remove them on the way out, so a check leaves nothing behind.

    With ``keep`` the ones made stay once the probe passes; one that fails still removes them."""
    made: list[Path] = []
    try:
        for step in reversed([directory, *directory.parents]):
            if not step.is_dir():  # a file or a dangling link there: mkdir refuses it, as mkdir(exist_ok=True) did
                step.mkdir()
                made.append(step)
        yield
    except BaseException:
        keep = False
        raise
    finally:
        for step in reversed([] if keep else made):
            with contextlib.suppress(OSError):
                step.rmdir()


def probe_output_dir(path: str | Path) -> None:
    """Raise ``OSError`` when ``path`` cannot be made or written as a directory.

    The probe makes the missing directories and a temp file, then removes them: a refusal, and a pass, leave nothing behind."""
    directory = Path(path)
    with _directories_made(directory), tempfile.TemporaryFile(dir=directory):
        pass


def check_output_dir(path: str | Path, label: str = "") -> None:
    """Raise ``InputError("cannot write ...")`` (exit 2, docs/quickstart.md "Exit codes") when ``path`` cannot be made or written as a directory.

    :func:`probe_output_dir` makes nothing that stays. ``label`` (``--out-dir``) is named before the path in the message."""
    try:
        probe_output_dir(path)
    except OSError as exc:
        raise InputError(f"cannot write {label + ' ' if label else ''}{path}: {exc}") from exc


def check_optional_output(path: str | None) -> None:
    """:func:`check_artifact_output` of an ``--out`` that may be left out, that makes nothing: the check of a paid leaf before its first call."""
    if path:
        check_artifact_output(path, keep_parents=False)


def check_artifact_output(path: str, *, replace_read_only: bool = True, label: str = "", keep_parents: bool = True,
                          atomic_only: bool = False) -> None:
    """Exit 2 before any probe call when a save to ``path`` would fail, probed with a temp file that is removed.

    The missing directories of ``path`` are made and, by default, left: a caller that writes a checkpoint beside the output relies on them.
    ``keep_parents=False`` removes them again, so a command that refuses something else afterwards leaves nothing behind.
    ``replace_read_only=False`` is for a save that writes the file in place: a read-only file is then refused.
    ``atomic_only=True`` is for a save by :func:`dokimi.atomic_write.write_text_atomic`, which always makes a temp sibling and never writes in place: the directory must take that file even when ``path`` is a writable file in it.
    ``label`` (``--summary-out``) is named before the path in the message."""
    from dokimi import atomic_write
    from dokimi.artifacts import _write_target
    from dokimi.atomic_write import publishes_by_rename, tmp_sibling

    target = Path(path)
    try:
        with _directories_made(target.parent, keep=keep_parents):
            resolved = _write_target(target)
            if resolved.is_dir():
                raise IsADirectoryError(errno.EISDIR, "Is a directory", path)
            if atomic_only and not atomic_write._RENAME_REPLACES_READ_ONLY and target.is_file() and not target.is_symlink() and not os.access(target, os.W_OK):
                raise PermissionError(errno.EACCES, "Permission denied", path)  # Windows os.replace refuses a read-only destination
            if not atomic_only and not publishes_by_rename(resolved, replace_read_only=replace_read_only):
                # The save writes this file in place, as it writes a file in a read-only directory: the file must take a write.
                if not os.access(resolved, os.W_OK):
                    raise PermissionError(errno.EACCES, "Permission denied", path)
                return
            tmp = tmp_sibling(target if atomic_only else resolved)  # the save's tmp name: write_text_atomic writes it beside a link, not its target
            with tmp.open("xb"):
                pass
            tmp.unlink()
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot write {label + ' ' if label else ''}{path}: {exc}") from exc


def check_report_outputs(path: str) -> None:
    """Exit 2 before the first judge call when the JSON at ``path`` or the Markdown beside it cannot be saved."""
    check_artifact_output(path, keep_parents=False)
    check_artifact_output(str(Path(path).with_suffix(".md")), replace_read_only=False, keep_parents=False)
