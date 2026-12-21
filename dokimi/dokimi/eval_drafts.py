# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Draft evals for the uncovered core and rare_critical nodes of a need graph (``eval draft-evals``, #331).

The model writes one draft eval per target node, in the row shape the user's own evals.json rows use (the key of
their expectations is mirrored, see :func:`dokimi.eval_coverage.expectation_key`). The draft then goes through the
same mapper as the user's evals, and is kept only when that mapper maps it to its target node; a miss is reported
and dropped. The drafts are written to their own file, each kept draft names its target, graph digest, model and
prompt version, and the user's evals are never written. A rerun drafts every target again; nothing resumes.
"""

from __future__ import annotations

from typing import Any

from dokimi.eval_coverage import EvalRow, draft_eval_row, graph_digest
from dokimi.eval_coverage_map import _nodes_reply, map_once, secrets_scrubber
from dokimi.novelty.client import SpendCapReached, accepting, parse_json_object
from dokimi.novelty.routing_stop import PERMANENT_REASON, is_run_wide

KIND = "eval_drafts"
PROMPT_VERSION = "eval-drafts.v1"
DEFAULT_KEY = "expectations"  # the skill-creator shape, when no row of the user's evals has an expectation key
TARGET_CLASSES = ("rare_critical", "core")  # rare first: the scarcest nodes get the first paid calls
EXAMPLES = 5  # the user's evals shown to the model as style
EXAMPLE_CHARS = 300
SYSTEM = "You write one agent-skill eval for one node of a need graph. Reply with JSON only."


def draft_prompt(graph: dict, target: dict, examples: list[str], key: str) -> str:
    nodes = "\n".join(f"{n['id']}: {n['text']}" for n in graph["nodes"])
    shown = "\n".join(f"- {text}" for text in examples) or "(none)"
    return (f"NEED GRAPH (id: need)\n{nodes}\n\n"
            f"TARGET NODE ({target['id']}): {target['text']}\n\n"
            f"EXISTING EVALS OF THIS SKILL (for style; do not copy them):\n{shown}\n\n"
            "Write one new eval that tests the target node and no other node: a realistic prompt a user gives the "
            "skill, the output the agent must show, and checks a grader can apply to that output.\n"
            f'Reply ONLY JSON: {{"prompt": "...", "expected_output": "...", "{key}": ["..."]}}')


def parse_draft(reply: str, key: str) -> dict[str, Any]:
    """The draft's prompt, expected output and the list under ``key``; ValueError when the reply is not one."""
    data = parse_json_object(reply, strict=False)
    prompt, expected, checks = data.get("prompt"), data.get("expected_output"), data.get(key)
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("draft has no prompt")
    if not isinstance(expected, str) or not expected.strip():
        raise ValueError("draft has no expected_output")
    if not isinstance(checks, list) or not checks or not all(isinstance(c, str) and c.strip() for c in checks):
        raise ValueError(f"draft needs one or more {key}, each a string")
    return {"prompt": prompt.strip(), "expected_output": expected.strip(), key: [c.strip() for c in checks]}


def draft_row(draft: dict[str, Any], draft_id: str) -> dict[str, Any]:
    """The draft as one evals.json row: its id, then the keys the parsed draft holds."""
    return {"id": draft_id, **draft}


def draft_targets(report: dict) -> list[dict]:
    """The uncovered core and rare_critical nodes of a coverage report: rare_critical first, graph order within."""
    rank = {c: i for i, c in enumerate(TARGET_CLASSES)}
    return sorted((n for n in report["uncovered"] if n["path_class"] in rank), key=lambda n: rank[n["path_class"]])


def _draft_id(node_id: str, taken: set[str]) -> str:
    base = f"draft-{node_id}"
    candidate, number = base, 2
    while candidate in taken:  # never the id of a user's eval, nor of a draft already made
        candidate = f"{base}-{number}"
        number += 1
    return candidate


