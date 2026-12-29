# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Create a workspace for authoring and evaluating an Agent Skill."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from importlib.resources import files
from pathlib import Path

from dokimi import cli_output
from dokimi.files import InputError

# The package's own license comment, which the owner's workspace files must not carry.
_LICENSE_COMMENT = re.compile(r"<!--\nCopyright \(C\) \d{4} Intel Corporation\n"
                              r"SPDX-License-Identifier: Apache-2\.0\n-->\n\n")


def register_init(skill_sub) -> None:
    """Add the offline `skill init` command."""
    parser = skill_sub.add_parser(
        "init", help="Create a skill authoring workspace from local templates",
        description="Start a product skill locally with a draft SKILL.md, an empty eval set and "
                    "an interview guide for you or your coding agent. No model calls.",
        epilog="Example: dokimi skill init parcelbridge --out-dir parcelbridge-workspace",
    )
    parser.add_argument("name", metavar="NAME", help="Skill name in lowercase letters, digits and single hyphens")
    parser.add_argument("--out-dir", required=True, type=Path, metavar="DIR",
                        help="New workspace directory under an existing parent")
    parser.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout")
    parser.set_defaults(func=cmd_skill_init, emits_cli_output=True, cli_kind="skill init")


def _write_workspace(out_dir: Path, content: dict[Path, str], skill_file: Path) -> None:
    try:
        out_dir.mkdir()
    except FileExistsError as exc:
        raise InputError(f"Workspace {out_dir} already exists. Choose a new --out-dir.") from exc
    except OSError as exc:
        raise InputError(f"Cannot create workspace {out_dir}: {exc}") from exc

    try:
        skill_file.parent.mkdir(parents=True)
        for path, text in content.items():
            with path.open("x", encoding="utf-8", errors="strict") as stream:
                stream.write(text)
    except OSError as exc:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise InputError(f"Cannot write workspace {out_dir}: {exc}") from exc


def cmd_skill_init(args: argparse.Namespace) -> None:
    """Scaffold an authoring interview, skill and evals without running a model."""
    name, out_dir = args.name, args.out_dir
    paths = create_workspace(name, out_dir)
    evals_path = out_dir / "evals.json"

    prompt = ("Read AUTHORING.md and interview me about one real user request. Record the evidence in brief.md. "
              "Check the task without a skill and help me choose what to improve first.")
    if args.json:
        data = {"skill_name": name, "out_dir": str(out_dir), "agent_prompt": prompt}
        cli_output.emit_leaf("skill init", data, artifacts={
            "authoring": str(paths["AUTHORING.md"]),
            "brief": str(paths["brief.md"]),
            "skill": str(paths["draft.md"]),
            "evals": str(evals_path),
        })
    else:
        print(f"Created skill authoring workspace at {out_dir}")
        print("Open this directory in your coding agent and give it this prompt.")
        print(prompt)
        print("Replace the draft skill and fill evals.json before running the checks.")


def validate_name(name: str) -> None:
    """Require a name which catalog discovery can find in this workspace."""
    from dokimi.skills.formats import SPEC_NAME_MAX, valid_skill_name
    from dokimi.skills.loader import TEMPLATE_DIR_NAMES, VENDORED_DIR_NAMES

    if not valid_skill_name(name):
        raise InputError(f"Invalid skill name {name!r}. Use 1–{SPEC_NAME_MAX} characters made up of "
                         "lowercase ASCII letters, digits and single hyphens between groups.")
    # The workspace in docs/start/create-skill.md §1 uses discovery from docs/external-content.md.
    if name in TEMPLATE_DIR_NAMES or name in VENDORED_DIR_NAMES:
        raise InputError(f"Skill name {name!r} would create a directory that catalog discovery skips. "
                         "Choose a different skill name.")


def create_workspace(name: str, out_dir: Path) -> dict[str, Path]:
    """Write the four starter files used by both authoring entry points."""
    validate_name(name)
    paths = {
        "AUTHORING.md": out_dir / "AUTHORING.md",
        "brief.md": out_dir / "brief.md",
        "draft.md": out_dir / "skills" / name / "SKILL.md",
    }
    templates = files("dokimi.skills").joinpath("templates")
    content = {
        path: _LICENSE_COMMENT.sub("", templates.joinpath(filename).read_text(encoding="utf-8"), count=1)
        .replace("{{skill_name}}", name)
        for filename, path in paths.items()
    }
    evals_path = out_dir / "evals.json"
    content[evals_path] = json.dumps({"skill_name": name, "evals": []}, indent=2) + "\n"
    _write_workspace(out_dir, content, paths["draft.md"])
    return paths
