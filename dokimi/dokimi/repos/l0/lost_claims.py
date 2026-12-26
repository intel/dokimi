# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The baseline's claims the head report no longer has: those of a guidance file the head does not scan (#2224),
and those the scan gives only while their file exists (#2201).
It imports nothing of :mod:`.config`, which passes in what it needs, so the two form no cycle."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

Key = tuple[str, str, str]
OMITTED = "omitted"  # the status of a note that stays gone while the claims of its key are paired by place; never in a report


def scanned_less(payload: dict[str, Any], baseline: dict[str, Any], left: Counter, key: Callable[[dict[str, Any]], Key],
                 files: set[str] | None) -> dict[str, int]:
    """``no_longer_scanned`` of the ``baseline`` block: the baseline's failures not failed now (``left``) in a file its
    ``files`` list, the head's do not, and the head's tree (``files``) still holds.

    One warning names each such file, with or without a failure. Nothing is compared, and no key added, without the tree
    or when a report has no list of files. A key the head still claims (by a repository's ``--static`` output) is not counted here."""
    was, now = _paths(baseline.get("files")), _paths(payload.get("files"))
    if files is None or was is None or now is None:
        return {}
    lost = files.intersection(was).difference(now)
    if lost:
        payload.setdefault("warnings", []).append(
            f"the scan covers less than at the baseline: {', '.join(f for f in was if f in lost)}; a baseline failure there counts as no longer scanned, not fixed")
    claimed = {key(c) for c in payload["claims"]}
    return {"no_longer_scanned": sum(n for k, n in left.items() if k[0] in lost and k not in claimed)}


def _paths(files: Any) -> list[str] | None:
    """The paths of a report's ``files``, each a string or, in a repository's own or an older report, an object with ``path``; ``None`` when it is no list."""
    if not isinstance(files, list):
        return None
    paths = [f.get("path") if isinstance(f, dict) else f for f in files]
    return list(dict.fromkeys(p for p in paths if isinstance(p, str)))


def restore_declined(payload: dict[str, Any], baseline: dict[str, Any], left: Counter, declined: list[dict[str, Any]],
                     key: Callable[[dict[str, Any]], Key], meant: Callable[[dict[str, Any]], str | None], gone: Callable[[str], bool],
                     ignored: Callable[[dict[str, Any], dict[str, Any], str, str], bool],
                     count: Callable[[dict[str, Any], dict[str, Any], str], None]) -> None:
    """Put back in the report, as ``fail_regressed``, each claim the head's scan ``declined`` (:mod:`.declined`) that resolved at the baseline to a file the tree no longer holds.

    A declined claim is matched to the baseline's by its place among the mentions of its key, claims and declined ones (:func:`_placed`). It is
    known when the baseline holds it as ``fail_regressed`` (``left`` gives that failure up), else new, and ``unresolved_ignored`` when an
    ``[[ignore]]`` entry matches it (``ignored``). One that a ``.gitignore`` rule, a build rule or a declared dependency
    explains, or that a check of the head resolves, does not come back; one with a baseline claim at its place stays as ``OMITTED``,
    which the caller drops once the claims are paired. ``meant`` is the file a baseline claim keeps, ``gone`` whether the tree lacks a path,
    ``count`` moves a claim to ``fail`` in the counts."""
    if not declined:
        return
    claims = []
    for claim, old in _paired(_placed(_in_order(payload["claims"], declined), baseline, key), baseline, key):
        if "before" not in claim:
            claims.append(claim)
            continue
        reached = _lost(claim, old, meant(old), gone) if old else None
        back = {name: value for name, value in claim.items() if name != "before"}
        if reached is None:
            if old:
                claims.append({**back, "status": OMITTED})
            continue
        back["status"] = "unresolved"
        claims.append(back)
        _enter(payload, back)
        if ignored(payload, back, reached or back["claim"], "nothing"):
            continue
        known = old["status"] == "fail_regressed" and left[key(back)] > 0
        left[key(back)] -= known
        was = f"resolved at the baseline to {reached}, which the tree no longer holds" if reached else "resolves nowhere, as at the baseline, where it had stopped resolving"
        count(payload, back, "unresolved")
        back.update(status="fail_regressed", baselined=known, why=f"{was}; {back['why']}")
        if match := meant(old):
            back["match"] = match
    payload["claims"] = claims


def _placed(rows: list[dict[str, Any]], baseline: dict[str, Any], key: Callable[[dict[str, Any]], Key]) -> list[dict[str, Any]]:
    """``rows`` without the notes that take no place: a baseline lists no note, so a mention omitted in both scans has no claim there.

    A key's notes are left out on lines with no baseline claim of it, after the shift of :func:`_shift`. With no such shift
    the guidance changed between its mentions, so every note of the key stays and only the places pair them."""
    old: dict[Key, Counter] = {}
    here: dict[Key, Counter] = {}
    for found, claims in ((old, baseline.get("claims") or []), (here, rows)):
        for c in claims:
            found.setdefault(key(c), Counter())[c.get("line") or 0] += 1
    shifts = {k: _shift(old[k], here[k]) for k in {key(c) for c in rows if "before" in c} & old.keys()}

    def takes_a_place(c: dict[str, Any]) -> bool:
        shift = shifts.get(key(c))
        return "before" not in c or shift is None or (c.get("line") or 0) - shift in old[key(c)]

    return [c for c in rows if takes_a_place(c)]


def _shift(old: Counter, here: Counter) -> int | None:
    """The fewest lines all of ``old`` (claims per line) moved by so that ``here`` has a mention for each, or ``None``."""
    first = min(old)
    for shift in sorted((line - first for line in here), key=lambda s: (abs(s), s)):
        if all(here[line + shift] >= n for line, n in old.items()):
            return shift
    return None


def _paired(claims: list[dict[str, Any]], baseline: dict[str, Any], key: Callable[[dict[str, Any]], Key]) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Each claim with the baseline's of the same key and place among those of the key, empty when it has none."""
    olds: dict[Key, list[dict[str, Any]]] = {}
    for c in baseline.get("claims") or []:
        olds.setdefault(key(c), []).append(c)
    seen: Counter = Counter()
    for claim in claims:
        k = key(claim)
        seen[k] += 1
        yield claim, next(iter(olds.get(k, [])[seen[k] - 1:]), {})


def _lost(note: dict[str, Any], old: dict[str, Any], meant: str | None, gone: Callable[[str], bool]) -> str | None:
    """The file the baseline's claim ``old`` reached, when it is gone and nothing explains the miss of ``note``: its ``match``, also of a name with one match, which no longer resolves; else ``None``.

    Empty for a ``fail_regressed`` claim that kept no file (a name that had one match), which is still nowhere."""
    status = str(old.get("status", ""))
    if note["status"].startswith("ok") or note.get("gitignore") or note.get("generated") or note.get("dependency"):
        return None
    if status == "fail_regressed" and not meant:
        return ""
    reached = str(old.get("match") or meant or "")
    return reached if (status.startswith("ok") or status == "fail_regressed") and reached and gone(reached) else None


def _in_order(claims: list[dict[str, Any]], declined: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The report's claims and the declined ones, in the order the scan sorts claims (file, line, source) and, on one line, made them."""
    nth: Counter = Counter()
    rows = []
    for c in claims:
        place = str(c.get("file")), c.get("line") or 0, str(c.get("source"))
        rows.append(((*place, nth[place], 1), c))
        nth[place] += 1
    rows += [((n["file"], n["line"], n["source"], n["before"], 0), n) for n in declined]
    return [c for _, c in sorted(rows, key=lambda row: row[0])]


def _enter(payload: dict[str, Any], claim: dict[str, Any]) -> None:
    """Count ``claim``, ``unresolved``, in the counts of the report and of its groups, a group with no claim yet in its sorted place."""
    for name, group in (("by_kind", claim["kind"]), ("by_file", claim["file"])):
        payload[name] = dict(sorted({group: {"ok": 0, "unresolved": 0, "fail": 0, "total": 0}, **payload[name]}.items()))
    for table in (payload["counts"], payload["by_source"][claim["source"]], payload["by_kind"][claim["kind"]], payload["by_file"][claim["file"]]):
        table["unresolved"] += 1
        table["total"] += 1
