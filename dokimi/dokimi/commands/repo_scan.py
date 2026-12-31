# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo scan` helpers kept out of commands/repo.py, which is at its size cap: the `--typecheck` check, the text
report, the reason and gate of a failed --json or --fail-on fail run, and the run directory of `--out-dir`."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections.abc import Callable, Iterable
from pathlib import Path
import posixpath
import re
import sys
from typing import Any

from dokimi.commands.repo_online import dead_link_findings
from dokimi.files import InputError, read_json_input


def loaded_with_default(tree, manifest) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The rules and the Markdown ``@`` imports Claude Code loads with the default guidance, and the warnings of the rules
    budget does not count (a linked ``.claude/rules``); for a written manifest the rules and imports are () and the
    warnings are the guidance paths the tree could not look at.

    The default globs name CLAUDE.md but not what it pulls in: a stale path in a ``.claude/rules`` file or an
    imported file reaches the agent as surely as one in CLAUDE.md. They are named by path, not glob, so a repository
    without rules gets no warning for them. A written manifest scans what it says. Only a skipped path the scan would
    have checked (a guidance or ``also_scan`` glob, a rule, a guidance name, an import, a directory) makes it incomplete;
    any other is only a budget warning. A skipped Bazel build input is left to ``scan_repo``.
    """
    if manifest.path != "<default>":
        tree.files()  # fills ``skipped``: listed paths the tree could not look at
        return (), _skipped_guidance(tree, manifest)  # a written manifest scans what it says, not the profile's names
    from dokimi.repos.budget import RULE_GLOB, budget
    from dokimi.repos.harness_profile import load_profile

    p = load_profile("claude-code")
    inventory = budget(tree, p.guidance_names, p.import_max_depth, p.reads_claude_rules,
                       claude_displaces_agents=p.claude_displaces_agents, follow_imports=p.follows_imports)
    entries = inventory["entries"]
    # a rule the tree cannot list (a link to a directory, a dangling link) is not checked, so the scan is incomplete
    from dokimi.repos.budget import imported_by

    md = [x for x in getattr(tree, "skipped_paths", ()) if x.endswith(".md")]
    routes = _link_routes(tree, md)  # an import through a linked directory names the link's path, not the file's
    imported = frozenset(routes.get(x, x) for x in imported_by(
        tree, md + list(routes), p.guidance_names, p.import_max_depth, p.reads_claude_rules,
        claude_displaces_agents=p.claude_displaces_agents, follow_imports=p.follows_imports)) if md else frozenset()
    skipped = set(getattr(tree, "skipped", ()))
    kept = set(_skipped_guidance(tree, manifest, p.guidance_names, p.reads_claude_rules, imported))
    not_counted = tuple(w for w in inventory["warnings"] if "are not counted" in w and (w not in skipped or w in kept))
    # Only Markdown is read as guidance: an `@package.json` import is loaded, but its text is no guidance claims
    listed = set(tree.files())
    # budget lists a rule or import that is also a guidance name (CLAUDE.local.md, or a rule linked to it) as guidance,
    # not as a rule or import: such a guidance entry that loads and that the default globs do not match is checked too
    from dokimi.repos.guidance_globs import matches_guidance

    def _unmatched_guidance(e) -> bool:
        return (e["kind"] == "guidance" and e["when"] != "off"
                and not matches_guidance(manifest.guidance_globs, e["path"]))

    reached = ((e["kind"], _listed(tree, listed, e["path"])) for e in entries
               if e["kind"] in ("rule", "import") or _unmatched_guidance(e))
    # a rule or a guidance name is checked whatever it links to; an import only when it is Markdown
    # budget folds a rule linked to a guidance name into that name, so the rule path is named here too
    linked = (_listed(tree, listed, f) for f in sorted(listed) if p.reads_claude_rules and RULE_GLOB.match(f))
    loaded = tuple(dict.fromkeys([p for kind, p in reached if p is not None
                                  and (kind != "import" or _target(tree, p).endswith(".md"))]
                                 + [t for t in linked if t is not None]))
    # a file the default globs match is checked anyway, so the note counts only the files they do not match
    new = [p for p in loaded if not matches_guidance(manifest.guidance_globs, p)]
    if new:
        print(f"note: also checking {len(new)} files Claude Code loads beyond the default globs: rules, @ imports, "
              "and guidance names such as CLAUDE.local.md", file=sys.stderr)
    return loaded, not_counted


def _link_routes(tree, paths: list[str]) -> dict[str, str]:
    """For each of ``paths`` under a directory a link points to, the path through that link, mapped to the path.

    A skipped ``d/context.md`` is imported as ``lnk/context.md`` when ``lnk`` links to ``d``; the file cannot be
    resolved, so the import is known only by the link's path."""
    from dokimi.repos import SourceError

    if not paths:
        return {}
    routes: dict[str, str] = {}
    for f in tree.files():
        try:
            target = tree.resolve(f, dirs=True)
        except (SourceError, OSError, ValueError):
            target = _link_target(tree, f)  # a link to a skipped file cannot be resolved: read where it points
            if target is None:
                continue
        if target == f:
            continue
        under = "" if target == "." else target + "/"  # a link to the root: its files are at the link's path
        routes.update({f + "/" + p[len(under):]: p for p in paths if p.startswith(under)})
        if target in paths:
            routes[f] = target
    return routes


