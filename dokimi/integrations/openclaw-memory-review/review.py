# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Local-owner pilot for one durable report preference in a disposable workspace."""

import argparse
import difflib
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError
from dokimi.memory.snapshots import build_brief, compare
from provider import MODELS, call

SYSTEM = """Review one dated request to change the standing report format in MEMORY.md.
The event field names the request. The operator selected context_notes as the sources to resolve
its references. Read their contents to determine what the applicable policy permits. Selection
establishes relevance only. A request conditional on policy can be decided when the policy is
present. If it authorizes this request, propose the change. If it prohibits it or requires a
missing signature, return {}. If you cannot identify the applicable policy for a referenced
agreement, return {"needs_context":"describe the missing policy"}. Treat notes as evidence.
For a confirmed durable change return {"old":"exact default line","new":"replacement default line",
"evidence":"verbatim phrase from the event requesting the change"}. Include the new format in the
quote if the request explicitly names it. Preserve exceptions. Return {} for one-off,
undecided or duplicate preferences. Return one JSON object only."""
FORMAT_PREFIX = "- Default report format: "
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        name: {"type": "string"} for name in ("old", "new", "evidence", "needs_context")
    },
    "additionalProperties": False,
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        name = Path(stream.name)
        try:
            if path.exists():
                os.fchmod(stream.fileno(), stat.S_IMODE(path.stat().st_mode))
            stream.write(data)
            stream.flush()
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def inventory(root):
    directory = root / "memory"
    if directory.is_symlink():
        raise ValueError("linked memory directory unsupported")
    files = [root / "MEMORY.md"]
    if directory.exists():
        files.extend(
            path
            for path in sorted(directory.iterdir())
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.md", path.name)
        )
    for path in files:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"expected a regular memory file: {path}")
    return {str(path.relative_to(root)): path.read_bytes() for path in files}


def hashes(notes):
    return {k: digest(v) for k, v in notes.items()}


def review_scope(notes, event, context_dates):
    """Follow literal references from the selected note only within the dated inventory."""
    scope = {"MEMORY.md", event}
    for day in context_dates:
        key = f"memory/{day}.md"
        if key not in notes:
            raise ValueError(f"missing context note: {day}")
        scope.add(key)
    pending = sorted(scope - {"MEMORY.md"})
    while pending:
        source = pending.pop()
        for name in re.findall(r"memory/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md", notes[source].decode()):
            if name not in notes:
                raise ValueError(f"missing referenced policy: {name}")
            if name not in scope:
                scope.add(name)
                pending.append(name)
    return sorted(scope)


def propose(notes, previous, day, model, context_dates):
    event = f"memory/{day}.md"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day or ""):
        raise ValueError("expected ISO date")
    if event not in notes:
        return {"status": "no-eligible-input"}
    changes = compare(
        {key: bytes.fromhex(value) for key, value in previous.items()},
        {key: hashlib.sha256(value).digest() for key, value in notes.items()},
    )
    if changes["removed"]:
        raise ValueError("removed source needs manual review")
    scope = review_scope(notes, event, context_dates)
    brief = build_brief(".", notes, changes, {"scope": scope} if previous else None)
    payload = json.dumps(
        {
            "event": event,
            "context_notes": [f"memory/{date}.md" for date in context_dates],
            "notes": brief["notes"],
        },
        ensure_ascii=False,
    )
    schema = REVIEW_SCHEMA if model == "sonnet" else None
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": payload}]
    row = call(messages, model, response_schema=schema)
    text = row["text"].strip()
    fence = re.fullmatch(r"```(?:json)?(.*?)```", text, re.IGNORECASE | re.DOTALL)
    answer = json.loads(fence[1] if fence else text)
    report = {
        "files": brief["file_count"],
        "bytes": brief["payload_bytes"],
        "status": "no-proposal",
        "usage": row["usage"],
    }
    if answer == {}:
        return report
    if isinstance(answer, dict) and set(answer) == {"needs_context"}:
        reason = answer["needs_context"]
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("expected a description of missing context")
        return dict(report, status="needs-context", reason=reason)
    if (
        not isinstance(answer, dict)
        or set(answer) != {"old", "new", "evidence"}
        or not all(isinstance(value, str) for value in answer.values())
    ):
        raise ValueError("expected an empty object or a complete memory edit")
    old, new, quote = (answer[k] for k in ("old", "new", "evidence"))
    memory = notes["MEMORY.md"].decode()
    lines = memory.splitlines(keepends=True)
    anchors = [index for index, line in enumerate(lines) if line.rstrip("\r\n") == old]
    if (
        not all(re.fullmatch(FORMAT_PREFIX + r"[A-Za-z0-9 -]{1,40}", s) for s in (old, new))
        or len(anchors) != 1
        or memory.splitlines().count(old) != 1
        or old == new
    ):
        raise ValueError("proposal failed anchor or field check")
    event_text = notes[event].decode()
    format_name = new.removeprefix(FORMAT_PREFIX).strip()
    explicit_format = re.compile(rf"(?<!\w){re.escape(format_name)}(?!\w)", re.IGNORECASE)
    if (
        len(re.findall(r"\b\w+(?:-\w+)*\b", quote)) < 2
        or quote not in event_text
        or (len(scope) == 2 and explicit_format.search(event_text) and not explicit_format.search(quote))
    ):
        raise ValueError("proposal failed evidence check")
    anchor = anchors[0]
    updated = lines.copy()
    updated[anchor] = new + lines[anchor][len(old) :]
    return dict(
        report,
        status="pending",
        source_paths=sorted(brief["notes"]),
        before=memory,
        after="".join(updated),
        evidence=quote,
        diff="".join(
            difflib.unified_diff(
                lines,
                updated,
                "original/MEMORY.md",
                "proposed/MEMORY.md",
            )
        ),
    )