def _attempt(client: Any, graph: dict, node: dict, draft_id: str, examples: list[str], key: str):
    """One draft call and its self-check: the draft, the node ids the mapper maps it to, and the stop the self-check
    call raised when that call came back with a usable reply (a call with no price: paid for, so it still counts)."""
    reply = client.text(draft_prompt(graph, node, examples, key), system=SYSTEM,
                        accept=accepting(lambda r: parse_draft(r, key)))
    draft = parse_draft(reply, key)
    try:
        return draft, map_once(client, graph, draft_eval_row(draft_row(draft, draft_id), draft_id)), None
    except SpendCapReached as exc:
        if not exc.reply or exc.truncated:
            raise
        try:
            mapped = set(_nodes_reply(exc.reply)["nodes"])
        except ValueError:
            raise exc from None  # the paid reply was unusable: the target is stopped unchecked
        return draft, mapped, exc


def run_drafts(client: Any, graph: dict, targets: list[dict], rows: list[EvalRow], *, root: str, model: str,
               key: str = DEFAULT_KEY) -> dict[str, Any]:
    """Draft and self-check each target in turn; the payload of the ``eval_drafts`` artifact.

    A cap or a permanent provider error stops the run at once: the target in flight is ``stopped`` (unless its
    self-check call came back with a usable reply: then it is judged on that reply first), the rest are
    ``not_attempted``, and the drafts kept so far stay. Any other failed call is one failed target and the run goes
    on. Error text is redacted (the credential variables' values) before it is kept.
    """
    scrub = secrets_scrubber()
    gd = graph_digest(graph)
    taken = {r.id for r in rows}
    examples = [r.text[:EXAMPLE_CHARS].replace("\n", " | ") for r in rows if r.source == "evals.json"][:EXAMPLES]
    evals: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    checked = kept = failed = processed = 0
    stopped: str | None = None
    stop_error: str | None = None

    def error(exc: BaseException, entry: dict[str, Any]) -> bool:
        """Record one failed call on ``entry``; True when the error stops the run."""
        nonlocal failed, stopped, stop_error
        if isinstance(exc, SpendCapReached):
            stopped = exc.reason
        elif isinstance(exc, Exception) and is_run_wide(exc):
            stopped, stop_error = PERMANENT_REASON, scrub(str(exc))[:200] or type(exc).__name__
        else:
            failed += 1
            entry["outcome"] = "failed"
            text = str(exc)
            entry["reason"] = scrub(f"{type(exc).__name__}: {text}" if text else type(exc).__name__)
            return False
        entry["outcome"] = "stopped"
        return True

    for node in targets:
        draft_id = _draft_id(node["id"], taken)
        taken.add(draft_id)
        entry: dict[str, Any] = {"node": node["id"], "path_class": node["path_class"], "draft_id": draft_id}
        entries.append(entry)
        processed += 1
        try:
            draft, mapped, stop = _attempt(client, graph, node, draft_id, examples, key)
        except (SpendCapReached, Exception) as exc:  # noqa: BLE001 - the run decides what each error means
            if error(exc, entry):
                break
            continue
        checked += 1
        if node["id"] in mapped:
            kept += 1
            evals.append({"target": node["id"], "graph_digest": gd, "model": model,
                          "prompt_version": PROMPT_VERSION, "row": draft_row(draft, draft_id)})
            entry["outcome"] = "kept"
        else:
            entry["outcome"] = "missed"
            entry["mapped"] = sorted(mapped)
        if stop is not None:  # the self-check was paid and counted; the run stops after it
            stopped = stop.reason
            break
    return {
        "artifact_name": KIND,
        "draft": True,
        "status": "partial" if stopped or failed else "complete",
        "stopped": stopped,
        "stop_error": stop_error,
        "failed": failed,
        "evals_root": root,
        "graph": {"artifact_name": graph["artifact_name"], "digest": gd},
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "expectation_key": key,
        "self_check": {"checked": checked, "kept": kept, "missed": checked - kept,
                       "hit_rate": round(kept / checked, 4) if checked else None},
        "targets": entries,
        "not_attempted": len(targets) - processed,
        "evals": evals,
    }