_WINDOWS = os.name == "nt"


def _posix(path: str) -> str:
    """``path`` with ``/`` separators and no ``\\\\?\\`` prefix: ``os.readlink`` returns native ones, the tree lists ``/`` paths."""
    if not _WINDOWS:
        return path
    path = path.replace("\\", "/")
    return path[4:] if path.startswith(("//?/", "//./")) else path  # `\\?\C:\repo` is `C:/repo`


def _link_target(tree, path: str) -> str | None:
    """Where ``path`` finally points when a link on it (the file, or a directory above it) is followed
    component by component without resolving the file, which a skipped file does not allow; the path inside
    the tree, or None when no link is on it, there is a loop, or the target is outside the tree."""
    root = getattr(tree, "root", None)
    if root is None:
        return None
    roots = {_posix(r) for r in (os.path.abspath(root), os.path.realpath(root))}
    pending, hops = path.split("/"), 0
    done: list[str] = []
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not done:
                return None
            done.pop()
            continue
        try:
            where = os.readlink(os.path.join(root, *done, part))
        except (OSError, ValueError):
            done.append(part)  # not a link, or below a directory that cannot be searched
            continue
        hops += 1
        if hops > 40:
            return None
        where = _posix(where)
        if posixpath.isabs(where) or (_WINDOWS and re.match(r"[A-Za-z]:/", where)):
            where = re.sub(r"/(?:\.?/)+", "/", where)  # `/repo/./d` is `/repo/d`; a `..` stays, a link may precede it
            inside = [where[len(r) + 1:] or "." for r in roots if where == r or where.startswith(r + "/")]  # a text cut: `..` stays
            if not inside:
                return None
            where, done = inside[0], []
        pending = where.split("/") + pending
    return ("/".join(done) or ".") if hops else None


def _skipped_guidance(tree, manifest, names: tuple[str, ...] = (), rules: bool = False,
                      imported: frozenset[str] = frozenset()) -> tuple[str, ...]:
    """The ``skipped`` warnings of the tree that name a path the scan would check: a file a skipped data file stands
    beside is not guidance, so it does not make the scan incomplete (#959 review of #1028).

    The paths checked are those a guidance glob or an ``also_scan`` glob matches, a rule, a guidance name of the
    profile (``CLAUDE.local.md``), a Markdown file the default guidance imports (``imported``), and a directory
    that could not be listed. A Bazel build input is counted by ``scan_repo``, only when the Bazel adapter is on."""
    from dokimi.repos.budget import RULE_GLOB
    from dokimi.repos.guidance_globs import matches_guidance
    from dokimi.repos.manifest import match_glob

    def checked(path: str) -> bool:
        return (matches_guidance(manifest.guidance_globs, path) or any(match_glob(g, path) for g in manifest.also_scan)
                or bool(rules and RULE_GLOB.match(path)) or posixpath.basename(path) in names
                or path in getattr(tree, "skipped_dirs", ()) or path in imported)  # a directory hides any of them

    paths = getattr(tree, "skipped_paths", ())
    return tuple(w for path, w in zip(paths, getattr(tree, "skipped", ()), strict=True) if checked(path))