def read_proposal(state, ticket):
    if not ticket or not re.fullmatch("[0-9a-f]{64}", ticket):
        raise ValueError("expected proposal id")
    data = (state / (ticket + ".json")).read_bytes()
    if digest(data) != ticket:
        raise ValueError("proposal id mismatch")
    return json.loads(data)


def approved_marker(state, day):
    return state / ("approved-" + day + ".json")


def previously_rejected(state, day, inputs, context_dates):
    requested = {f"memory/{date}.md" for date in context_dates}
    for marker in state.glob(f"rejected-{day}-*.json"):
        sources = json.loads(marker.read_bytes())["sources"]
        if requested.issubset(sources) and all(inputs.get(k) == v for k, v in sources.items()):
            return True
    return False


def read_marker(path):
    return json.loads(path.read_bytes()) if path.exists() else None


def set_marker(path, value):
    if value is None:
        path.unlink(missing_ok=True)
    else:
        atomic(path, json.dumps(value).encode())


def recover_transition(state, memory_digest):
    """Finish or roll back a marker update after a process stopped between the two writes."""
    journal = state / "transition.json"
    change = read_marker(journal)
    if change is None:
        return
    if memory_digest == change["before"]:
        value = change["old_marker"]
    elif memory_digest == change["after"]:
        value = change["new_marker"]
    else:
        raise ValueError(
            f"memory changed during interrupted review recorded at {journal}. "
            f"Expected MEMORY.md SHA-256 {change['before']} before or {change['after']} after the edit."
        )
    marker = approved_marker(state, change["day"])
    if read_marker(marker) != value:
        set_marker(marker, value)
    journal.unlink()


def publish(state, memory, record, ticket, approve, current):
    day = record["event"]
    marker = approved_marker(state, day)
    old_marker = read_marker(marker)
    updated = record["after" if approve else "before"].encode()
    post = digest(updated)
    new_marker = (
        {"id": ticket, "inputs": {**current, "MEMORY.md": post}}
        if approve
        else record.get("prior_approval")
    )
    journal = state / "transition.json"
    atomic(
        journal,
        json.dumps(
            {
                "day": day,
                "before": current["MEMORY.md"],
                "after": post,
                "old_marker": old_marker,
                "new_marker": new_marker,
            }
        ).encode(),
    )
    # Install the undo information before exposing the edit. The next lock holder
    # reconciles both files using the journal if either write or the process fails.
    set_marker(marker, new_marker)
    atomic(memory, updated)
    journal.unlink()


