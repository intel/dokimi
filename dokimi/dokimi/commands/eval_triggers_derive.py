# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval triggers derive``: implicit trigger queries from eval prompts that name their skill.

An eval set whose prompts say "Use $my-skill to ..." never tests whether the skill triggers
(``catalog check`` warns ``evals-name-skill``). This writes the same prompts with the name and
its lead-in stripped, each labelled with its skill, as a skill-reach QuerySet or a questions set
for the ``skill-catalog:`` arm. Free: no model is called.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from dokimi.files import InputError


def _derive_all(sources: list[str]) -> tuple[list, int, int, list[str]]:
    """The queries of every eval set, how many were stripped or still name their skill, the dropped ids."""
    from dokimi.external import trigger_set as ts
    from dokimi.external.eval_naming import derive_queries, read_eval_set

    queries: list = []
    stripped = still = 0
    dropped: list[str] = []
    seen: set[str] = set()
    for source in sources:
        try:
            evals = read_eval_set(Path(source))
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        for row in derive_queries(evals):
            if row["id"] in seen:
                raise InputError(f"duplicate query id across --evals: {row['id']}")
            seen.add(row["id"])
            stripped += row["stripped"]
            if not row["text"]:  # nothing was left but the invocation
                dropped.append(row["id"])
                continue
            still += row["still_named"]
            queries.append(ts.TriggerQuery(id=row["id"], text=row["text"], expected_skill=evals.skill,
                                           source_text=row["source_text"] if row["stripped"] else None))
    return queries, stripped, still, dropped


def cmd_eval_triggers_derive(args: argparse.Namespace) -> None:
    from dokimi.external import trigger_set as ts

    queries, stripped, still, dropped = _derive_all(args.evals)
    if not queries:
        raise InputError("no eval prompts found in --evals" if not dropped else
                         "every eval prompt was only the skill invocation, nothing is left to query: "
                         + ", ".join(dropped))
    try:
        if args.format == "questions":
            from dokimi.questions.artifact import save_questions_artifact

            save_questions_artifact(ts.to_questions(queries), args.out)
        else:
            Path(args.out).write_text(json.dumps(ts.to_reach(queries), indent=2) + "\n", encoding="utf-8",
                                         errors="strict")
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot write --out {args.out}: {exc}") from exc
    summary = {"n": len(queries), "stripped": stripped, "still_named": still}
    print(json.dumps(summary | ({"dropped": dropped} if dropped else {}), indent=2))
    if dropped:
        print(f"warning: {len(dropped)} prompts were only the skill invocation and are left out: "
              f"{', '.join(dropped)}; write a task for them by hand")
    if still:
        print(f"warning: {still} derived queries still name their skill (a spelling the stripper does not "
              "know); edit them before using the set")
    print(f"wrote {args.out} ({args.format}, {len(queries)} queries)")


def register(triggers_sub) -> None:
    """Add ``eval triggers derive`` under the ``eval triggers`` group."""
    p = triggers_sub.add_parser(
        "derive",
        help="Write implicit trigger queries from evals.json prompts that name their skill "
             "(name and lead-in stripped; no model call)",
    )
    p.add_argument("evals", nargs="+", metavar="EVALS",
                   help="A skill-creator evals.json, or a skill directory holding evals/evals.json")
    p.add_argument("--format", choices=["reach", "questions"], default="reach",
                   help="reach: google/skill-reach QuerySet; questions: a questions set for the skill-catalog: arm")
    p.add_argument("--out", required=True, help="Output JSON path")
    p.set_defaults(func=cmd_eval_triggers_derive)