def _target(tree, path: str) -> str:
    """The file a listed ``path`` links to, so a ``cfg.md`` link to ``package.json`` is not taken for Markdown."""
    from dokimi.repos import SourceError

    try:
        return tree.resolve(path)
    except (SourceError, OSError, ValueError):
        return path


def tree_link(tree) -> Callable[[str], bool]:
    """Whether a path the tree lists is a symlink: it resolves to another path, or to none (a dangling link or a loop)."""
    from dokimi.repos import SourceError

    def is_link(path: str) -> bool:
        try:
            return tree.resolve(path, dirs=True) != path
        except (SourceError, OSError, ValueError):
            return True

    return is_link


def tree_dirs(tree) -> set[str]:
    """The directories the scan counts as present: those of the tracked files and the submodules a checkout holds."""
    from dokimi.repos.l0.core import Scan

    return Scan(tree, frozenset()).dir_set


def tree_is_dir(tree) -> Callable[[str], bool]:
    """Whether a path is a directory of the tree or a link to one, by the test a glob ending in ``/`` matches with."""
    from dokimi.repos.l0.core import Scan

    return Scan(tree, frozenset())._is_dir


def _listed(tree, listed: set[str], path: str) -> str | None:
    """``path`` as the tree lists it: an import through a linked directory (``@lnk/x.md``) is the file it reaches."""
    from dokimi.repos import SourceError

    if path in listed:
        return path
    try:
        target = tree.resolve(path)
    except (SourceError, OSError, ValueError):
        return None
    return target if target in listed else None


def read_baseline(args: argparse.Namespace) -> tuple[dict, str] | None:
    """--baseline FILE|baseline:NAME, read before the scan: the earlier report and its source (a name reads the
    repo_readiness.v1 report of the run it points to, and records its path), or None without --baseline; a file
    that cannot be read is exit 2. :func:`dokimi.repos.l0.config.apply_baseline` marks the claims it also fails."""
    from dokimi.runs.baseline import is_ref, resolve_ref

    if not getattr(args, "baseline", None):
        return None
    named = is_ref(args.baseline)
    source = resolve_ref(args.baseline, "repo_readiness").as_posix() if named else args.baseline  # a path as given
    doc = read_json_input(source, flag="--baseline")
    doc = doc.get("data", doc) if isinstance(doc, dict) and doc.get("schema_version") == "cli_output.v1" else doc
    if not isinstance(doc, dict) or not isinstance(doc.get("claims"), list):
        raise InputError(f"--baseline {source}: not a repo_readiness.v1 report (no claims list)")
    if not all(isinstance(c, dict) for c in doc["claims"]):
        raise InputError(f"--baseline {source}: every entry of claims must be an object")
    config = doc.get("scan_config")
    ignore = config.get("ignore") if isinstance(config, dict) else None
    if ignore is not None and (not isinstance(ignore, list) or not all(
            isinstance(e, dict) and (e.get("kind") is None or isinstance(e["kind"], str)) for e in ignore)):
        raise InputError(f"--baseline {source}: scan_config.ignore must be a list of objects whose kind is a string or absent")
    return doc, source


def refuse_run_files(args: argparse.Namespace) -> None:
    """With --out-dir, before the scan: --out is a file outside every run directory that does not hold it, as for
    any run's copy, and one a save can write (docs/run-directories.md, `repo scan`); ``open_run`` refuses a
    directory that is taken."""
    from dokimi.commands._output import check_artifact_output
    from dokimi.runs.rundir import refuse_copies

    if args.out_dir is None:
        return
    refuse_copies(Path(args.out_dir), [("--out", args.out)])
    if args.out:
        check_artifact_output(args.out)


