#!/usr/bin/env python3
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Freeze selected host Markdown and run Dokimi on private review copies."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.parse import quote


def read_note(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"expected regular note: {path}")
        content = stream.read()
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path}: not UTF-8 text") from exc
    return content


def collect(root, layout):
    def directory(path):
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError(f"expected directory: {path}")
        return path

    def tree(path):
        for item in sorted(directory(path).iterdir()):
            if item.name.startswith("."):
                continue
            if item.is_symlink():
                raise ValueError(f"linked wiki path: {item}")
            if item.is_dir():
                yield from tree(item)
            elif item.suffix.lower() == ".md":
                yield item

    directory(root)
    wanted = {
        "hermes": ["MEMORY.md", "USER.md"],
        "hermes-wiki": ["index.md"],
    }[layout]
    paths = [root / name for name in wanted if os.path.lexists(root / name)]
    if layout == "hermes-wiki":
        for name in ("wiki", "notes"):
            if os.path.lexists(root / name):
                paths.extend(tree(root / name))
    return {p.relative_to(root).as_posix(): read_note(p) for p in paths}


def topic_name(name):
    named = {
        "MEMORY.md": "agent-memory.md",
        "USER.md": "user-profile.md",
        "index.md": "provider-index.md",
    }
    if name in named:
        return named[name]
    return "note-" + hashlib.sha256(name.encode()).hexdigest() + ".md"


