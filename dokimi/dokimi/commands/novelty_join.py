# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""``content novelty join``: one report of a novelty diagnosis and the task effect of the same edit (no model calls)."""

from __future__ import annotations

import argparse
import contextlib
from pathlib import Path
from typing import Any

from dokimi import cli_flags, cli_output
from dokimi.artifacts import ArtifactValidationError, load_artifact, save_artifact, stamp, validate_artifact
from dokimi.commands._output import check_artifact_output
from dokimi.files import InputError


def cmd_novelty_join(args: argparse.Namespace) -> None:
    """Join ``--novelty`` to the ``--compare`` effect of ``--agent-run``; only the task effect decides the conclusion."""
    from dokimi.novelty.task_join import join, render_markdown

    out = Path(args.out_dir) if args.out_dir else None
    if out is not None:  # exit 2 before any work (docs/quickstart.md, "Exit codes")
        if out.exists() and not out.is_dir():
            raise InputError(f"--out-dir {out} is a file, not a directory")
        for name in ("join.json", "join.md"):
            if (out / name).is_dir():
                raise InputError(f"{out / name} is a directory; remove it or pick another --out-dir")
        check_artifact_output(str(out / "join.json"), keep_parents=False)
        check_artifact_output(str(out / "join.md"), replace_read_only=False, keep_parents=False)  # written in place
    novelty = _load_novelty(args.novelty)
    reference = _load_novelty(args.reference_novelty) if args.reference_novelty else None
    report = stamp("novelty_task_join", join(novelty, load_artifact("agent_run", args.agent_run), args.compare,
                                             reference_novelty=reference, scoring=args.scoring))  # --json, saved or not
    with cli_output.quiet_stdout() if args.json else contextlib.nullcontext():
        _print(report, args.scoring)
        if out is not None:
            report = save_artifact("novelty_task_join", report, out / "join.json")
            (out / "join.md").write_text(render_markdown(report), encoding="utf-8", errors="replace")
            print(f"OK Saved joined report: {out / 'join.md'}")
    if args.json:
        cli_output.emit_leaf("content novelty join", report, subjects=[{"subject": report["novelty"]["ref"],
                                                                       "verdict": None}],
                             artifacts={"out": str(out / "join.json")} if out is not None else None)


def _load_novelty(path: str) -> dict[str, Any]:
    """The novelty.v1 of ``analyze``, or the record of ``probe``: no schema, ``artifact`` the ref (task_join checks it)."""
    data = load_artifact("novelty", path, validate=False)  # refuses the partial file of either command
    if "schema_version" not in data and isinstance(data.get("artifact"), str):
        return data
    try:
        validate_artifact("novelty", data)
    except ArtifactValidationError as exc:
        raise InputError(f"{path} is not a valid novelty artifact: {exc}") from exc
    return data


def _print(report: dict[str, Any], scoring: str) -> None:
    print(report["conclusion"])
    for row in report["task"]["routes"]:
        ci = "no interval" if row["ci95"] is None else f"95% CI [{row['ci95'][0]:+.3f}, {row['ci95'][1]:+.3f}]"
        effect = "n/a" if row["effect"] is None else f"{row['effect']:+.3f}"
        print(f"  {row['agent']}={row['model']}: credit effect {effect}, {ci}, {row['outcome']}")
    print(f"  novelty ({scoring}, a diagnostic): added {report['novelty']['added']:.3f} for "
          f"{report['novelty']['ref']}")


def _pair(value: str) -> tuple[str, str]:
    treated, sep, reference = value.partition("=")
    if not sep or not treated or not reference:
        raise argparse.ArgumentTypeError("expected EDITED=ORIGINAL, the pair given to agent run --compare")
    return treated, reference


def register(novelty_sub) -> None:
    """Add ``content novelty join``."""
    join_p = novelty_sub.add_parser(
        "join", help="One report of a novelty result and the task effect of the same edit (no model calls)",
        description="[free] Exit 0 when the report is made, whatever the effect, and 2 for invalid input. "
                    "The conclusion reads only the task effect of `agent run --compare`.")
    join_p.add_argument("--novelty", required=True,
                        help="The edited skill's novelty.json (`content novelty analyze`) or probes.json (`probe`)")
    join_p.add_argument("--reference-novelty", default=None, dest="reference_novelty",
                        help="The same file of the original skill, shown beside it")
    join_p.add_argument("--agent-run", required=True, dest="agent_run",
                        help="agent-run.json of `agent run --compare EDITED=ORIGINAL`")
    join_p.add_argument("--compare", type=_pair, default=None, metavar="EDITED=ORIGINAL",
                        help="The pair to join when the run compared more than one")
    join_p.add_argument("--scoring", default="lenient", choices=["lenient", "strict"],
                        help="Novelty outcome scoring: lenient or strict (default: lenient)")
    join_p.add_argument("--out-dir", default=None, dest="out_dir", help="Write join.json and join.md here")
    cli_flags.add(join_p, "output", "--json", action="store_true",
                  help="Print cli_output.v1 on stdout (the joined report under data); the summary goes to stderr")
    join_p.set_defaults(func=cmd_novelty_join, emits_cli_output=True, cli_kind="content novelty join")