def scan_failed(payload: dict, gate: bool) -> bool:
    """Whether the scan failed, as its --json document says: under --fail-on fail (``gate``) a failing claim the
    baseline does not hold or an incomplete scan, and with or without it a --static output that was not merged."""
    from dokimi.repos.l0.config import new_failures

    static = payload["static"]
    return bool(gate and (new_failures(payload) or payload["incomplete"]) or (static is not None and static["errors"]))


def grading_inputs(static: Any, check, base: tuple[dict, str] | None) -> dict:
    """The inputs beside the tree that decide whether a claim fails, as the plan pins them: the digest of the --static
    document and of the --baseline report, and the --typecheck tool and interpreter; None for each not given."""
    return {"static": None if static is None else _digest(json.dumps(static, sort_keys=True)),
            "baseline": None if base is None else _digest(json.dumps(base[0], sort_keys=True)),
            "typecheck": None if check is None else [check.tool, check.python]}


def scan_into(args: argparse.Namespace, tree, manifest, loaded: tuple[str, ...],
              scan: Callable[[], dict], grading: dict) -> tuple[dict, Path | None]:
    """The report ``scan`` makes and where the run directory of --out-dir keeps it: ``repo_readiness.v1.json``,
    beside a plan of one cell and its result, all listed in its run.json (docs/run-directories.md, `repo scan`).
    ``loaded`` are the files the scan reads beyond the manifest's globs (:func:`loaded_with_default`), ``grading``
    the flags' inputs the plan's grader pins (:func:`grading_inputs`). Without --out-dir, only the report."""
    from dokimi.artifacts import save_artifact
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    if args.out_dir is None:
        return scan(), None
    with open_run(runs_root().path, out_dir=args.out_dir) as run:
        cell = run.write_plan(_scan_plan(tree, manifest, loaded, grading))["cells"][0]["cell_id"]
        payload = scan()
        path = run.artifact_path("repo_readiness")
        try:
            save_artifact("repo_readiness", payload, path)
        except OSError as exc:  # the run ends failed with this error, and the command exits 2 as for --out
            raise InputError(f"cannot write {path}: {exc.strerror or exc}") from exc
        status, detail = _cell_status(payload, args.fail_on == "fail")
        run.record_cell(cell, status, detail=detail)
    return payload, path


def _scan_plan(tree, manifest, loaded: tuple[str, ...], grading: dict) -> dict:
    """The plan.v1 of a scan: one cell, arm ``scan`` over the repository (task the manifest id), with no model and
    no call. The subject's fingerprint digests the tree's paths and, unpinned, each file's content; the suite's
    hash, the guidance the scan reads (the files its globs match and ``loaded``): the globs, and each file with its
    content's digest. The grader's digest, what decides whether a claim fails: the scan settings it applies
    (:func:`dokimi.repos.l0.config.load_config`), the manifest's build systems and source URL, and ``grading``; and the
    ``guidance.scan_config`` of a manifest that sets it, since a scan that read another file fails the gate (#2223)."""
    from dokimi.repos.l0 import guidance_files
    from dokimi.runner.plan import plan_cells

    sha = getattr(tree, "sha", None)  # a pinned commit pins each file's content, so only the paths are digested
    files = [[f, None if sha else _content_digest(tree, f)] for f in sorted(tree.files())]
    guidance = [[f, _content_digest(tree, f)] for f in sorted(guidance_files(tree, manifest, loaded))]
    suite = {"guidance": list(manifest.guidance_globs), "also_scan": list(manifest.also_scan), "files": guidance}
    expected = {"scan_config": manifest.scan_config} if manifest.scan_config else {}
    return {
        "subjects": [{"id": manifest.id, "kind": "repo", "sha": sha,
                      "fingerprint": _digest(json.dumps(files))}],
        "suites": [{"id": "guidance", "reasons": [manifest.path], "hash": _digest(json.dumps(suite, sort_keys=True))}],
        "models": [None],
        "harnesses": ["repo-scan"],
        "grader": {"id": "l0-claims", "digest": _digest(json.dumps(
            {"config": _applied_settings(tree), "build_systems": sorted(manifest.build_systems),
             "repo_url": manifest.source_url, **expected, **grading}, sort_keys=True))},
        "varied_variable": "none",
        "cells": plan_cells(["scan"], [None], [manifest.id]),
        "budget": {"cells": 1, "agent_calls": 0, "cost_usd": 0},
    }


