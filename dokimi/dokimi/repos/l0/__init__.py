# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""L0 readiness: is a repository's guidance true of its own tree? (contract §8)

:func:`scan_repo` runs the framework's generic claim checks and build-system
adapters on one snapshot, merges the repository's own ``static`` output
(``repo_static.v1``) when one is given, and returns a ``repo_readiness.v1``
payload. No LLM call, no network beyond fetching the snapshot.
"""

from __future__ import annotations

import posixpath
from typing import Any

from ..instruction_rules import detect_instructions
from dokimi.brace_alternatives import expand as expand_braces

from ..guidance_globs import matches_guidance
from ..manifest import RepoManifest, match_glob
from ..source import RepoTree, SourceError
from ..static import STATUS_CLASSES, check_static, status_class
from ..worktree_head import head_of
from .adapters import ADAPTERS, detect
from .adapters_off import adapters_off
from .config import apply_config, load_config
from .core import Claim, Scan
from .declined import hand_over, keep_notes
from .external_links import Probe, external_links
from .fragments import fragment_dirs, is_fragment
from .resolved_before import KEY as RESOLVED_BEFORE
from .typecheck import Check, check_fences
from .unscanned import SETTINGS_KEY, acknowledged_block, acknowledging, described

__all__ = ["ADAPTERS", "Check", "Claim", "Scan", "guidance_files", "scan_repo"]


def guidance_files(tree: RepoTree, manifest: RepoManifest, also: tuple[str, ...] = ()) -> list[str]:
    """Files the manifest's guidance globs and ``also_scan`` match, and the paths ``also`` names, in tree order."""
    named = set(also)
    return [f for f in tree.files() if f in named or matches_guidance(manifest.guidance_globs, f)
            or any(match_glob(p, f) for p in manifest.also_scan)]


def also_scan_docs(files: list[str], manifest: RepoManifest, also: tuple[str, ...] = ()) -> list[str]:
    """The ``files`` that are only ``also_scan`` docs: no guidance glob matches them and ``also`` does not name them."""
    named = set(also)
    return [f for f in files if f not in named and not matches_guidance(manifest.guidance_globs, f)]


def _coverage_warnings(tree: RepoTree, manifest: RepoManifest, files: list[str]) -> tuple[list[str], list[str]]:
    """Warnings about guidance the manifest names but the tree lacks, and those of them that fail a gate.

    A glob that matches nothing is only a warning (it may name a file a later base adds); a
    missing ``also_scan`` file, or no guidance at all, means the scan checked less than it says.
    """
    tree_files = tree.files()
    warnings: list[str] = []
    for p in manifest.written_globs:
        if any(match_glob(p, f) for f in tree_files):
            warnings += _empty_alternatives(p, tree_files)
        else:
            warnings.append(f"guidance glob matches no file: {p}")
    reasons = [f"guidance/also_scan matches no file: {p}" for p in manifest.also_scan
               if not any(match_glob(p, f) for f in tree_files)]
    if not files:
        reasons.append("no guidance file to scan")
    return warnings + reasons, reasons


def _empty_alternatives(glob: str, tree_files: list[str]) -> list[str]:
    """One warning per alternative a brace of ``glob`` spells that matches no file, ``glob`` itself matching one (#1745).

    The glob still selects what any alternative selects (a union): ``{**/AGENTS.md,**/CLAUDE.md}`` in a tree with no
    ``CLAUDE.md`` reads ``AGENTS.md``, and the warning says the other half selects nothing. ``expand`` is the spelling
    ``match_glob`` reads: none for a glob with no comma brace or past the cap of 16 alternatives, which warns for none.
    """
    return [f"guidance glob alternative matches no file: {alt} (of {glob}, which matches another file)"
            for alt in expand_braces(glob) or () if not any(match_glob(alt, f) for f in tree_files)]


