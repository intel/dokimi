#!/usr/bin/env python
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What the release-pr workflow does today, and the text it writes. Standard library only.

    python scripts/release_pr.py state --repo OWNER/NAME --event EVENT > state.json   # reads GitHub through gh
    python scripts/release_pr.py decide --state state.json    # prints one action as JSON
    python scripts/release_pr.py body --summary summary.json --gate-url URL
    python scripts/release_pr.py blockers --version X.Y.Z --issues issues.json --show blocking|close

``decide`` takes the repository's state (open release PRs, the last release, skipped cycles, the
fragments waiting) and returns one of: ``open`` a release PR, ``refresh`` ours, ``nudge`` a release
PR someone opened by hand, or ``wait``. It never merges: a person approves and merges the release PR.

A release PR is one on the bot branch ``release/next``, one titled ``release: ...`` or one labelled
``release``, whoever opened it. There is only ever one: while one is open, no other is opened, and a
PR opened by hand, or ours once a person has pushed to it (an edit of the notes), is never pushed to, only
told when main has notes it does not hold. Ours is rebuilt only when main has notes it lacks.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BRANCH = "release/next"
LABEL = "release"
SKIP_LABEL = "skip-release"
OVERDUE_LABEL = "release-overdue"
INTERVAL_DAYS = 14
REMIND_AFTER_WORKING_DAYS = 3
MARKER = "<!-- release-pr -->"
REMINDER = "<!-- release-pr-reminder -->"
LIGHT_FIELDS = "number,title,headRefName,headRefOid,headRepositoryOwner,labels,createdAt,reviewDecision"


def is_release_pr(pr: dict[str, Any]) -> bool:
    return (pr.get("headRefName") == BRANCH or str(pr.get("title", "")).lower().startswith("release:")
            or LABEL in pr.get("labels", []))


def working_days(start: date, end: date) -> int:
    """Weekdays after ``start`` up to and including ``end``."""
    days, day = 0, start
    while day < end:
        day += timedelta(days=1)
        days += day.weekday() < 5
    return days


def _open_pr_action(pr: dict[str, Any], today: date, interval: int) -> dict[str, Any]:
    """What to do with the one open release PR: rebuild ours, nudge or leave one opened by hand; remind; mark overdue."""
    opened = date.fromisoformat(pr["createdAt"][:10])
    steps: dict[str, Any] = {"number": pr["number"]}
    if (working_days(opened, today) >= REMIND_AFTER_WORKING_DAYS and not pr.get("reminded")
            and pr.get("reviewDecision") != "APPROVED"):
        steps["remind"] = True
    if (today - opened).days >= interval and OVERDUE_LABEL not in pr.get("labels", []):
        steps["overdue"] = True
    if pr.get("isOurs") and pr.get("missing_fragments") and not pr.get("edited"):
        return {"action": "refresh", **steps, "head": pr.get("headRefOid", ""), "why": f"#{pr['number']} lacks {pr['missing_fragments']} notes main has: "
                "rebuild it from main"}
    if pr.get("isOurs") and not pr.get("missing_fragments"):
        return {"action": "wait", **steps, "why": f"#{pr['number']} holds every note on main"}
    if pr.get("missing_fragments"):   # opened by hand, or ours with a person's commits on it: never overwritten
        return {"action": "nudge", **steps, "why": f"#{pr['number']} was opened by hand and main has "
                f"{pr['missing_fragments']} notes it does not hold"}
    return {"action": "wait", **steps, "why": f"#{pr['number']}, opened by hand, is current"}


def _due_action(state: dict[str, Any], today: date, interval: int) -> dict[str, Any]:
    """With no release PR open: open one when notes wait and a cycle has passed (or a person asked)."""
    if not state.get("fragments"):
        return {"action": "wait", "why": "no changelog note is waiting: nothing to release"}
    if state.get("event") == "push":
        return {"action": "wait", "why": "a note merged on main refreshes an open release PR; none is open"}
    if state.get("event") == "workflow_dispatch":
        return {"action": "open", "why": "started by hand"}
    since = max((d for d in (state.get("last_release"), state.get("last_skip")) if d), default=None)
    if since is None:
        return {"action": "open", "why": "no release yet"}
    due = date.fromisoformat(since[:10]) + timedelta(days=interval)
    if today < due:
        return {"action": "wait", "why": f"the next release is due {due.isoformat()} ({interval} days after {since[:10]})"}
    return {"action": "open", "why": f"due since {due.isoformat()}"}