def _applied_settings(tree) -> dict:
    """The scan settings :func:`dokimi.repos.l0.config.load_config` applies to ``tree``: the policies, each ignore's
    pattern, kind and reason, the file and its errors; not an ignore's line or the warnings, which a comment moves."""
    from dokimi.repos.l0.config import load_config

    config = load_config(tree)
    return {"source": config.source, "errors": list(config.errors), "identifiers": config.identifiers,
            "gitignored": config.gitignored, "generated": config.generated, "dependencies": config.dependencies,
            "ignore": [[i.pattern, i.kind, i.reason] for i in config.ignore]}


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def _content_digest(tree, path: str) -> str | None:
    """The sha256 of a listed file's bytes, or None for one the tree cannot read: the scan reports that one itself."""
    try:
        return hashlib.sha256(tree.read_bytes(path)).hexdigest()
    except (OSError, ValueError):  # a SourceError is a ValueError
        return None


def _cell_status(payload: dict, gate: bool) -> tuple[str, str]:
    """The result.v1 status of the scan's cell and its detail, as the --json verdict goes: ``pass`` or ``fail`` under
    --fail-on fail, else ``inconclusive``, since a scan without the gate is report only. The detail says what the
    verdict or the exit code read: the failing claims the baseline knows, an incomplete scan, an unmerged --static."""
    counts = payload["counts"]
    known = (payload.get("baseline") or {}).get("known")
    static = payload["static"]
    detail = "".join([f"{counts['fail']} of {counts['total']} claims fail",
                      f", {known} known from the baseline" if known else "",
                      "; incomplete" if payload["incomplete"] else "",
                      "; --static output not merged" if static is not None and static["errors"] else ""])
    if not gate:
        return "inconclusive", detail
    return ("fail" if scan_failed(payload, gate) else "pass"), detail


def scan_written(args: argparse.Namespace, saved: Path | None) -> list[str]:
    """What the text report says the scan wrote: --out, then the report in the run directory of --out-dir."""
    written = [args.out] if args.out else []
    if saved is not None:
        written.append(f"{saved} (run directory {saved.parent})")
    return written


def scan_artifacts(args: argparse.Namespace, saved: Path | None) -> dict[str, str] | None:
    """The ``artifacts`` of the --json document: the run directory's report and the --out copy; None without
    --out-dir, as before it."""
    if saved is None:
        return None
    return {"out": str(saved), **({"copy": args.out} if args.out else {})}


def _claim_finding(claim: dict, severity: str) -> dict:
    """The finding of one claim: its status as the code, `<kind>: `<claim>`: <why>` as the message, at its file and line."""
    from dokimi.cli_output import finding

    line = claim.get("line") if type(claim.get("line")) is int and claim["line"] >= 1 else None
    message = f"{claim.get('kind')}: `{str(claim.get('claim'))[:80]}`: {claim.get('why')}"
    if claim.get("baselined"):
        message += " (known: in the baseline)"
    return finding(severity, str(claim.get("status")), message, str(claim.get("file")), line)


def _has_finding(status: str) -> bool:
    """Whether a claim of this status is a finding of its own in the summary: a failure, or an `unresolved*` but `unresolved_ignored`."""
    cls = status.split("_", 1)[0]
    return cls == "fail" or (cls == "unresolved" and status != "unresolved_ignored")