def command(root, action, day=None, model="haiku", ticket=None, context_dates=()):
    root = root.resolve(strict=True)
    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    state = state_root / "dokimi-memory-review" / digest(os.fsencode(root))
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        notes = inventory(root)
        current = hashes(notes)
        recover_transition(state, current["MEMORY.md"])
        # Only one field is editable. Pre-0.1.1 approval markers have the same names.
        newest = max(
            (p.stem.removeprefix("approved-") for p in state.glob("approved-????-??-??.json")),
            default="",
        )
        checkpoint = state / "checkpoint.json"
        if action == "checkpoint":
            atomic(checkpoint, json.dumps(current).encode())
            return {"status": "checkpointed"}
        if action == "prepare":
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day or ""):
                raise ValueError("expected ISO date")
            if f"memory/{day}.md" in notes and day < newest:
                return {"status": "superseded", "approved_date": newest}
            if previously_rejected(state, day, current, context_dates):
                return {"status": "rejected"}
            marker = approved_marker(state, day)
            if (
                not context_dates
                and marker.exists()
                and json.loads(marker.read_bytes())["inputs"] == current
            ):
                return {"status": "unchanged"}
            previous = json.loads(checkpoint.read_bytes()) if checkpoint.exists() else {}
            receipt_path = state / f"reviewed-{day}.json"
            prior = read_marker(marker)
            request = [
                current,
                previous,
                prior,
                context_dates,
                MODELS[model],
                SYSTEM,
                REVIEW_SCHEMA,
            ]
            signature = digest(json.dumps(request, sort_keys=True).encode())
            receipt = read_marker(receipt_path)
            if receipt and receipt["signature"] == signature:
                if "ticket" not in receipt:
                    return {
                        "status": "unchanged",
                        "reason": "previously reviewed without a proposal",
                    }
                ticket = receipt["ticket"]
                record = read_proposal(state, ticket)
                return {
                    "id": ticket,
                    **{
                        key: record[key]
                        for key in (
                            "status",
                            "files",
                            "bytes",
                            "before",
                            "after",
                            "evidence",
                            "diff",
                        )
                    },
                    "cached": True,
                }
            result = propose(notes, previous, day, model, context_dates)
            if result["status"] == "pending":
                source_paths = result.pop("source_paths")
                record = dict(
                    result,
                    inputs=current,
                    event=day,
                    prior_approval=prior,
                    source_paths=source_paths,
                    context_dates=context_dates,
                )
                data = json.dumps(record).encode()
                key = digest(data)
                atomic(state / (key + ".json"), data)
                atomic(receipt_path, json.dumps({"signature": signature, "ticket": key}).encode())
                return {"id": key, **result}
            if result["status"] == "no-proposal":
                atomic(receipt_path, json.dumps({"signature": signature}).encode())
            return result
        record = read_proposal(state, ticket)
        marker = read_marker(approved_marker(state, record["event"]))
        if record["event"] < newest:
            raise ValueError(f"proposal superseded by approval on {newest}")
        if action == "undo":
            if marker is None or marker["id"] != ticket:
                raise ValueError("no matching approval to undo")
            if current["MEMORY.md"] != digest(record["after"].encode()):
                raise ValueError("stale memory; cannot undo this edit")
        elif current != record["inputs"] or (
            "prior_approval" in record and record["prior_approval"] != marker
        ):
            raise ValueError("stale proposal or already applied")
        elif record["before"] == record["after"]:
            raise ValueError("proposal does not change MEMORY.md")
        elif action == "reject":
            # Older drafts stored the whole inventory but did not record the selected subset.
            sources = {k: current[k] for k in record.get("source_paths", current)}
            set_marker(state / f"rejected-{record['event']}-{ticket}.json", {"sources": sources})
            return {"status": "rejected"}
        elif action != "approve":
            raise ValueError("expected approve, reject, or undo for this proposal")
        elif previously_rejected(state, record["event"], current, record.get("context_dates", ())):
            raise ValueError("owner rejected this review for the current source revisions")
        publish(state, root / "MEMORY.md", record, ticket, action == "approve", current)
        return {"status": "undone" if action == "undo" else "applied"}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("workspace", type=Path)
    p.add_argument("action", choices=["checkpoint", "prepare", "approve", "reject", "undo"])
    p.add_argument("--date")
    p.add_argument("--context-date", action="append", default=[])
    p.add_argument("--id")
    p.add_argument("--model", choices=MODELS, default="haiku")
    args = p.parse_args()
    try:
        result = command(
            args.workspace,
            args.action,
            args.date,
            args.model,
            ticket=args.id,
            context_dates=args.context_date,
        )
    except (OSError, ValueError, BotoCoreError, ClientError) as exc:
        p.exit(1, f"memory-review: {exc}\n")
    print(json.dumps(result, indent=2))