def _unscanned_instructions(tree: RepoTree, files: list[str]) -> dict[str, str]:
    """Each tracked instruction file (the ones ``repo inspect`` lists) that is not in ``files``, in tree order, with its warning.

    A local-private file (``CLAUDE.local.md``) is not listed, nor is a link to a file in ``files`` (``CLAUDE.md`` ->
    ``AGENTS.md``): its text was checked. It is only a warning: a repository may leave a vendored or generated rule
    file out on purpose (an ``[[unscanned]]`` entry then drops the warning), and no count or ``incomplete`` reason changes.
    """
    scanned = set(files)
    harnesses: dict[str, list[str]] = {}
    for item in detect_instructions(tree.files()):
        if item.local_private or item.path in scanned or scanned.intersection(_link_target(tree, item.path)):
            continue
        names = harnesses.setdefault(item.path, [])
        names.extend(h for h in item.harnesses if h not in names)
    return {p: f"instruction file not scanned: {p} ({', '.join(harnesses[p])}); "
            "add it to guidance.globs or set guidance.instructions: all"
            for p in tree.files() if p in harnesses}


def _unread_settings(manifest: RepoManifest, source: str | None) -> list[str]:
    """The reason of a scan that did not read the settings file ``guidance.scan_config`` names (#2223); ``source`` is the one it read."""
    if manifest.scan_config is None or manifest.scan_config == source:
        return []
    return [f"guidance/scan_config is not the settings file read: the manifest expects {manifest.scan_config}, "
            f"the scan read {source or 'none (defaults)'}"]


def _is_build_input(path: str) -> bool:
    """A Bazel input by exact name (``*.bzl``, ``*.bazelrc``, ``*.BUILD``, ``BUILD.*``, WORKSPACE[.bazel], MODULE.bazel) whose text the claim checks rely on."""
    name = posixpath.basename(path)
    return (name.endswith((".bzl", ".bazelrc", ".BUILD", ".BUILD.bazel")) or name.startswith("BUILD.")
            or name in ("BUILD", "BUILD.bazel", "WORKSPACE", "WORKSPACE.bazel", "MODULE.bazel"))


def _link_target(tree: RepoTree, path: str) -> tuple[str, ...]:
    """The file ``path`` names once links are followed, when the tree has one: a manifest that is a link is read through its target."""
    try:
        return (tree.resolve(path),)
    except SourceError:
        return ()