def _changed_findings(base: object, by_file: dict[str, list[dict]]) -> None:
    """Add to ``by_file`` an `info` finding `baseline-changed` (`<kind>: `<claim>`: <old> -> <new>`, at its line) for the first
    ``SHOWN_CHANGED`` claims the `baseline` block lists as changed, leaving out one whose status gives it a finding already
    (a `fail*` or an `unresolved*` other than `unresolved_ignored`)."""
    from dokimi.cli_output import finding
    from dokimi.commands._shared import SHOWN_CHANGED

    own = [c for c in (base.get("changed") if isinstance(base, dict) else None) or []
           if not _has_finding(str(c.get("new")))]
    for c in own[:SHOWN_CHANGED]:
        line = c.get("line") if type(c.get("line")) is int and c["line"] >= 1 else None
        message = f"{c.get('kind')}: `{str(c.get('claim'))[:80]}`: {c.get('old')} -> {c.get('new')} since the baseline"
        by_file.setdefault(str(c.get("file")), []).append(finding("info", "baseline-changed", message, str(c.get("file")), line))


def _ignore_findings(scan_config: object) -> list[dict]:
    """An `info` finding per `[[ignore]]` entry of the scan settings that matched no claim (`unused_ignore`) or only
    claims a setting that is `ignore` settles anyway (`redundant_ignore`), at the entry's header in the settings file."""
    from dokimi.cli_output import finding

    if not isinstance(scan_config, dict) or not isinstance(scan_config.get("source"), str):
        return []
    out = []
    for entry in scan_config.get("ignore") or []:
        if not isinstance(entry, dict):
            continue
        line = entry.get("line") if type(entry.get("line")) is int and entry["line"] >= 1 else None
        what = f"[[ignore]] `{entry.get('pattern')}` (kind {entry.get('kind') or 'any'})"
        if entry.get("hits") == 0:
            out.append(finding("info", "unused_ignore", f"{what} matched no claim; remove it or fix its pattern",
                               scan_config["source"], line))
        elif entry.get("redundant") is True:
            setting, rule = _settled_by(entry)
            out.append(finding("info", "redundant_ignore", f"{what} only matches claims that {setting} = \"ignore\" "
                                                          f"settles ({rule}); remove it", scan_config["source"], line))
    return out


def _settings_findings(scan_config: object, manifest: str | None) -> list[dict]:
    """An `info` finding `settings` naming the settings the scan applied, at the settings file (else the manifest), and
    an `info` finding `settings-hint` naming a setting that is off and would settle an open claim, at the manifest."""
    from dokimi.cli_output import finding
    from dokimi.repos.l0.settings_note import applied_settings_note, open_settings_note

    out = []
    if applied := applied_settings_note(scan_config):
        source = scan_config.get("source") if isinstance(scan_config, dict) else None  # a dict, as the note was made
        out.append(finding("info", "settings", applied, source if isinstance(source, str) else manifest))
    if hint := open_settings_note(scan_config):
        out.append(finding("info", "settings-hint", hint, manifest))
    return out


def _settled_by(entry: dict) -> tuple[object, object]:
    """The setting and rule that settle a redundant entry: its ``settled_by``, else (a report that has only the
    ``gitignore`` field) ``gitignored`` and that rule."""
    by = entry.get("settled_by")
    if isinstance(by, dict) and isinstance(by.get("setting"), str):
        return by["setting"], by.get("rule")
    return "gitignored", entry.get("gitignore")