def _gh(args: list[str]) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _details(repo: str, pr: dict[str, Any], owner: str, bot: str, waiting: list[str],
             gh: Callable[[list[str]], str]) -> dict[str, Any]:
    """What decide() needs of one release PR, through the REST API page by page: a release PR deletes
    hundreds of fragments, past what one GraphQL query lists (100 files, a node budget across PRs)."""
    number = pr["number"]
    deleted = {path.rsplit("/", 1)[-1] for path in _lines(gh(
        ["api", "--paginate", f"repos/{repo}/pulls/{number}/files?per_page=100",
         "--jq", '.[] | select(.status == "removed") | .filename']))}
    # Author and committer: `git commit --amend` on the App's commit keeps the App as author.
    authors = _lines(gh(["api", "--paginate", f"repos/{repo}/pulls/{number}/commits?per_page=100",
                         "--jq", '.[] | (.author.login // "(no account)"), (.committer.login // "(no account)")']))
    reminders = _lines(gh(["api", "--paginate", f"repos/{repo}/issues/{number}/comments?per_page=100",
                           "--jq", f'.[] | select(.body | contains("{REMINDER}")) | .id']))
    return {"isOurs": pr.get("headRefName") == BRANCH and (pr.get("headRepositoryOwner") or {}).get("login") == owner,
            "edited": any(login != bot for login in authors),  # a commit by, or amended by, anyone but the App
            "reminded": bool(reminders),
            "missing_fragments": len([name for name in waiting if name not in deleted])}


def gather(repo: str, event: str, today: date, changelog_d: Path, *, interval: str = "", bot: str = "",
           gh: Callable[[list[str]], str] = _gh) -> dict[str, Any]:
    """The state decide() reads, from GitHub (through ``gh``) and the fragments in ``changelog_d``."""
    import release_notes  # a sibling script, as check_release imports it

    waiting = sorted(p.name for p in changelog_d.glob("*.md") if p.name != "README.md")
    owner = repo.split("/")[0]
    prs = []
    for pr in json.loads(gh(["pr", "list", "--repo", repo, "--state", "open", "--limit", "500",
                              "--json", LIGHT_FIELDS]) or "[]"):
        pr = {**pr, "labels": [label["name"] for label in pr.get("labels", [])]}
        prs.append({**pr, **_details(repo, pr, owner, bot, waiting, gh)} if is_release_pr(pr) else pr)
    last_release = gh(["release", "list", "--repo", repo, "--exclude-drafts", "--limit", "1",
                       "--json", "publishedAt", "--jq", ".[0].publishedAt // empty"]).strip()
    last_skip = gh(["pr", "list", "--repo", repo, "--state", "closed", "--label", SKIP_LABEL, "--limit", "1",
                    "--json", "closedAt", "--jq", ".[0].closedAt // empty"]).strip()
    return {"today": today.isoformat(), "event": event, "interval_days": interval or INTERVAL_DAYS,
            "fragments": sum(release_notes.fragment_categories(changelog_d).values()),
            "last_release": last_release or None, "last_skip": last_skip or None, "open_prs": prs}


def decide(state: dict[str, Any]) -> dict[str, Any]:
    """One action for today. ``state``: ``today``, ``event`` (schedule, push or workflow_dispatch),
    ``interval_days``, ``fragments`` (entries waiting on main), ``last_release`` (ISO date or None),
    ``last_skip`` (when a release PR was last closed with ``skip-release``, or None), ``open_prs``
    (number, title, headRefName, labels, createdAt, reviewDecision, isOurs, edited, reminded,
    missing_fragments)."""
    today = date.fromisoformat(state["today"])
    interval = int(state.get("interval_days") or INTERVAL_DAYS)
    prs = [pr for pr in state.get("open_prs", []) if is_release_pr(pr)]
    if len(prs) > 1:
        return {"action": "wait", "why": "more than one release PR is open: "
                + ", ".join(f"#{pr['number']}" for pr in prs) + "; close all but one"}
    return _open_pr_action(prs[0], today, interval) if prs else _due_action(state, today, interval)


_BLOCKED = re.compile(r"Release v(\d+\.\d+\.\d+) is blocked")