def scan_repo(tree: RepoTree, manifest: RepoManifest, static: dict[str, Any] | None = None,
              typecheck: Check | None = None, also: tuple[str, ...] = (),
              not_counted: tuple[str, ...] = (), manifest_files: tuple[str, ...] | None = None,
              probe: Probe | None = None,
              resolved_before: frozenset[tuple[str, str, str]] = frozenset(),
              declined: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The ``repo_readiness.v1`` payload (without ``schema_version``) for ``tree``.

    ``probe`` checks the ``http(s)`` links of the scanned files (``--online``): it gets their ``(file, line, target)``
    and returns the payload's ``online`` block. It adds no claim and changes no count. None makes no request.

    ``resolved_before`` are the claims a ``--baseline`` report held (:func:`.resolved_before.resolved_keys`).

    ``also`` names more files to scan as guidance, by path rather than glob: a file named so that matches nothing
    is no coverage warning.
    ``manifest_files`` are the tree paths the manifest was read from, none for a ``--manifest-file`` outside the
    tree: they are not code for the identifier check. None means it was read from the tree at its own path (and
    through a link there); a manifest read from elsewhere leaves that path, a virtual one, to the code.
    ``not_counted`` are the warnings of the rules the tree cannot list (a link to a directory): the scan is incomplete.

    ``declined`` is a list that gets the claims the scan read and gave none for (:mod:`.declined`), for
    :func:`.config.apply_baseline`; the payload holds nothing of them.

    ``static`` is the document the repository's ``static`` entry point wrote.
    Its claims replace the framework's claim on the same file, line and text,
    because the repository knows its own rules better. ``typecheck`` adds the
    ``python_fence`` claims (§8.2); None leaves the Python fences unchecked.
    """
    head, dirty = head_of(tree)  # read before the scan, §8
    files = guidance_files(tree, manifest, also)
    fragments = fragment_dirs(tree)
    if manifest_files is None:
        manifest_files = (manifest.path, *_link_target(tree, manifest.path))
    scan = Scan(tree, frozenset(manifest.build_systems), repo_url=manifest.source_url, guidance=tuple(files),
                guidance_globs=manifest.guidance_globs,
                manifest_paths=manifest_files)
    scan.cached(RESOLVED_BEFORE, lambda: resolved_before)
    detected = not manifest.build_systems
    if detected:
        scan.adapters = frozenset(detect(scan))
    keep_notes(scan, declined, detected)
    adapters = [a for a in ADAPTERS if a in scan.adapters]
    skipped: dict[str, str] = {}
    scan.preload(files, skipped)
    aliases = _aliases(tree, files, manifest.guidance_globs)
    checked = [f for f in files if f not in skipped and f not in aliases]
    for f in checked:
        scan.check_file(f)
    online = None if probe is None else probe(external_links(scan, checked))
    off = adapters_off(scan, detected)  # the scanned files' commands only: a listed doc is checked later, on a copy
    typecheck_block = None if typecheck is None else check_fences(scan, checked, typecheck)
    framework: list[dict[str, Any]] = [c.to_dict(source="framework") for c in scan.claims]  # a rule's frontmatter is blanked (Scan)

    static_info: dict[str, Any] | None = None
    repository: list[dict[str, Any]] = []
    if static is not None:
        problems = check_static(static)
        extra = {k: v for k, v in static.items() if k not in ("schema", "claims")} if isinstance(static, dict) else {}
        static_info = {"errors": problems, "claims": 0, "superseded": 0, "extra": extra}
        if not problems:
            repository = [dict(c, source="repository") for c in static["claims"]]
            for c in repository:
                c.pop("baselined", None)  # only a baseline given to this scan marks a claim known
            static_info["claims"] = len(repository)
    keys = {_key(c, scan) for c in repository if c.get("claim") is not None}
    kept = [c for c in framework if _key(c, scan) not in keys]
    hand_over(scan, declined, lambda c: _key(c, scan) in keys)  # before a listed doc is checked, on a copy that shares the notes
    if static_info is not None:
        static_info["superseded"] = len(framework) - len(kept)
    claims = sorted(repository + kept, key=lambda c: (c["file"], c["line"], c["source"]))
    config = scan.cached(SETTINGS_KEY, lambda: load_config(tree))  # the [[unscanned]] entries read it too (#1753)
    scan_config = apply_config(claims, config, scan.files, scan.is_file)  # the ignores cover the repository's claims too

    warnings, reasons = _coverage_warnings(tree, manifest, files)
    instructions = _unscanned_instructions(tree, files)
    warnings += [w for p, w in instructions.items() if acknowledging(config.unscanned, p) is None]
    rc_files = (scan.cached("bazel") or {}).get("unread", {})  # `.bazelrc` imports, whatever their names
    unread = {f: why for f, why in sorted(scan.unread.items())
              if "bazel" in scan.adapters and f not in skipped and (_is_build_input(f) or f in rc_files)}
    unscanned = [f"guidance file not scanned: {f}: {why}" for f, why in skipped.items()]
    unscanned += [f"build file not scanned: {f}: {why}" for f, why in unread.items()]
    warnings += unscanned
    reasons += unscanned  # every warning that makes the scan incomplete, in the order of `warnings`
    # a skipped build input is read only by the Bazel adapter: it is a reason only when that adapter is on
    bazel = [w for path, w in zip(getattr(tree, "skipped_paths", ()), getattr(tree, "skipped", ()), strict=True)
             if "bazel" in scan.adapters and _is_build_input(path) and w not in not_counted]
    warnings += not_counted + tuple(bazel)
    warnings += scan_config["errors"]
    unread_settings = _unread_settings(manifest, scan_config["source"])
    warnings += unread_settings
    warnings += scan_config["warnings"]  # said, but not a reason: the scan read one file and is complete
    reasons += not_counted + tuple(bazel)
    reasons += scan_config["errors"]  # a broken scan.toml drops the repository's settings: the scan is incomplete
    reasons += unread_settings
    # any other path the tree could not look at stays a warning, so the report does not hide it (#959 review of #1028)
    warnings += [w for w in getattr(tree, "skipped", ()) if w not in warnings]
    sha = getattr(tree, "sha", None)
    payload: dict[str, Any] = {
        "repo": {"id": manifest.id, "tree": tree.label, "sha": sha, "head": head, "dirty": dirty,
                 "manifest": manifest.path},
        "files": files,
        "also_scan_files": also_scan_docs(files, manifest, also),
        "adapters": adapters,
        "adapters_detected": detected,
        "counts": _counts(claims),
        "by_source": {"framework": _counts(framework),
                      "repository": None if static_info is None else _counts(repository)},
        "by_kind": _grouped(claims, "kind"),
        "by_file": _grouped(claims, "file"),
        "static": static_info,
        "typecheck": typecheck_block,
        "warnings": warnings,
        "incomplete": bool(reasons),
        "incomplete_reasons": reasons,
        "scan_config": scan_config,
        "referenced_unscanned": [r for r in _referenced_unscanned(claims, files, scan)
                                 if not is_fragment(r["file"], fragments)],  # a release deletes a fragment (#2112)
        "claims": claims,
    }
    docs = [item["file"] for item in payload["referenced_unscanned"]]
    scan_config["unscanned"] = acknowledged_block(config.unscanned, [*docs, *instructions])
    if off:
        payload["adapters_off"] = off  # absent when no adapter that is off has a command in the guidance (#1750)
    if online is not None:
        payload["online"] = online  # only a scan that probed its links (#2109)
    return payload


def _referenced_unscanned(claims: list[dict[str, Any]], files: list[str], scan: Scan) -> list[dict[str, Any]]:
    """The tracked Markdown files a scanned file's resolved path or link claim names exactly and the scan does not read.

    One hop: the scan's claims are those of ``files``, so a listed file's own references are never read. An ``ok`` path claim's ``why`` is the path it resolved to; an
    ``ok`` link claim's is :attr:`Claim.reaches`, which the report does not carry. The bare-name and suffix matches (``ok_basename``, ``ok_suffix``) are guesses and name nothing.
    Each entry also has the ``counts`` its doc would give and the ``acknowledged`` reason of an ``[[unscanned]]`` entry (:func:`described`).
    """
    scanned = set(files)
    for f in files:  # a scanned link reads its target, so that doc is scanned
        try:
            scanned.add(scan.tree.resolve(f))
        except SourceError:
            continue
    reached = {(c.file, c.line, c.claim): c.reaches for c in scan.claims if c.kind == "link"}
    named: dict[str, list[tuple[str, int]]] = {}
    for c in claims:
        # mutation-ok[drop-clause]: no other claim's `why` is a tracked path; the clauses state the rule
        if c["source"] != "framework" or c.get("kind") not in ("path", "link") or c["status"] != "ok":
            continue
        path = reached[(c["file"], c["line"], c["claim"])] if c["kind"] == "link" else c["why"]
        try:  # the file the claim reaches through a link, as a checkout has it; a link to a directory is no doc
            target = scan.tree.resolve(path)
        except SourceError:
            continue
        if target in scan.file_set and target not in scanned and target.lower().endswith(".md"):
            named.setdefault(target, []).append((c["file"], c["line"]))
    listed = [{"file": f, "named_by": [f"{p}:{n}" for p, n in sorted(set(refs))]} for f, refs in sorted(named.items())]
    return described(listed, scan, _counts)


def _aliases(tree: RepoTree, files: list[str], guidance_globs: tuple[str, ...] = ()) -> set[str]:
    """Guidance files that are links to another guidance file: that file is scanned once, as itself.
    A rule linking to a file the guidance globs match is not one: Claude Code loads it without its frontmatter."""
    from dokimi.repos.budget import RULE_GLOB

    out = set()
    for f in files:
        try:
            target = tree.resolve(f)
        except SourceError:
            continue
        if target != f and target in files:
            if RULE_GLOB.match(f) and matches_guidance(guidance_globs, target):
                continue
            out.add(f)
    return out


def _key(claim: dict[str, Any], scan: Scan) -> tuple[str, int, str]:
    """Same file, line and claim; a link to this repository by URL and by path is one claim."""
    text = str(claim.get("claim"))
    return claim["file"], claim["line"], scan.own_path(text) or text


def _counts(claims: list[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(STATUS_CLASSES, 0)
    for c in claims:
        counts[status_class(c["status"])] += 1
    counts["total"] = len(claims)
    if ignored := sum(c["status"] == "unresolved_ignored" for c in claims):
        counts["ignored"] = ignored  # a subset of unresolved; absent when no claim is ignored
    for key, status in (("basename", "ok_basename"), ("suffix", "ok_suffix"), ("comment", "ok_comment")):
        if n := sum(c["status"] == status for c in claims):
            counts[key] = n  # subsets of ok the gate cannot protect (#1715, #1863); absent when none
    return counts


def _grouped(claims: list[dict[str, Any]], key: str) -> dict[str, dict[str, int]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in claims:
        groups.setdefault(str(c.get(key) or "unknown"), []).append(c)
    return {k: _counts(v) for k, v in sorted(groups.items())}