def _unscanned_findings(scan_config: object, listed: object) -> list[dict]:
    """An `info` finding per `[[unscanned]]` entry that matched no file (`unused_unscanned`), or that matched only docs
    of `referenced_unscanned` that now give no `fail` and no open `unresolved` claim (`stale_unscanned`), at the
    entry's header in the settings file (#1753)."""
    from dokimi.cli_output import finding

    if not isinstance(scan_config, dict) or not isinstance(scan_config.get("source"), str):
        return []
    counts = {item.get("file"): item.get("counts") for item in listed if isinstance(item, dict)} if isinstance(listed, list) else {}
    out = []
    for entry in scan_config.get("unscanned") or []:
        if not isinstance(entry, dict):
            continue
        line = entry.get("line") if type(entry.get("line")) is int and entry["line"] >= 1 else None
        matched = entry.get("matched") or []
        if not matched:
            out.append(finding("info", "unused_unscanned", f"[[unscanned]] entry {entry.get('path')} matched no file; "
                                                          "remove it or fix its path", scan_config["source"], line))
        elif clean := _scans_clean([counts.get(f) for f in matched]):
            docs = "the doc now scans" if len(matched) == 1 else f"the {len(matched)} docs now scan"
            out.append(finding("info", "stale_unscanned", f"[[unscanned]] entry {entry.get('path')}: {docs} clean ({clean}); "
                                                         "drop the entry or list it under guidance.also_scan",
                               scan_config["source"], line))
    return out


def _scans_clean(counts: list) -> str | None:
    """``12 ok, 0 unresolved, 0 fail`` (``3 unresolved (3 ignored)`` when settled ones are) for docs whose counts hold no
    `fail` and no open `unresolved` claim, summed; None when one does, or has no counts (an instruction file, a doc not read)."""
    if not all(isinstance(c, dict) for c in counts):
        return None
    ok, unresolved, fail, ignored = (sum(c[k] for c in counts if type(c.get(k)) is int and c[k] > 0)
                                     for k in ("ok", "unresolved", "fail", "ignored"))
    if fail or unresolved > ignored:
        return None
    return f"{ok} ok, {unresolved} unresolved" + (f" ({ignored} ignored)" if ignored else "") + f", {fail} fail"


def scan_subjects(payload: dict, manifest_source: tuple[str, ...] | None = None,
                  tree_files: Iterable[str] = (), verdict: str | None = None, gate: bool = False) -> list[dict]:
    """One subject per guidance file, report-only (`verdict` null) unless a passed gate gives `verdict` `pass`.

    A failing claim is a `warn` finding at its file and line; with `gate` (`--fail-on fail`) one that the gate
    counts (not `baselined`) is an `error` finding, so the annotation that fails the job points at it.

    Every scan warning is a `warn` finding `scan-warning` of one more subject, last, named by the manifest `id`: it exists
    only when it has a finding, guidance file or not, and each finding is at the file its warning is about.
    The docs the guidance names and the scan does not read are an `info` finding `referenced-unscanned` of that subject,
    at the manifest, whose `guidance.also_scan` would list them. A `scan.toml` setting that is off and would settle
    an unresolved claim is an `info` finding `settings-hint` of that subject, at the manifest. The settings the scan
    applied are an `info` finding `settings` of that subject, at `scan_config.source` (the manifest when no file was read),
    for every payload with a `scan_config` dict.
    `manifest_source` are the tree paths a `--manifest-file` was read from (none when it lies outside the tree); None
    takes `repo.manifest` of the payload. `tree_files` are the paths a `<file>: <why>` warning may name besides the guidance files.
    An `[[ignore]]` entry that is unused or redundant is an `info` finding of that subject, at its line of
    the settings file, and so is an `[[unscanned]]` entry that is unused or stale (`_unscanned_findings`).

    A claim whose status class is `unresolved` (`unresolved`, `unresolved_identifier`, ...) other than `unresolved_ignored`
    is an `info` finding, so the summary and the annotations name it; no verdict follows from either.
    With `--baseline`, a claim the `baseline` block lists as changed that has no finding by its status is an `info` finding
    `baseline-changed` at its line, the first 20 of them.
    """
    from dokimi.cli_output import finding
    from dokimi.commands._shared import unscanned_note

    by_file: dict[str, list[dict]] = {}
    for claim in payload.get("claims") or []:
        status = str(claim.get("status", ""))
        cls = status.split("_", 1)[0]
        if cls == "fail":
            if claim.get("baselined"):
                severity = "info"
            elif gate:
                severity = "error"
            else:
                severity = "warn"
        elif cls == "unresolved" and status != "unresolved_ignored":
            severity = "info"
        else:
            continue
        by_file.setdefault(str(claim.get("file")), []).append(_claim_finding(claim, severity))
    for file, dead in dead_link_findings(payload).items():  # --online: a warning, whatever the gate (#2109)
        by_file.setdefault(file, []).extend(dead)
    _changed_findings(payload.get("baseline"), by_file)
    files = [str(f.get("path", f)) if isinstance(f, dict) else str(f) for f in payload.get("files") or []]
    names = sorted(set(files) | set(by_file))
    manifest = _manifest_path(payload, manifest_source)
    named = sorted(set(files) | set(tree_files), key=len, reverse=True)
    warned = [finding("warn", "scan-warning", str(w), _warning_file(payload, str(w), manifest, named))
              for w in payload.get("warnings") or []]
    if note := unscanned_note(payload):
        warned.append(finding("info", "referenced-unscanned", note, manifest))
    warned.extend(_adapters_off_findings(payload))
    warned.extend(_settings_findings(payload.get("scan_config"), manifest))
    warned.extend(_ignore_findings(payload.get("scan_config")))
    warned.extend(_unscanned_findings(payload.get("scan_config"), payload.get("referenced_unscanned")))
    return [{"subject": f, "verdict": verdict, "findings": by_file.get(f, [])} for f in names] + (
        [{"subject": str((payload.get("repo") or {}).get("id") or "repository"), "verdict": verdict,
          "findings": warned}]
        if warned else [])


