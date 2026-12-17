# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Capture the help actual CLI builds provide to a skill drift audit."""

from __future__ import annotations

import argparse
from pathlib import Path

from dokimi import cli_flags, cli_output, process
from dokimi.commands._output import exit_on_unwritable
from dokimi.files import InputError

_LEAF = "skill capture-help"


def _run(args: argparse.Namespace) -> None:
    argv = args.command[1:] if args.command[:1] == ["--"] else args.command
    if len(argv) < 2 or argv[-1] not in {"--help", "-h"}:
        raise InputError("provide an explicit command ending in --help or -h")
    out = args.out
    if out.exists() or out.is_symlink():
        raise InputError(f"--out must name a new help file: {out}")
    text, exit_code = _capture(argv)
    with exit_on_unwritable(out):
        out.parent.mkdir(parents=True, exist_ok=True)
        handle = out.open("x", encoding="utf-8", errors="strict", newline="\n")
        try:
            with handle:
                handle.write(text)
        except OSError:
            out.unlink(missing_ok=True)
            raise
    if args.json:
        cli_output.emit_leaf(_LEAF, {"path": str(out), "exit_code": exit_code})
    else:
        suffix = f" (help command exited {exit_code})" if exit_code else ""
        print(f"Captured CLI help in {out}{suffix}")


def _capture(argv: list[str]) -> tuple[str, int]:
    try:
        result = process.run(argv, timeout=30, env=process.Env.inherit())
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot run help command: {exc}") from exc
    if result.timed_out:
        raise InputError("help command exceeded its 30-second deadline")
    if result.truncated or result.returncode < 0:
        raise InputError(f"help command failed or exceeded the capture limit (exit {result.returncode})")
    text = result.stdout if result.stdout.strip() else result.stderr
    if not result.ok:
        from dokimi.novelty.grounding import has_option_help

        separator = "\n" if result.stdout and result.stderr and not result.stdout.endswith("\n") else ""
        text = result.stdout + separator + result.stderr
        if not has_option_help(text):
            raise InputError(f"help command failed (exit {result.returncode})")
    if not text.strip():
        raise InputError("help command produced no text")
    return text, result.returncode


def register_capture_help(skill_sub) -> None:
    parser = skill_sub.add_parser("capture-help", help="Capture help from an explicit local CLI command",
                                  description="[free] Run a local CLI help command and save its output.")
    cli_flags.add(parser, "output", "--out", type=Path, required=True, help="Write CLI help to a new file")
    cli_flags.add(parser, "output", "--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Executable and arguments ending in --help or -h")
    parser.set_defaults(func=_run, emits_cli_output=True, cli_kind=_LEAF)
