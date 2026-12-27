# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo subcommand group: repositories as evaluation subjects (repo_manifest.v1)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from dokimi.repos import RepoSource

from dokimi import cli_flags, cli_output
from dokimi.commands.repo_reach import add_reach_parser
from dokimi.commands.repo_skill_reach import add_skill_reach_parser
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.commands._shared import (cache_dir_from_args, code_index_for, normalize_whitespace, parse_source,
                                     print_scan_text, scan_gate, scan_reason, typecheck_or_exit)
from dokimi.commands.repo_scan import loaded_with_default
from dokimi.files import InputError, read_json_input
from dokimi.repos.l0.settings_note import settings_summary


def open_listed(source: RepoSource, cache_dir):
    """``open_source``, with a working tree listed once: one git cannot list (no git on PATH, #1953) is a usage error (2)
    for the commands that open the source inside their own run-error handler, not a failed run (1)."""
    from dokimi.repos import WorkTree, open_source
    from dokimi.repos.source import SourceArgumentError

    tree = open_source(source, cache_dir)
    if isinstance(tree, WorkTree):
        try:
            tree.files()
        except SourceArgumentError as exc:
            raise InputError(str(exc)) from exc
    return tree


def _open_tree(source: RepoSource, args: argparse.Namespace):
    """The source's tree, cloned into ``--cache-dir`` when remote: a bad ``--cache-dir`` or a pinned local path that is not the repository root is a usage error (2); a clone, fetch or pin resolution failure is 1."""
    from dokimi.repos import SourceError, WorkTree, open_source
    from dokimi.repos.source import SourceArgumentError

    cache_dir = cache_dir_from_args(args)  # before the handlers below: InputError is a ValueError
    try:
        tree = open_source(source, cache_dir)
        if isinstance(tree, WorkTree):
            tree.files()  # a working tree git cannot list (no git on PATH, #1953) is refused here, for every command
        return tree
    except SourceArgumentError as exc:
        raise InputError(str(exc)) from exc
    except (SourceError, OSError, ValueError) as exc:  # a cache dir that cannot be made, or git output that is not UTF-8
        print(f"✗ {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def source_tree(args: argparse.Namespace) -> tuple:
    """The source (source, tree): a malformed string, unpinned remote or pinned local path that is not the repository root is a usage error (2); a clone, fetch or pin resolution failure is 1."""
    source = parse_source(args)
    return source, _open_tree(source, args)


def _manifest_or_exit(tree, args: argparse.Namespace, *, guidance_default: bool = False,
                      also_usage: tuple = ()) -> Any:
    """The manifest of the tree. A bad manifest or a manifest path that leaves the tree is a usage error
    (2); a failed `git show` (a blob fetched lazily from origin) is a fetch failure (1)."""
    from dokimi.repos import ManifestError, SourceError
    from dokimi.repos.source import SourceArgumentError

    try:
        return manifest_for_tree(tree, args, guidance_default=guidance_default)
    except (SourceArgumentError, ManifestError, *also_usage) as exc:
        raise InputError(str(exc)) from exc
    except SourceError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def cmd_repo_validate(args: argparse.Namespace) -> None:
    """Validate a repository's repo-eval.yaml and its tasks against one snapshot (`eval check --schema-only`, #94 M1)."""
    from dokimi.repos import check_repo
    from dokimi.repos.source import base_opener

    source, tree = source_tree(args)
    manifest = _manifest_or_exit(tree, args)
    open_base = base_opener(source, tree)
    report = check_repo(tree, manifest, open_base)
    if open_base is None:
        report.notes.append("task bases were not checked: the source has no git history")

    failed = not report.ok or bool(args.fail_on == "warn" and report.warnings)
    if args.json and failed and report.refused:  # #1275: exit 2 comes with the `input` error document, as elsewhere
        message = "; ".join(str(e) for e in report.errors)
        cli_output.emit(cli_output.error_document("eval check", "input", message, run_id=cli_output.current_run_id(),
                                                  reason=message))
    elif args.json:
        reason = None if not failed else (f"{len(report.errors)} error(s)" if not report.ok
                                          else f"{len(report.warnings)} warning(s) under --fail-on warn")
        findings = [cli_output.finding("error", "validate-error", str(e), manifest.path) for e in report.errors]
        level = "error" if args.fail_on == "warn" else "warn"  # under --fail-on warn the gate counts each warning
        findings += [cli_output.finding(level, "validate-warning", str(w), manifest.path) for w in report.warnings]
        verdict = None if failed else "pass"  # the error gate has no flag to turn it off: a run that did not fail passed
        cli_output.emit_leaf("eval check", report.to_dict(), status="failed" if failed else "complete",
                             verdict=verdict, reason=reason,
                             subjects=[{"subject": manifest.id, "verdict": verdict, "findings": findings}])
    else:
        mark = "✓" if report.ok else "✗"
        families = ", ".join(f"{k} {v}" for k, v in report.to_dict()["tasks"]["by_family"].items())
        print(f"{mark} {manifest.id}: {manifest.path} in {report.tree}")
        if manifest.runnable:
            print(f"  tasks: {len(report.tasks)} ({families or 'none valid'})")
        else:
            print("  tasks: none (guidance-only manifest)")
        line = f"  guidance files: {len(report.guidance_files)} at the eval tree"
        if report.guidance_by_base:
            counts = report.guidance_by_base.values()
            line += f"; {min(counts)}–{max(counts)} across {len(counts)} task bases"
        print(line)
        for warning in report.warnings:
            print(f"  warning: {warning}")
        for note in report.notes:
            print(f"  note: {note}")
        for error in report.errors:
            print(f"  error: {error}", file=sys.stderr)
    if failed:
        sys.exit(EXIT_USAGE if report.refused else EXIT_FAILURE)  # #1275: a patch link no run can open is an input refusal


def _read_static(path: str) -> Any:
    return read_json_input(path, flag="--static")


def cmd_repo_scan(args: argparse.Namespace) -> None:
    """L0: check every mechanically checkable claim in the guidance against the same tree."""
    from dokimi.commands.repo_scan import (grading_inputs, read_baseline, refuse_run_files, scan_artifacts,
                                           scan_failed, scan_into, scan_subjects, scan_written, tree_dirs, tree_is_dir,
                                           tree_link)
    from dokimi.commands.repo_online import probe_links
    from dokimi.repos.l0.config import apply_baseline
    from dokimi.repos.l0.fragments import fragment_dirs, fragment_note
    from dokimi.repos.l0.resolved_before import resolved_keys
    from dokimi.artifacts import save_artifact, stamp
    from dokimi.repos.l0 import scan_repo
    from dokimi.repos.l0.typecheck import TypecheckError
    from dokimi.repos.worktree_head import head_of

    _, tree = source_tree(args)
    head_of(tree)  # read now, before --out-dir writes into the tree: the report names the tree as it was opened (§8)
    manifest = _manifest_or_exit(tree, args, guidance_default=True, also_usage=(OSError,))
    static = _read_static(args.static) if args.static else None
    check = typecheck_or_exit(args)
    base = read_baseline(args)  # before the scan: a bad file is exit 2 with no run directory made
    refuse_run_files(args)
    manifest_files = _manifest_file_in_tree(tree, args) if args.manifest_file else None
    loaded, not_counted = loaded_with_default(tree, manifest)  # before the run: its plan pins these files too

    def scan() -> dict:
        declined: list[dict] | None = None if base is None else []
        payload = scan_repo(tree, manifest, static, typecheck=check, also=loaded, not_counted=not_counted,
                            manifest_files=manifest_files, probe=probe_links if args.online else None,
                            resolved_before=resolved_keys(base), declined=declined)
        if base is not None:  # before --out is written: the report holds the annotations, --out may be the baseline
            apply_baseline(payload, *base, files=tree.files(), is_link=tree_link(tree), held_dirs=tree_dirs(tree),
                           fragment=fragment_note(fragment_dirs(tree)), is_dir=tree_is_dir(tree), declined=declined or ())
        return payload

    try:
        payload, saved = scan_into(args, tree, manifest, loaded, scan, grading_inputs(static, check, base))
    except TypecheckError as exc:
        print(f"✗ repo scan --typecheck: {exc}", file=sys.stderr)  # the error says whether the tool or the interpreter
        sys.exit(EXIT_USAGE)
    if args.out:  # with --out-dir, a copy written once the run has ended
        try:
            save_artifact("repo_readiness", payload, Path(args.out))
        except OSError as exc:
            print(f"✗ cannot write {args.out}: {exc}", file=sys.stderr)
            sys.exit(EXIT_USAGE)
    static_info = payload["static"]
    static_errors = static_info["errors"] if static_info is not None else []
    for problem in static_errors:  # on stderr in --json mode too
        print(f"✗ --static output not merged: {problem}", file=sys.stderr)
    gate = args.fail_on == "fail"
    if args.json:
        failed = scan_failed(payload, gate)
        passed = "pass" if gate and not failed else None  # a scan without the gate stays report only
        cli_output.emit_leaf("repo scan", stamp("repo_readiness", dict(payload)),
                             status="failed" if failed else "complete",
                             reason=scan_reason(payload, static_errors, gate) if failed else None,
                             next_steps=[] if failed else [_budget_step(args)],
                             verdict=passed,
                             subjects=scan_subjects(payload, manifest_files, tree.files(), verdict=passed, gate=gate),
                             summary={"claims": dict(payload["counts"]), "files": len(payload["files"]),
                                      **({"also_scan_files": len(payload["also_scan_files"])}
                                         if payload.get("also_scan_files") else {}),
                                      "adapters": ", ".join(payload.get("adapters") or []) or "none",
                                      **_head_summary(payload["repo"]),
                                      **settings_summary(payload.get("scan_config"))},
                             artifacts=scan_artifacts(args, saved))
    else:
        print_scan_text(manifest, payload, scan_written(args, saved))
    scan_gate(payload, gate)  # runs first: an invalid --static still gets the incomplete reason
    if static_errors:
        sys.exit(EXIT_FAILURE)


def _head_summary(repo: dict[str, Any]) -> dict[str, str]:
    """The ``head`` of a scan's summary row: the short commit of a working tree, ``+dirty`` when it had changes; none when unknown (§8)."""
    head = repo.get("head")
    if not head:
        return {}
    return {"head": head[:12] + ("+dirty" if repo.get("dirty") else "")}


def _print_structure(section: dict[str, Any] | None) -> None:
    if section is None:
        return
    kept = [m for m in section["modules"] if m["kept"]]
    missing = section["index"].get("tree_files_not_in_index", 0)
    print(f"  structure: {section['index']['documents_in_tree']}/{section['index']['documents']} index documents "
          f"in the tree" + (f", {missing} tree files of the indexed kinds not in it" if missing else "")
          + f", {len(section['modules'])} modules, {len(kept)} kept" + ("; top reference fan-in:" if kept else ""))
    for m in kept[:5]:
        share = "n/a" if m["ambiguity"] is None else f"{m['ambiguity']:.2f}"
        print(f"    {normalize_whitespace(m['module'], max_len=None)}: fan-in {m['reference_fanin']}, "
              f"other-tree modules {m['other_tree_modules']}, ambiguity {share}"
              + ("" if m["in_guidance"] else ", not in guidance"))


def _inspected(inspect_repo, tree, args: argparse.Namespace) -> dict:
    from dokimi.repos.source import SourceArgumentError

    try:
        return inspect_repo(tree, large=args.large_bytes, index=code_index_for(args.index))
    except SourceArgumentError as exc:  # #1271: a directory that cannot be listed is bad input, exit 2
        raise InputError(str(exc)) from exc


def _budget_step(args: argparse.Namespace) -> dict:
    """The free next step of a complete ``repo scan`` or ``repo inspect`` document: ``repo budget`` on the same
    source, with ``--cache-dir`` when it was given (#941)."""
    from dokimi import cli_output

    argv = ["dokimi", "repo", "budget", args.source]
    if args.cache_dir:  # a value starting with "-" would be read as an option unless it is joined with "="
        argv += [f"--cache-dir={args.cache_dir}"] if args.cache_dir.startswith("-") else ["--cache-dir", args.cache_dir]
    return cli_output.free_step(argv, "Count the characters of guidance this source loads at the start of a session.")


def cmd_repo_inspect(args: argparse.Namespace) -> None:
    """Static inspection: instruction files, check surfaces, launch risks, file inventory."""
    from dokimi.artifacts import save_artifact, stamp
    from dokimi.repos.environment import inspect_repo

    _, tree = source_tree(args)
    payload = _inspected(inspect_repo, tree, args)
    if "structure" in payload and not payload["structure"]["index"]["documents_in_tree"]:
        raise InputError(f"no document of the code index {args.index} is a file of this tree")
    if args.out:
        try:
            save_artifact("repo_environment", payload, Path(args.out))
        except OSError as exc:
            print(f"✗ cannot write {args.out}: {exc}", file=sys.stderr)
            sys.exit(EXIT_USAGE)
    c = payload["counts"]
    failed = bool(args.fail_on and (c["error"] or (args.fail_on == "warn" and c["warning"])))
    if args.json:
        cli_output.emit_leaf("repo inspect", stamp("repo_environment", dict(payload)),
                             status="failed" if failed else "complete",
                             verdict="pass" if args.fail_on and not failed else None,
                             reason=f"{c['error']} error(s)" + (f", {c['warning']} warning(s)" if args.fail_on == "warn"
                                                                 else "") + f" under --fail-on {args.fail_on}"
                             if failed else None,
                             next_steps=[] if failed else [_budget_step(args)])
    else:
        from dokimi.repos.instruction_rules import is_skill_reference

        roots = sum(i["scope"] == "root" for i in payload["instructions"])
        files = [i for i in payload["instructions"] if not is_skill_reference(i)]
        extra = len(payload["instructions"]) - len(files)
        more = f", plus {extra} skill reference file{'s' * (extra != 1)}" if extra else ""
        print(f"{payload['repo']['tree']}: {len(files)} instruction files ({roots} root){more}, "
              f"{len(payload['checks'])} check surfaces, risk {payload['risk']}")
        for kind in ("build", "test", "lint", "typecheck"):
            found = [x for x in payload["checks"] if x["kind"] == kind]
            how = ", ".join(sorted({f"{x['ecosystem']} ({x['basis']})" for x in found})) or "none found"
            print(f"  {kind}: {how}")
        print(f"  findings: {c['error']} error, {c['warning']} warning, {c['info']} info")
        for f in payload["findings"]:
            if f["severity"] != "info":
                where = f" {normalize_whitespace(f['path'], max_len=None)}" if f["path"] else ""
                print(f"  {f['severity'].upper()} {f['rule']}{where} -- {normalize_whitespace(f['why'])}")
        print("  stages: " + ", ".join(f"{s['stage']} {s['status']}" for s in payload["stages"]))
        _print_structure(payload.get("structure"))
        if args.out:
            print(f"wrote {args.out}")
    if failed:
        sys.exit(EXIT_FAILURE)


def cmd_repo_fetch(args: argparse.Namespace) -> None:
    """Clone (once) and fetch a pinned remote source into the cache; print the SHA."""
    from dokimi.repos import RepoSource, SourceError
    from dokimi.repos.source import GitTree

    try:  # the source as typed: a usage error
        source = RepoSource.parse(args.source)
        if source.rev is None:
            raise SourceError("fetch needs a pinned source: <url-or-path>@<rev>")
    except SourceError as exc:
        raise InputError(str(exc)) from exc
    tree = _open_tree(source, args)
    assert isinstance(tree, GitTree)
    if args.json:
        cli_output.emit_leaf("repo fetch", {"sha": tree.sha, "git_dir": str(tree.git_dir)})
    else:
        print(f"{tree.sha}\t{tree.git_dir}")


def cmd_repo_budget(args: argparse.Namespace) -> None:
    """What the repository puts into an agent's context at start-up, lazily and on demand."""
    from dokimi.artifacts import save_artifact, stamp
    from dokimi.repos.budget import budget
    from dokimi.repos.harness_profile import ProfileError, load_profile

    try:  # the harness profile: a usage error
        profile = load_profile(args.harness)
    except ProfileError as exc:
        raise InputError(str(exc)) from exc
    _, tree = source_tree(args)
    payload = budget(tree, profile.guidance_names, profile.import_max_depth, profile.reads_claude_rules,
                     claude_displaces_agents=profile.claude_displaces_agents,
                     follow_imports=profile.follows_imports)
    if args.out:
        try:
            save_artifact("repo_budget", payload, Path(args.out))
        except OSError as exc:
            print(f"✗ cannot write {args.out}: {exc}", file=sys.stderr)
            sys.exit(EXIT_USAGE)
    failed = bool(args.fail_on == "warn" and payload["warnings"])
    if args.json:
        cli_output.emit_leaf("repo budget", stamp("repo_budget", dict(payload)),
                             status="failed" if failed else "complete",
                             verdict="pass" if args.fail_on and not failed else None,
                             reason=f"{len(payload['warnings'])} warning(s) under --fail-on warn" if failed else None)
    else:
        t = payload["totals"]
        print(f"{payload['tree']}: start {t['start']:,} chars, lazy {t['lazy']:,}, "
              f"on demand {t['on demand']:,}, off {t['off']:,}")
        print("| when | kind | path | chars |")
        print("|---|---|---|---|")
        order = {"start": 0, "lazy": 1, "on demand": 2, "off": 3}
        for e in sorted(payload["entries"], key=lambda e: (order[e["when"]], -e["chars"], e["path"])):
            print(f"| {e['when']} | {e['kind']} | {e['path']} | {e['chars']:,} |")
        if payload["mcp_servers"]:
            print(f"MCP servers in .mcp.json: {', '.join(payload['mcp_servers'])} "
                  "(their tools are listed by the server at start-up, not counted here)")
        for warning in payload["warnings"]:
            print(f"warning: {warning}")
    if failed:
        sys.exit(EXIT_FAILURE)


def manifest_for_tree(tree, args: argparse.Namespace, *, guidance_default: bool = False):
    """The manifest from the tree, or from --manifest-file for a repository not aligned yet.

    With ``guidance_default`` (the commands that only read guidance), a tree with neither
    falls back to a guidance-only manifest with ``guidance: {instructions: all}``, said on
    stderr, so a first scan needs no manifest written by hand.
    """
    import yaml

    from dokimi.repos import ManifestError, load_manifest, parse_manifest

    from dokimi.repos import DEFAULT_MANIFEST_PATH

    # Only a path the caller did not name falls back: a mistyped --manifest stays an error, and so does a manifest
    # that is listed but no file to read (a link to nothing, #1300).
    path = args.manifest or DEFAULT_MANIFEST_PATH
    if not args.manifest_file:
        if guidance_default and args.manifest is None and not tree.is_file(path) and path not in tree.files():
            print(f"note: no {path} in {tree.label}; checking the default guidance: every instruction "
                  "file repo inspect lists (pass --manifest-file to choose)", file=sys.stderr)
            return parse_manifest({
                "schema": "repo_manifest.v1", "id": _manifest_id(tree.label),
                "guidance": {"instructions": "all"},
            }, "<default>")
        return load_manifest(tree, path)
    try:
        named = Path(args.manifest_file)
        if named.exists() and not named.is_file() and not _is_fd_pipe(named):  # a named FIFO blocks until a writer opens it (#975)
            raise OSError("not a regular file")
        raw = yaml.safe_load(named.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError, yaml.YAMLError) as exc:  # ValueError: not UTF-8
        raise ManifestError(args.manifest_file, [str(exc)]) from exc
    return parse_manifest(raw, path)


def _manifest_file_in_tree(tree, args: argparse.Namespace) -> tuple[str, ...]:
    """The tree paths ``--manifest-file`` names when it lies inside the tree, as typed and with links followed; else none.

    A pinned tree has no file system root: see :func:`_pinned_manifest_file`.
    """
    root = getattr(tree, "root", None)
    if not args.manifest_file:
        return ()
    if root is None:
        return _pinned_manifest_file(tree, args.manifest_file)
    named = Path(args.manifest_file)
    found = []
    for candidate in (named if named.is_absolute() else Path.cwd() / named, named.resolve()):  # no `..` collapsing: after a link it names another file
        try:
            found.append(candidate.relative_to(root).as_posix())
        except ValueError:
            continue
    return tuple(found)


def _pinned_manifest_file(tree, manifest_file: str) -> tuple[str, ...]:
    """The path of a pinned commit that ``--manifest-file`` names, and its link target, when the commit lists it; else none.

    The commit has no file system path, so the file is named through the checkout the commit was named by (``git_dir``), as typed:
    what the commit holds there is read from its own listing, never from the disk.
    """
    from dokimi.repos.source import SourceError

    git_dir = tree.git_dir
    named = Path(manifest_file)
    typed = named if named.is_absolute() else Path.cwd() / named
    listed = set(tree.files())
    found: list[str] = []
    bases = [Path(git_dir).absolute(), Path(git_dir).resolve()]
    bases += [parent for parent in typed.parents if _same_directory(parent, git_dir)]  # a link to the checkout in the typed prefix
    for base in bases:
        try:
            path = typed.relative_to(base).as_posix()
        except ValueError:
            continue
        if path in listed and path not in found:
            found.append(path)
        try:
            real = tree.resolve(path)  # the commit's own walk: a link's target, and a `..` after a link, are the manifest's text
        except SourceError:
            continue
        if real in listed and real not in found:
            found.append(real)
    return tuple(found)


def _same_directory(path: Path, other) -> bool:
    """True when both name the same directory on disk (a link followed); false when either cannot be read."""
    try:
        return path.samefile(other)
    except OSError:
        return False


def _is_fd_pipe(path: Path) -> bool:
    """True for ``/dev/fd/N``, ``/dev/stdin`` or ``/proc/<pid>/fd/N`` naming a pipe: process substitution (``<(cat m.yaml)``) and ``cat m.yaml | ... /dev/stdin`` have a writer."""
    import stat

    parts = path.parts
    via_fd = parts[:3] == ("/", "dev", "fd") or parts == ("/", "dev", "stdin") or (len(parts) > 3 and parts[:2] == ("/", "proc") and parts[3] == "fd")
    return via_fd and stat.S_ISFIFO(path.stat().st_mode)


def _manifest_id(label: str) -> str:
    """A manifest id (``^[a-z0-9][a-z0-9._-]*$``) from a tree label such as a path or url@rev."""
    import re

    name = re.split(r"[/:]", label.rstrip("/"))[-1].split("@")[0].removesuffix(".git").lower()
    name = re.sub(r"[^a-z0-9._-]+", "-", name).strip("-._")
    return name or "repo"


def register(sub, positive_int, eval_sub) -> None:
    """Add the `repo` subcommand group. Its check moved to `eval check` (#94 M1)."""
    repo_p = sub.add_parser(
        "repo",
        help="Repositories as evaluation subjects: validate repo-eval.yaml, L0 scan, fetch sources, reach probe, budget, "
        "agent runs and their report",
    )
    repo_sub = repo_p.add_subparsers(dest="repo_cmd", required=True)
    source_help = (
        "Repository source: a local directory (read as it is; in a git working tree, files git ignores are "
        "left out), <dir>@<rev>, or "
        "<https-or-ssh-url>@<rev> (cloned bare into the cache)"
    )
    cache_help = "Clone cache directory (default: $DOKIMI_REPO_CACHE or ~/.cache/dokimi/repos)"


    scan_p = repo_sub.add_parser(
        "scan",
        help="L0: check the links, paths, identifiers, commands and build labels the guidance names "
        "against the same tree (repo_readiness.v1). No LLM call.",
    )
    scan_p.add_argument("source", help=source_help)
    scan_p.add_argument("--manifest", default=None,
                        help="Manifest path relative to the repository root (default: "
                        ".agent-eval/repo-eval.yaml). With this flag, --manifest-file and the default path "
                        "all absent, every instruction file `repo inspect` lists (AGENTS.md, CLAUDE.md, GEMINI.md, "
                        "Copilot, Cursor, ...) is checked")
    scan_p.add_argument("--manifest-file", default=None, dest="manifest_file",
                        help="Read the manifest from this local file instead of from the tree, as if it were "
                        "at --manifest (for a repository that has not added it yet)")
    scan_p.add_argument("--static", default=None,
                        help="repo_static.v1 document the repository's `static` entry point wrote; merged into "
                        "the report, its claims replacing the framework's on the same file, line and text. "
                        "A file that cannot be read or is not JSON exits 2; a schema-invalid document is "
                        "reported and makes the command exit 1")
    scan_p.add_argument("--typecheck", action="store_true", default=False,
                        help="Type-check each Python fence of the guidance (§8.2): one claim per fence, fail when the "
                        "tool reports an error. The tool is mypy unless --typecheck-tool names basedpyright (on PATH). "
                        "mypy is not installed by pip install dokimi: the tested pin is the one in "
                        "requirements-test.txt; a missing mypy exits 2. Without --python-env the fences are unknown (unresolved), "
                        "not checked")
    scan_p.add_argument("--typecheck-tool", default=None, dest="typecheck_tool", choices=("mypy", "basedpyright"),
                        help="The tool --typecheck runs (default mypy). Needs --typecheck")
    scan_p.add_argument("--python-env", default=None, dest="python_env", metavar="PYTHON",
                        help="The repository's interpreter (a venv with its pinned dependencies installed); the fences "
                        "are checked against its site-packages. Needs --typecheck")
    scan_p.add_argument("--out", default=None,
                        help="Write the repo_readiness.v1 report to this file (with --out-dir, a copy of it)")
    cli_flags.add(scan_p, "output", "--out-dir", default=None, dest="out_dir", metavar="DIR",
                  help="Run in this new run directory: run.json, plan.v1, result.v1 and repo_readiness.v1.json "
                       "(docs/run-directories.md)")
    scan_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the full report under data)")
    scan_p.add_argument("--baseline", default=None, metavar="baseline:NAME|FILE",
                        help="An earlier repo_readiness.v1 report (--out), or baseline:NAME for the one of the run "
                        "a runs baseline points to: --fail-on fail then fails only on a claim that report does "
                        "not also fail, and counts a claim that report resolved and that is unresolved now "
                        "(a renamed or deleted file or directory) as a new failure")
    cli_flags.add(scan_p, "fail_on", "--fail-on", choices=("fail",), default=None,
                  help="fail: exit 1 when any claim fails, an also_scan file is missing, a guidance file "
                  "or Bazel build input cannot be read, no guidance file matched, or the scan did not read the "
                  "settings file guidance.scan_config names (for a CI gate)")
    cli_flags.add(scan_p, "online", "--online", action="store_true",
                  help="Opt in to a network check of the http(s) links of the scanned files: a link that answers "
                  "404 or 410, or does not resolve while another probe got an answer, is a warn finding link-dead "
                  "at its file and line, not a claim, so no count, verdict or exit code changes; any other answer or "
                  "error is not reported. One request per distinct URL, the first 100 of them; the report's online "
                  "block counts the URLs checked and not checked (off by default: no request is made without it)")
    scan_p.add_argument("--cache-dir", default=None, dest="cache_dir", help=cache_help)
    scan_p.set_defaults(func=cmd_repo_scan, emits_cli_output=True, cli_kind="repo scan")

    inspect_p = repo_sub.add_parser(
        "inspect",
        help="Static inspection of what the tree offers an agent: instruction files and their scope, ways to "
        "build and check a change, launch risks (hooks, MCP, risky scripts), file inventory "
        "(repo_environment.v1). No manifest, no LLM call, no repository build/test/script commands run.",
    )
    inspect_p.add_argument("source", help=source_help)
    inspect_p.add_argument("--large-bytes", type=positive_int, default=100_000, dest="large_bytes",
                           help="A file above this many bytes is reported as large (default: 100000, ~30k tokens)")
    inspect_p.add_argument("--index", default=None, metavar="FILE",
                           help="A SCIP code index of the tree (built by scip-python, scip-clang, ...): adds the "
                           "structure section (modules, reference fan-in, cross-tree bridges, name ambiguity). Read besides "
                           "the tree; exit 2 when it cannot be read or none of its documents is a file of the tree")
    inspect_p.add_argument("--out", default=None, help="Write the repo_environment.v1 report to this file")
    inspect_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the full report under data)")
    cli_flags.add(inspect_p, "fail_on", "--fail-on", choices=("warn", "fail"), default=None,
                  help="fail: exit 1 when any finding has severity error, the top severity; warn: also on "
                  "severity warning (for a CI gate)")
    inspect_p.add_argument("--cache-dir", default=None, dest="cache_dir", help=cache_help)
    inspect_p.set_defaults(func=cmd_repo_inspect, emits_cli_output=True, cli_kind="repo inspect")

    fetch_p = repo_sub.add_parser("fetch", help="Clone/fetch a pinned source and print its commit SHA")
    fetch_p.add_argument("source", help=source_help)
    fetch_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout ({sha, git_dir} under data)")
    fetch_p.add_argument("--cache-dir", default=None, dest="cache_dir", help=cache_help)
    fetch_p.set_defaults(func=cmd_repo_fetch, emits_cli_output=True, cli_kind="repo fetch")

    add_reach_parser(repo_sub, positive_int, source_help, cache_help, _open_tree, manifest_for_tree)

    add_skill_reach_parser(repo_sub, positive_int)

    budget_p = repo_sub.add_parser(
        "budget",
        help="What the repository puts into an agent's context when it starts at the root: guidance "
        "files and their imports, the skill listing, lazily loaded and on-demand files, in characters; "
        "warns on skills with no description and no body text, skills with near-duplicate descriptions (identical, or Jaccard "
        "index >= 0.5 after removing stop words when both have 3+ words), AGENTS.md files a root CLAUDE.md, .claude/CLAUDE.md or CLAUDE.local.md turns off, "
        "or one in the AGENTS.md file's own directory (Claude Code rules), unreadable files (non-UTF-8, dangling link), and imports past the harness's hop "
        "limit. No LLM call.",
    )
    budget_p.add_argument("source", help=source_help)
    budget_p.add_argument("--harness", default="claude-code",
                          help="Built-in profile name or a harness_profile.v1 YAML path; its guidance names "
                          "supply the file names, guidance.imports whether @ imports are followed (not when null) "
                          "and guidance.claude_displaces_agents the off rules; root vs nested is Claude Code's "
                          "(default: claude-code)")
    budget_p.add_argument("--out", default=None, help="Write the repo_budget.v1 inventory to this file")
    budget_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the repo_budget.v1 inventory under data)")
    cli_flags.add(budget_p, "fail_on", "--fail-on", choices=("warn",), default=None,
                  help="warn: exit 1 when any warning is printed (for a CI gate)")
    budget_p.add_argument("--cache-dir", default=None, dest="cache_dir", help=cache_help)
    budget_p.set_defaults(func=cmd_repo_budget, emits_cli_output=True, cli_kind="repo budget")

    from . import repo_run, repo_security

    repo_run.register(repo_sub, eval_sub, positive_int, source_help, cache_help)
    repo_security.register(repo_sub)