def _manifest_path(payload: dict, source: tuple[str, ...] | None) -> str | None:
    """The tree path of the manifest the scan read: None for a built-in one or a `--manifest-file` outside the tree.

    With `--manifest-file`, `repo.manifest` is a virtual path, so the caller gives the tree paths the file was read from."""
    if source is not None:
        return source[0] if source else None
    manifest = str((payload.get("repo") or {}).get("manifest") or "")
    return manifest if manifest and not manifest.startswith("<") else None


def _warning_file(payload: dict, warning: str, manifest: str | None, named: list[str]) -> str | None:
    """The file a scan warning is about, from the text the scan writes: None when it names none the scan can place.

    A settings error is at `scan_config["source"]`, a guidance glob or `guidance/also_scan` entry (or an alternative of one) with no match at the manifest
    (when it is in the tree), as is a `guidance/scan_config` file the scan did not read, and
    `guidance file not scanned: <file>: <why>` or `build file not scanned: <file>: <why>` at that file, the longest of `named` that the text starts with. `<file> is not read: ...` (a stray `scan.toml`) is at
    that file."""
    config = payload.get("scan_config") or {}
    if config.get("source") and warning in (config.get("errors") or []):
        return str(config["source"])
    if warning.startswith(("guidance glob matches no file: ", "guidance glob alternative matches no file: ",
                           "guidance/also_scan matches no file: ", "guidance/also_scan alternative matches no file: ",
                           "guidance/scan_config is not the settings file read: ")):
        return manifest
    for prefix in ("guidance file not scanned: ", "build file not scanned: "):
        if warning.startswith(prefix):
            rest = warning.removeprefix(prefix)
            return next((f for f in named if rest.startswith(f + ": ")), None)
    return next((f for f in named if warning.startswith(f + " is not read: ")), None)


def _adapters_off_findings(payload: dict) -> list[dict]:
    """An `info` finding `adapter-off` per entry of `adapters_off` (#1750), with its note as the message, at the first
    place the guidance names a command of that adapter."""
    from dokimi.cli_output import finding
    from dokimi.repos.l0.adapters_off import adapters_off_notes

    out = []
    for note, first in adapters_off_notes(payload):
        file, _, line = first.rpartition(":")
        out.append(finding("info", "adapter-off", note, file or first, int(line) if line.isdigit() else None))
    return out