def blockers(issues: list[dict[str, Any]], version: str, tags: set[str]) -> tuple[list[str], list[tuple[int, str]]]:
    """Of the open ``release-blocker`` issues: those that stop releasing ``version``, and those its release closes.
    A failed run's own issue (``Release vX.Y.Z is blocked``) is what a later run retries, not a blocker: this
    version's, or an untagged older version's whose notes this release folds in. Any other issue blocks, a newer
    version's too: an older release cannot carry its notes."""
    def key(text: str) -> tuple[int, ...]:
        return tuple(int(part) for part in text.split("."))

    blocking, close = [], []
    for issue in issues:
        match = _BLOCKED.fullmatch(str(issue.get("title", "")))
        if match and match.group(1) == version:
            close.append((issue["number"], "released"))
        elif match and f"v{match.group(1)}" not in tags and key(match.group(1)) < key(version):
            close.append((issue["number"], "folded"))
        else:
            blocking.append(f"#{issue['number']} {issue.get('title', '')}")
    return blocking, close


def body(summary: dict[str, Any], gate_url: str) -> str:
    """The release PR description: never the notes themselves (a PR body holds 65,536 characters)."""
    counts = summary.get("counts", {})
    rows = "\n".join(f"| {name} | {count} |" for name, count in counts.items())
    problems = summary.get("problems") or []
    form = summary.get("form")
    notes = (f"form {form} of 4, {summary.get('characters', 0):,} of {summary.get('budget', 0):,} characters"
             if form else f"**do not fit** ({summary.get('characters', 0):,} characters)")
    lines = [
        MARKER,
        f"Release **{summary['version']}** (after {summary['previous']}): {summary['bump']}.",
        "",
        "| Category | Entries |", "|---|---|", rows,
        "",
        f"- Release notes: {notes}. The full section is this PR's change to `dokimi/CHANGELOG.md`;"
        " edit it there and the notes follow.",
        f"- Entries without a bold lead-in: {summary.get('entries_without_lead_in', 0)} "
        "(the shortened notes show their first sentence instead).",
        f"- Release gate dry run on this branch: {gate_url or 'not started'}.",
        "",
        "Merging starts the release: the gate runs again on the merge commit, then the Release is created and,"
        " after the `pypi` approval, uploaded. Close this PR with the `skip-release` label to skip this cycle.",
    ]
    if problems:
        lines += ["", "**Problems found:**", *[f"- {p}" for p in problems]]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    st = sub.add_parser("state", help="read the state decide() needs from GitHub, through gh")
    st.add_argument("--repo", required=True)
    st.add_argument("--event", required=True)
    st.add_argument("--interval", default="", help="days between releases; empty: the default")
    st.add_argument("--bot", default="", help="the release App's login; a commit by anyone else is an edit")
    st.add_argument("--changelog-d", type=Path, default=Path("changelog.d"))
    d = sub.add_parser("decide")
    d.add_argument("--state", type=Path, required=True)
    b = sub.add_parser("body")
    b.add_argument("--summary", type=Path, required=True)
    b.add_argument("--gate-url", default="")
    bl = sub.add_parser("blockers", help="which open release-blocker issues stop this release, or it closes")
    bl.add_argument("--version", required=True)
    bl.add_argument("--issues", type=Path, required=True, help="gh issue list --json number,title")
    bl.add_argument("--show", choices=("blocking", "close"), required=True)
    args = parser.parse_args(argv)
    if args.command == "state":
        print(json.dumps(gather(args.repo, args.event, datetime.now(timezone.utc).date(), args.changelog_d,
                                interval=args.interval, bot=args.bot), indent=1))
    elif args.command == "blockers":
        tags = set(subprocess.run(["git", "tag", "--list", "v*"], capture_output=True, text=True,
                                  check=True).stdout.split())
        blocking, close = blockers(json.loads(args.issues.read_text(encoding="utf-8")), args.version, tags)
        print("\n".join(blocking if args.show == "blocking" else [f"{n}\t{why}" for n, why in close]))
    elif args.command == "decide":
        print(json.dumps(decide(json.loads(args.state.read_text(encoding="utf-8")))))
    else:
        sys.stdout.write(body(json.loads(args.summary.read_text(encoding="utf-8")), args.gate_url))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
