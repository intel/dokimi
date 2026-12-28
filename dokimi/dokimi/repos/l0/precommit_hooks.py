# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``precommit_hook`` claim: a hook of ``pre-commit run <hook>``, or one the guidance names in prose, against the ids and aliases of the config (#2086).

In prose only a code span next to the word ``hook`` (:mod:`.next_to`) is one: most hyphenated names in guidance are packages."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .branches import PRE_COMMIT, load
from .identifiers import is_identifier

if TYPE_CHECKING:
    from .core import Scan
    from .next_to import Placed

KIND = "precommit_hook"
_SHAPE = re.compile(r"(?=[0-9_-]*[a-z])[a-z0-9]+(?:[-_][a-z0-9]+)*")  # lowercase words and digits, a letter among them
_NOT_HOOKS = frozenset({"pre-commit", "pre-commit-hooks", "pre-commit-config"})  # the tool, the hooks repository, the config
# githooks(5): the scripts git itself runs, which have the shape of an id
_GIT_HOOKS = frozenset({
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-merge-commit", "prepare-commit-msg", "commit-msg",
    "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive", "update", "proc-receive",
    "post-receive", "post-update", "reference-transaction", "push-to-checkout", "pre-auto-gc", "post-rewrite",
    "sendemail-validate", "fsmonitor-watchman", "p4-changelist", "p4-prepare-changelist", "p4-post-changelist",
    "p4-pre-submit", "post-index-change",
})


def _hooks(scan: Scan) -> dict[str, int] | None:
    """Each hook id and alias of the config -> its line; None when the repository has no config, none for one that is not valid YAML."""
    def make() -> dict[str, int] | None:
        if PRE_COMMIT not in scan.file_set:
            return None
        cfg = load(scan, PRE_COMMIT)
        found: dict[str, int] = {}
        repos = cfg.get("repos") if isinstance(cfg, dict) else None
        for repo in repos if isinstance(repos, list) else []:
            hooks = repo.get("hooks") if isinstance(repo, dict) else None
            for h in hooks if isinstance(hooks, list) else []:
                for name in (h.get("id"), h.get("alias")) if isinstance(h, dict) else ():
                    if isinstance(name, str):
                        found.setdefault(name, getattr(name, "line", 0))
        return found
    return scan.cached("pre-commit", make)


def verdict(scan: Scan, hook: str) -> tuple[str, str]:
    """``(status, why)`` of the hook a ``pre-commit run <hook>`` names; ``unresolved`` when the config is there and was not read."""
    if unread := scan.unread_reason(PRE_COMMIT):
        return "unresolved", f"{PRE_COMMIT} was not read ({unread})"
    hooks = _hooks(scan)
    if hooks is None:
        return "fail", f"the repository has no {PRE_COMMIT}"
    if hook in hooks:
        return "ok", f"hook id in {PRE_COMMIT}:{hooks[hook]}"
    return "fail", "no hook with this id or alias"


def check(scan: Scan, file: str, spans: list[Placed]) -> None:
    """A claim for each code span next to the word ``hook`` with the shape of a hook id, when the pre-commit adapter is on.

    A name of git's own hooks is no claim unless the config is read and has it, and neither is a snake_case one, which is an
    ``identifier`` claim already (``pytest_configure``). One word that the config lacks is ``unresolved``: as likely a hook of another tool."""
    if "pre-commit" not in scan.adapters:
        return
    for s in spans:
        if "hook" not in s.words or s.text in _NOT_HOOKS or not _SHAPE.fullmatch(s.text) or is_identifier(s.text):
            continue
        status, why = verdict(scan, s.text)
        if status != "ok" and s.text in _GIT_HOOKS:
            continue
        if status == "fail" and s.text.isalnum():
            status, why = "unresolved", f"{why}; one word may name a hook of another tool"
        scan.add(file, s.line, KIND, s.text, status, why, s.ctx)
