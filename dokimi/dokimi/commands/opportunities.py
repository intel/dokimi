# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``report opportunities``: rank stored findings into a queue of fixes an agent can pick up.

Reads novelty artifacts, repo_static outputs and llms.txt files (detected by content) and
prints a markdown table or an ``opportunities.v1`` document. No model calls.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from dokimi import cli_flags, llms_txt, opportunities
from dokimi.artifacts import checked_if_stamped, schema_errors
from dokimi.commands._output import write_report_text
from dokimi.files import InputError


def _looks_like_json(path: str, text: str) -> bool:
    suffix = Path(path).suffix.lower()
    start = text.lstrip()
    return bool(suffix == ".json" or start.startswith("{") or (
        suffix not in {".txt", ".md"} and start.startswith("[")
        and not re.match(r"\[[^\n\]]+\](?:\(|\[|:)", start)
    ))


def _check_json_unicode(path: str, data: object) -> None:
    try:
        json.dumps(data, ensure_ascii=False).encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise InputError(f"{path}: JSON contains an unpaired Unicode surrogate") from exc


def _repo_static(path: str, data: dict, repository: str | None) -> list[opportunities.Opportunity]:
    if errors := schema_errors("repo_static.v1", data):
        raise InputError(f"{path}: invalid repo_static.v1: {errors[0]}")
    embedded = data.get("repo")
    name = repository or (embedded if isinstance(embedded, str) else None)
    return opportunities.from_repo_static(data, target="", repository=name, identity_target=name or path)


def _read(path: str, repository: str | None) -> tuple[str, list[opportunities.Opportunity]]:
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as e:
        raise InputError(f"{path}: {e}") from e
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as e:  # RecursionError: nested too deeply to parse
        if _looks_like_json(path, text):
            raise InputError(f"{path}: not valid JSON ({e})") from e
        return "llms_txt", opportunities.from_llms_txt(llms_txt.check(text), target=path)
    _check_json_unicode(path, data)
    if isinstance(data, dict) and data.get("schema") == "repo_static.v1":
        return "repo_static", _repo_static(path, data, repository)
    version = data.get("schema_version") if isinstance(data, dict) else None
    if version == "catalog_eval.v1":
        return "catalog_eval", opportunities.from_catalog_eval(checked_if_stamped("catalog_eval", data, path))
    if version == "judge_validity.v1":
        return "judge_validity", opportunities.from_judge_validity(checked_if_stamped("judge_validity", data, path))
    checked_if_stamped("novelty", data, path)  # a stamped file is the artifact it names
    if isinstance(data, dict) and isinstance(data.get("paired"), dict):
        try:
            return "novelty", opportunities.from_novelty(data)
        except InputError as exc:
            raise InputError(f"{path}: {exc}") from exc
    raise InputError(f"{path}: not a novelty, repo_static.v1, catalog_eval.v1 or "
                     "judge_validity.v1 file, nor an llms.txt file")


def build(paths: list[str], *, repository: str | None = None) -> dict:
    """The ``opportunities.v1`` payload (without its envelope) for these input files."""
    inputs, items = [], []
    for path in dict.fromkeys(paths):
        kind, found = _read(path, repository)
        inputs.append({"path": path, "kind": kind})
        items.extend(found)
    return {"inputs": inputs, "items": opportunities.rank(items)}


def cmd_report_opportunities(args: argparse.Namespace) -> None:
    from dokimi.artifacts import save_artifact, stamp, validate_artifact

    doc = build(args.inputs, repository=args.repository)
    as_json = args.format == "json" or bool(getattr(args, "json", False))
    if as_json:  # --json carries the opportunities.v1 document under data, whatever --format writes
        doc = stamp("opportunities", doc)
        validate_artifact("opportunities", doc)
    if args.format == "json":
        text = json.dumps(doc, indent=2) + "\n"
    else:
        text = opportunities.render_markdown(doc["items"], top=args.top_n)
    if not args.out and not getattr(args, "json", False):
        sys.stdout.write(text)
        return
    try:
        if args.out and args.format == "json":
            save_artifact("opportunities", doc, args.out)
        elif args.out:
            write_report_text(Path(args.out), text)
    except (OSError, UnicodeError) as exc:
        raise InputError(f"cannot write {args.out}: {exc}") from exc
    if getattr(args, "json", False):
        from dokimi import cli_output

        cli_output.emit_leaf("report opportunities", doc, artifacts={"out": args.out} if args.out else None)


def register(report_sub, positive_int) -> None:
    p = report_sub.add_parser(
        "opportunities",
        help="Rank novelty, repo, catalog, judge-validity and llms.txt findings into a queue "
             "of fixes (no model calls)")
    p.add_argument("inputs", nargs="+", metavar="PATH",
                   help="novelty, repo_static.v1, catalog_eval.v1 (catalog eval --out-dir) or "
                        "judge_validity.v1 JSON, or an llms.txt file")
    cli_flags.add(p, "repository_identity", "--repository",
                  help="Override repo_static identity (default: embedded repo or input path)")
    p.add_argument("--format", default="markdown", choices=["markdown", "json"],
                   help="markdown table (PR comment, terminal) or an opportunities.v1 document")
    p.add_argument("--top-n", type=positive_int, default=10, help="Rows in the markdown table (default 10)")
    p.add_argument("--out", default=None, help="Write to this file instead of stdout")
    cli_flags.add(p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the opportunities.v1 document under data)")
    p.set_defaults(func=cmd_report_opportunities, emits_cli_output=True, cli_kind="report opportunities")
