# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``catalog provenance``: which upstream version each skill copy under ``--root`` came from, and how far behind it is.

Read-only and offline: the upstreams are the caller's (``--upstream`` checkouts, ``--upstream-manifest`` files). The
matching is in :mod:`dokimi.external.upstream`; this module reads the catalog and prints the rows.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from dokimi import cli_flags
from dokimi.files import InputError, refuse_unlistable_dir


def _rel(skill_dir: Path, root: Path) -> str:
    try:
        return skill_dir.relative_to(root).as_posix()
    except ValueError:
        return skill_dir.as_posix()


def _behind_text(row: dict) -> str:
    if row["match"] is None:
        return "-"
    if row["at_head"]:
        return "at head"
    commits = "" if row["behind_commits"] is None else f"{row['behind_commits']} commits"
    months = "" if row["behind_months"] is None else f"{row['behind_months']} mo"
    removed = "path removed at head" if row.get("removed_at_head") else ""
    return ", ".join(part for part in (commits, months, removed) if part) or "unknown"


def _cell(text: str) -> str:
    """A table cell from a path or name: control characters are escaped, so a tab or newline cannot split a row."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in text)


def _text(report: dict) -> str:
    summary = report["summary"]
    lines = []
    for up in report["upstreams"]:
        head = f"head {up['head_commit']} {up['head_date'] or ''}".strip() if up["head_commit"] else "no head"
        note = {
            "shallow": " (shallow clone: older versions are not seen)",
            "partial": f" ({up['missing_blobs']} blobs the clone does not hold: their versions are not seen)",
        }.get(up["history"], "")
        lines.append(f"# upstream {up['name']}: {head}, history {up['history']}{note}")
    median = summary["median_months_behind"]
    lines.append(
        f"# skills ({summary['skills']} under {report['root']}: {summary['exact']} exact, "
        f"{summary['similar']} similar, {summary['unmatched']} unmatched; {summary['edited']} edited; "
        f"{summary['at_head']} at head; median {'-' if median is None else median} months behind)"
    )
    lines.append("skill\tmatch\tupstream\tversion\tbehind\tedited")
    for row in report["skills"]:
        upstream_text = "-" if row["upstream"] is None else _cell(f"{row['upstream']}:{row['path']}")
        version = "-" if row["commit"] is None else f"{row['commit']}{' ' + row['date'] if row['date'] else ''}"
        if row["version"]:
            version = f"v{row['version']} {version}"
        edited = "-" if row["edited"] is None else "yes" if row["edited"] else "no"
        lines.append(
            f"{_cell(row['skill'])}\t{row['match'] or 'unmatched'}\t{upstream_text}\t{_cell(version)}\t"
            f"{_behind_text(row)}\t{edited}"
        )
    return "\n".join(lines)


def _skill_file(entry, root: Path) -> Path | None:
    """The SKILL.md of *entry* when it is a file under *root*. A skill that does not load still has bytes."""
    path = entry.skill.path if entry.skill is not None else entry.path
    if path is not None and path.is_dir():
        path = path / "SKILL.md"
    if path is None or path.name != "SKILL.md" or not path.is_file():
        return None
    if not path.resolve().is_relative_to(root.resolve()):
        return None
    return path


def _holds_skill_file(folder: Path, root: Path) -> bool:
    """Whether ``folder/SKILL.md`` is a file under *root*; a folder that cannot even be searched (mode 000) holds none we can load.

    A directory, a dangling link or a link out of *root* named ``SKILL.md`` is no file for :func:`_skill_file`, so it hides the skills beside it.
    """
    skill_file = folder / "SKILL.md"
    try:
        return skill_file.is_file() and skill_file.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _refuse_unlisted(entries: list, root: Path) -> None:
    """Refuse the scan's error row of a directory above the skills that cannot be listed (#1480).

    The row has no ``SKILL.md`` under its path, so :func:`_skill_file` gives None for it; the table would describe a
    smaller tree than ``--root``. A row of a skill that does load or fails its own load is not one.
    """
    for entry in entries:
        folder = entry.path
        if entry.unlisted and entry.error and folder is not None and folder.is_dir() and not _holds_skill_file(folder, root):
            raise InputError(f"--root: {entry.error}")


def cmd_catalog_provenance(args: argparse.Namespace) -> None:
    from dokimi.external import read_skill_manifest
    from dokimi.external import upstream
    from dokimi.external.catalog import _scan_skill_files

    root = Path(args.root)
    refuse_unlistable_dir(root, "--root")  # before Python 3.14, is_dir() and is_file() under it raise PermissionError (#2020)
    if not root.is_dir():
        raise InputError(f"--root is not a directory: {root}")
    if not args.upstream and not args.upstream_manifest:
        raise InputError("catalog provenance needs --upstream CHECKOUT (a git checkout) or "
                         "--upstream-manifest FILE: dokimi ships no upstream list")
    index = upstream.build(args.upstream or (), args.upstream_manifest or ())
    try:
        entries = read_skill_manifest(root)
    except ValueError as exc:
        raise InputError(f"skills.yaml: {exc}") from exc
    _refuse_unlisted(entries, root)
    if (root / "skills.yaml").is_file():
        # The manifest lists some skills; every other SKILL.md under --root is still a copy to report.
        listed = {f.resolve() for f in (_skill_file(e, root) for e in entries) if f is not None}
        scanned = _scan_skill_files(root)
        _refuse_unlisted(scanned, root)
        entries = [*entries, *(e for e in scanned
                               if (f := _skill_file(e, root)) is not None and f.resolve() not in listed)]
    rows = []
    for entry in entries:
        path = _skill_file(entry, root)
        if path is None:
            continue  # no file to read: `catalog check` reports it
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise InputError(f"{path}: cannot read the skill file: {exc}") from exc
        match = index.match(raw, upstream.frontmatter_name(raw))
        head_known = match is not None and index.head_known(match.version)
        rows.append({"skill": _rel(path.parent, root), "name": entry.name, **upstream.to_row(match, head_known=head_known)})
    report = {
        "root": str(root),
        "upstreams": upstream.upstream_rows(index),
        "skills": rows,
        "summary": upstream.summary(rows),
    }
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(_text(report))


def register(catalog_sub) -> None:
    """Add ``catalog provenance`` to the ``catalog`` group."""
    prov_p = catalog_sub.add_parser(
        "provenance",
        help="For each skill under --root: the upstream version it copies, how far behind head, and whether it was edited",
    )
    prov_p.add_argument("--root", required=True, help="Local checkout of the skills to match")
    cli_flags.add(
        prov_p, "upstream", "--upstream", action="append", default=None, metavar="CHECKOUT",
        help="A local git checkout of an upstream (its history gives the versions). Repeatable. Ties favor checkouts before manifests, "
             "then the first listed within each type. Clone the upstream locally before use",
    )
    cli_flags.add(
        prov_p, "upstream", "--upstream-manifest", action="append", default=None, metavar="FILE",
        help="A JSON manifest of one upstream: {\"schema\": \"dokimi.upstream.v1\", \"name\", \"head\": {commit, date}, "
             "\"skills\": [{path, content, head?, commit?, date?}]}. Repeatable. Ties favor checkouts before manifests, then the first listed within each type",
    )
    prov_p.add_argument(
        "--format", choices=["text", "json"], default="text",
        help="text: one line per skill (default); json: the upstreams, one row per skill and the summary",
    )
    prov_p.set_defaults(func=cmd_catalog_provenance)
