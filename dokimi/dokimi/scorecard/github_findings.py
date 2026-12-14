# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Prepare or publish one GitHub issue per actionable finding."""

import json
import re
from pathlib import Path

from dokimi import process
from dokimi.files import InputError

from .findings import UNSCORED, issue_drafts

_REPOSITORY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9_.-]+")
_TITLE = re.compile(r"^\[(F-[0-9A-F]{12})\] ")


def export(report: dict, repo: str, publish: bool, *, runner: process.Runner = process.run,
           directory: Path | None = None) -> dict:
    if not _REPOSITORY.fullmatch(repo) or repo.partition("/")[2] in {".", ".."}:
        raise InputError("--repo must be a GitHub OWNER/REPO")
    product = {row["id"] for row in report["findings"] if row["type"] not in UNSCORED}
    drafts = [row for row in issue_drafts(report, directory=directory) if row["id"] in product]
    issues = [
        {"id": row["id"], "title": f"[{row['id']}] {' '.join(row['title'].split())}"[:256],
         "body": row["body"], "status": "NOT RUN" if publish else "DRY RUN"}
        for row in drafts
    ]
    result = {"repository": repo, "issues": issues, "status": "complete"}
    if not publish or not issues:
        return result
    try:
        existing = _existing(repo, runner)
    except (OSError, ValueError):
        return {**result, "status": "partial", "reason": "could not list existing GitHub issues"}
    for issue in issues:
        url = existing.get(issue["id"])
        if url:
            issue.update(status="EXISTS", url=url)
            continue
        try:
            body = json.dumps({key: issue[key] for key in ("title", "body")})
            url = _api(runner, ["--method", "POST", f"repos/{repo}/issues", "--input", "-", "--jq", ".html_url"],
                       body=body).strip()
            if not url.casefold().startswith(f"https://github.com/{repo}/issues/".casefold()):
                raise ValueError("unexpected issue URL")
        except (OSError, ValueError):
            issue["status"] = "INCONCLUSIVE"
            return {**result, "status": "partial", "reason": "could not confirm issue creation"}
        issue.update(status="CREATED", url=url)
        existing[issue["id"]] = url
    return result


def _existing(repo: str, runner: process.Runner) -> dict[str, str]:
    output = _api(runner, [f"repos/{repo}/issues?state=all&per_page=100", "--paginate",
                           "--jq", ".[] | select(has(\"pull_request\") | not) | [.title,.html_url] | @json"])
    existing = {}
    for line in output.splitlines():
        title, url = json.loads(line)
        if match := _TITLE.match(title):
            existing[match[1]] = url
    return existing


def _api(runner: process.Runner, options: list[str], *, body: str | None = None) -> str:
    result = runner(["gh", "api", "--hostname", "github.com", *options], timeout=120, input=body,
                    env=process.Env.inherit({"GH_PROMPT_DISABLED": "1"}))
    if not result.ok or result.truncated:
        raise ValueError("GitHub API call could not be verified")
    return result.stdout