def freeze(args):
    if args.source.is_symlink():
        raise ValueError("choose the physical Hermes memory directory")
    root = args.source.resolve(strict=True)
    target = args.out.resolve()
    if target.is_relative_to(root):
        raise ValueError("choose an output directory outside the source")
    notes = collect(root, args.layout)
    if not notes:
        raise ValueError(f"no {args.layout} notes at {root}")
    if collect(root, args.layout) != notes:
        raise ValueError("notes changed during capture; retry")
    mapping = {name: topic_name(name) for name in sorted(notes)}
    target.mkdir(mode=0o700)
    try:
        store = target / "store"
        store.mkdir(mode=0o700)
        index = []
        for name, topic in mapping.items():
            (store / topic).write_bytes(notes[name])
            label = quote(name, safe="/-_.")
            index.append(f"- [{label}]({topic})")
        (store / "MEMORY.md").write_text("\n".join(index) + "\n", encoding="utf-8")
        manifest = {"version": 1, "layout": args.layout, "paths": mapping}
        (target / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
    except BaseException:
        shutil.rmtree(target)
        raise
    return {
        "snapshot": str(target),
        "files": len(mapping),
        "source_bytes": sum(map(len, notes.values())),
    }


def manifest(root):
    doc = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if (
        not isinstance(doc, dict)
        or type(doc.get("version")) is not int
        or doc["version"] != 1
        or doc.get("layout") not in ("hermes", "hermes-wiki")
        or not isinstance(doc.get("paths"), dict)
    ):
        raise ValueError("unsupported snapshot manifest")
    if any(topic_name(name) != topic for name, topic in doc["paths"].items()):
        raise ValueError("invalid snapshot path mapping")
    return doc


def verify_live(args):
    frozen = manifest(args.current)
    expected = {
        name: read_note(args.current / "store" / topic)
        for name, topic in frozen["paths"].items()
    }
    actual = collect(args.source, frozen["layout"])
    added = sorted(actual.keys() - expected.keys())
    removed = sorted(expected.keys() - actual.keys())
    modified = sorted(
        name for name in expected.keys() & actual.keys() if expected[name] != actual[name]
    )
    return {
        "status": "drift" if added or removed or modified else "matches",
        "added": added,
        "removed": removed,
        "modified": modified,
    }


def cli(*args, source_paths=None):
    src = os.getenv("DOKIMI_CLI")
    executable = [sys.executable, src] if src else ["dokimi"]
    run = subprocess.run(
        [*executable, "memory", *args, "--json"], stdout=subprocess.PIPE
    )
    report = json.loads(run.stdout) if run.returncode == 0 else None
    if source_paths is not None and run.returncode == 1 and run.stdout:
        # A saved proposal requiring review exits 1 and still carries its operations.
        try:
            report = json.loads(run.stdout)
        except ValueError:
            pass
    mapped = False
    if source_paths is not None and report is not None:
        data = report.get("data", {})
        if isinstance(data, dict) and "operations" in data:
            host_by_topic = {topic: name for name, topic in source_paths.items()}
            data["source_operations"] = [
                {**operation, "source_path": host_by_topic.get(operation["path"])}
                for operation in data["operations"]
            ]
            mapped = True
    if run.returncode:
        # Preserve the native report and paid-call accounting on errors.
        if mapped:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            sys.stdout.buffer.write(run.stdout)
        raise SystemExit(run.returncode)
    return report


def check(args):
    old = manifest(args.before)
    new = manifest(args.current)
    if old["layout"] != new["layout"]:
        raise ValueError("snapshots use different host layouts")
    baseline = str(args.before / "store")
    current = str(args.current / "store")
    if args.command != "brief":
        paths = old["paths"] if args.command == "diff" else new["paths"]
        missing = sorted(set(args.protect) - paths.keys())
        if missing:
            raise ValueError(f"unknown protected paths: {missing}")
        protected_topics = [paths[name] for name in args.protect]
    if args.command == "diff":
        with tempfile.TemporaryDirectory() as tmp:
            protect = Path(tmp) / "protect.json"
            protect.write_text(json.dumps(protected_topics))
            report = cli("diff", baseline, current, "--protect", str(protect))
            return report["data"]
    if args.command == "propose" and os.path.lexists(args.out):
        raise ValueError("choose a new plan path")
    unknown = sorted(set(args.scope or []) - new["paths"].keys())
    if unknown and args.command != "brief":
        raise ValueError(f"unknown scope paths: {unknown}")
    scope = (
        None
        if args.scope is None or unknown
        else ["MEMORY.md", *(new["paths"][n] for n in args.scope)]
    )
    event = {"scope": scope}
    if args.note_file:
        event["note"] = args.note_file.read_text(encoding="utf-8")
    if getattr(args, "if_changed", False) and not event.get("note"):
        change = cli("diff", baseline, current)["data"]
        if not any(change[k] for k in ("added", "modified", "removed")):
            return {
                "status": "skipped",
                "verdict": None,
                "reason": "unchanged snapshots and no event evidence",
                "calls": 0,
                "spent_usd": 0,
                "proposal": None,
            }
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "event.json"
        path.write_text(json.dumps(event))
        if args.command == "brief":
            data = cli("brief", baseline, current, "--event", str(path))["data"]
            fullbytes = sum(
                p.stat().st_size for p in (args.current / "store").iterdir()
            ) + len(event.get("note", "").encode())
            return {
                "mode": data["mode"],
                "reason": data["reason"],
                "unmapped_scope": unknown,
                "selected_source_paths": [
                    n for n, t in new["paths"].items() if t in data["notes"]
                ],
                "selected_payload_bytes": data["payload_bytes"],
                "full_payload_bytes": fullbytes,
                "changed_source_paths": [
                    n for n, t in new["paths"].items() if t in data["changed_paths"]
                ],
                "removed_source_paths": sorted(set(old["paths"]) - new["paths"].keys()),
            }
        flags = (
            ["--dry-run"]
            if args.command == "preview"
            else ["--max-usd", str(args.max_usd), "--out", str(args.out)]
        )
        if args.max_output_tokens is not None:
            flags.extend(["--max-output-tokens", str(args.max_output_tokens)])
        protect = Path(tmp) / "protect.json"
        protect.write_text(json.dumps(protected_topics))
        return cli(
            "dream",
            current,
            "--previous",
            baseline,
            "--event",
            str(path),
            "--protect",
            str(protect),
            "--model",
            args.model,
            *flags,
            source_paths=(old["paths"] | new["paths"]) if args.command == "propose" else None,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("freeze")
    snap.add_argument("layout", choices=["hermes", "hermes-wiki"])
    snap.add_argument("source", type=Path)
    snap.add_argument("out", type=Path)
    live = sub.add_parser("verify-live", help="compare active notes with a reviewed snapshot")
    live.add_argument("current", type=Path)
    live.add_argument("source", type=Path)
    for command in ("brief", "diff", "preview", "propose"):
        p = sub.add_parser(command)
        p.add_argument("before", type=Path)
        p.add_argument("current", type=Path)
        if command != "diff":
            p.add_argument(
                "--scope",
                nargs="*",
                help="complete dependencies, in native paths; omit if unknown",
            )
            p.add_argument("--note-file", type=Path)
        if command != "brief":
            p.add_argument("--protect", nargs="*", default=[])
        if command in ("preview", "propose"):
            p.add_argument(
                "--if-changed",
                action="store_true",
                help="skip identical snapshots with no event evidence",
            )
            p.add_argument("--model", required=True)
            p.add_argument("--max-output-tokens", type=int)
        if command == "propose":
            p.add_argument("--max-usd", required=True, type=float)
            p.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "freeze":
            result = freeze(args)
        elif args.command == "verify-live":
            result = verify_live(args)
        else:
            result = check(args)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if args.command == "verify-live" and result["status"] == "drift":
            raise SystemExit(1)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(2, f"dokimi dream skill: {exc}\n")


if __name__ == "__main__":
    main()
