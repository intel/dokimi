# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo scan --online``: the ``http(s)`` links of the scanned files that answer 404 or 410 (#2109).

Opt-in, and warnings only: a dead link is a ``warn`` finding ``link-dead`` at its file and line, never a claim, so
no count, status, verdict or exit code of the scan changes. The probe is the one of ``catalog check --online``
(:mod:`dokimi.external.online_checks`): one request per distinct URL, a 404 or 410 is dead, a DNS failure is dead
only when another probe of the run got an answer, any other answer or error is not reported.
"""

from __future__ import annotations

from typing import Any

from dokimi.files import InputError
from dokimi.repos.l0.external_links import Link


def probe_links(links: list[Link]) -> dict[str, Any]:
    """The ``online`` block of a scan payload for ``links`` (their ``(file, line, target)``): ``checked`` and
    ``unchecked`` URLs, ``not_checked`` by reason, and the ``dead_links`` at their files and lines."""
    try:
        from dokimi.external import online_checks
    except ModuleNotFoundError as exc:  # the core lock has no httpx
        raise InputError(f"repo scan --online needs {exc.name}, which the core install lacks: install the full "
                         "dependency lock (requirements.lock.txt; in the setup action, deps: full)") from exc

    located = [(file, line, online_checks.link_url(target)) for file, line, target in links]
    dead, summary = online_checks.check_links([url for _, _, url in located if url],
                                              cap=online_checks.MAX_URLS_PER_SCAN)
    not_checked = summary["not_checked"]
    return {"checked": summary["checked"], "unchecked": sum(not_checked.values()), "not_checked": not_checked,
            "dead_links": [{"file": file, "line": line, "url": url, "why": dead[url].message}
                           for file, line, url in located if url in dead]}


def dead_link_findings(payload: dict) -> dict[str, list[dict]]:
    """The ``warn`` findings ``link-dead`` of a payload's dead links, by file."""
    from dokimi.cli_output import finding

    out: dict[str, list[dict]] = {}
    online = payload.get("online")
    for dead in (online.get("dead_links") if isinstance(online, dict) else None) or []:
        line = dead.get("line") if type(dead.get("line")) is int and dead["line"] >= 1 else None
        out.setdefault(str(dead.get("file")), []).append(finding("warn", "link-dead", str(dead.get("why")),
                                                                 str(dead.get("file")), line))
    return out


def online_lines(online: dict | None) -> list[str]:
    """The text report's lines of an online scan: the summary line of ``catalog check --online``, then each dead link."""
    if online is None:  # an offline scan: httpx, which the core install lacks, is not imported
        return []
    from dokimi.external.online_checks import MAX_URLS_PER_SCAN, format_summary

    return [f"  {format_summary(online, MAX_URLS_PER_SCAN)}"] + [
        f"  WARN link-dead {d['file']}:{d['line']} -- {d['why']}" for d in online["dead_links"]]
