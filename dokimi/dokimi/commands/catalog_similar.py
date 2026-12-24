# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``catalog similar ROOT``: candidate clusters of similar skills for a large catalog (intel/dokimi#424).

Free and static: no model call and no embedding. Exact and near copies collapse first (a fork is
not a neighbour); the rest is blocked by TF-IDF cosine of each description, filtered by trigger-word
overlap (and the same domain with ``--same-domain``), and clustered by average linkage
within each connected component. The output is a set of candidates to read and to route-test, never a verdict on confusion.

``--out DIR`` writes ``similar.json`` (every cluster, edge and copy, with the stage timings) and
``similar.md`` (the largest clusters) beside each other.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dokimi.exit_codes import EXIT_FAILURE

SIMILAR_JSON = "similar.json"
SIMILAR_MD = "similar.md"


def _unit(skill, root: Path):
    from dokimi.external.similar import Unit

    relative = skill.path.parent.relative_to(root)
    label = relative.as_posix()
    domain = relative.parts[0] if relative.parts else ""
    return Unit(label=label, name=skill.name, description=" ".join(skill.description.split()),
                body=skill.body, domain=domain)


def _load_units(root: Path) -> list:
    from dokimi.files import InputError
    from dokimi.skills.loader import discover_skills

    try:
        skills = discover_skills(root, include_mirrors=True)
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f"cannot read the catalog under {root}: {exc}") from exc
    units = [_unit(s, root) for s in skills]
    return sorted(units, key=lambda u: (len(Path(u.label).parts), u.label))


def _write_outputs(out: Path, payload: dict, markdown: str) -> None:
    from dokimi.artifacts import save_artifact
    from dokimi.atomic_write import write_text_atomic
    from dokimi.external.similar_render import ARTIFACT_KIND

    save_artifact(ARTIFACT_KIND, payload, out / SIMILAR_JSON, ensure_ascii=False)
    write_text_atomic(out / SIMILAR_MD, markdown)


def cmd_catalog_similar(args: argparse.Namespace) -> None:
    from dokimi.commands._output import check_artifact_output, check_output_dir, exit_on_unwritable, protect_inputs
    from dokimi.external import similar, similar_render

    root = Path(args.root)
    out = Path(args.out) if args.out is not None else None
    if out is not None:
        check_output_dir(out, "--out")
        check_artifact_output(str(out / SIMILAR_JSON), label="--out", keep_parents=False)
        check_artifact_output(str(out / SIMILAR_MD), label="--out", keep_parents=False, atomic_only=True)
    units = _load_units(root)
    if not units:
        print(f"no skills under {root}", file=sys.stderr)
        raise SystemExit(EXIT_FAILURE)
    if out is not None:
        protect_inputs(out / SIMILAR_JSON, (root / unit.label / "SKILL.md" for unit in units), "catalog skill")
    result = similar.similar(units, top_k=args.top_k, same_domain=args.same_domain)
    payload = similar_render.to_dict(result)
    markdown = similar_render.to_markdown(result)
    if out is not None:
        with exit_on_unwritable(out):
            _write_outputs(out, payload, markdown)
    print(markdown, end="")
    if out is not None:
        print(f"wrote {out / SIMILAR_JSON} and {out / SIMILAR_MD}")


def register(catalog_sub, positive_int) -> None:
    """Add ``catalog similar``: the free, scalable candidate pass that complements ``catalog check`` hints."""
    p = catalog_sub.add_parser(
        "similar",
        help="Candidate clusters of similar skills for a large catalog: copies collapsed, then top-k "
             "neighbours by description, filtered by trigger overlap [free]",
        description="Candidate clusters of similar skills under ROOT [free]. Copies are collapsed first; "
                    "clusters are candidates to read or to route-test, never a verdict.",
    )
    p.add_argument("root", help="Local checkout to scan (every SKILL.md under it is one skill)")
    p.add_argument("--top-k", type=positive_int, default=10, dest="top_k",
                   help="Neighbours per skill considered as candidate pairs (default 10)")
    p.add_argument("--same-domain", action="store_true", dest="same_domain",
                   help="Keep only pairs whose first path segment under ROOT matches (default: any pair)")
    p.add_argument("--out", default=None,
                   help="Write similar.json (every cluster, edge and copy) and similar.md into this directory")
    p.set_defaults(func=cmd_catalog_similar)
