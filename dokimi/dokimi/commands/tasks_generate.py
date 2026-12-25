# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""eval tasks generate: build repository tasks from a source (contract §4.7).

``--from graph`` reads a SCIP code index; ``--from replay`` reads a threads file of merged pull requests
(the former ``repo tasks replay``, #94 D11 and M3); ``--from prs`` reads a file of merged pull requests and
writes authoring tasks (contract §4.8, #94 D11); ``--from history`` writes the same authoring tasks from the
source's bug-fix commits (§4.8, "From commits").
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi import cli_flags
from dokimi.cli_types import non_negative_int
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.repos.graph_tasks import Plan

SOURCES = ("graph", "history", "prs", "replay")
SOURCE_HELP = ("Repository source: a local directory, <dir>@<rev> or <https-or-ssh-url>@<rev> (cloned bare into the "
               "cache). --from graph needs <rev>, the revision the index was built from, and its full SHA is the base "
               "of every graph task; history reads the first-parent commits of <rev>, each task's base the commit's "
               "parent; replay and prs read the pull requests' commits from the source's git history, "
               "and a task's base is the merge base of a revision of its pull request with the base branch as it "
               "merged (mergeCommit^1)")


# A flag the parser leaves at None when not given, so an explicit value is visible, even one equal to the
# default. A flag given with a source that does not read it is refused, never dropped.
FLAG_SOURCES: dict[str, tuple[str, tuple[str, ...]]] = {
    "index": ("--index", ("graph",)), "references": ("--references", ("graph",)),
    "derives": ("--derives", ("graph",)), "seed": ("--seed", ("graph",)), "max_turns": ("--max-turns", ("graph",)),
    "dry_run": ("--dry-run", ("graph", "history")), "threads": ("--threads", ("replay",)), "window": ("--window", ("replay",)),
    "manifest": ("--manifest", ("replay", "prs", "history")),
    "manifest_file": ("--manifest-file", ("replay", "prs", "history")),
    "prompt_file": ("--prompt-file", ("replay", "prs", "history")), "prs": ("--prs", ("prs",)),
    "max_lines": ("--max-lines", ("prs", "history")), "commits": ("--commits", ("history",)),
    "subject": ("--subject", ("history",)),
}
NEEDS = {"replay": ("threads", "--from replay needs --threads FILE, the merged pull requests with their reviewThreads"),
         "prs": ("prs", "--from prs needs --prs FILE, the merged pull requests with their descriptions")}
DEFAULTS: dict[str, dict[str, object]] = {
    "graph": {"references": 9, "derives": 3, "seed": 7, "max_turns": 40},
    "replay": {"window": 5, "manifest": ".agent-eval/repo-eval.yaml"},
    "prs": {"max_lines": 400, "manifest": ".agent-eval/repo-eval.yaml"},
    "history": {"commits": 300, "max_lines": 400, "manifest": ".agent-eval/repo-eval.yaml"},
}


def cmd_eval_tasks_generate(args: argparse.Namespace) -> None:
    """Build tasks from ``--from``: graph (enumeration tasks, gold from a SCIP index), replay (review threads),
    prs (authoring tasks with hidden tests) or history (the same authoring tasks from bug-fix commits)."""
    source = args.from_kind
    if source in NEEDS and getattr(args, NEEDS[source][0]) is None:
        raise InputError(NEEDS[source][1])
    _refuse_given(args, source)
    _fill_defaults(args, DEFAULTS[source])
    if source == "replay":
        from .repo_run import cmd_repo_tasks_replay

        return cmd_repo_tasks_replay(args)
    if source == "prs":
        from .repo_run import cmd_repo_tasks_authoring

        return cmd_repo_tasks_authoring(args)
    if source == "history":
        return _generate_history(args)
    _generate_graph(args)


def _refuse_given(args: argparse.Namespace, source: str) -> None:
    """Refuse a given flag that ``source`` does not read: ``False`` (a store_true flag not given) and None are unset."""
    for dest, (flag, sources) in FLAG_SOURCES.items():
        value = getattr(args, dest, None)
        if source not in sources and value is not None and value is not False:
            raise InputError(f"{flag} is for --from {' or '.join(sources)}")


def _fill_defaults(args: argparse.Namespace, defaults: Mapping[str, object]) -> None:
    for dest, value in defaults.items():
        if getattr(args, dest, None) is None:
            setattr(args, dest, value)


def _generate_graph(args: argparse.Namespace) -> None:
    """Enumeration tasks with gold from a SCIP index (no LLM, no docker)."""
    from dokimi.repos.graph_tasks import Options, plan, write
    from dokimi.repos.source import GitTree

    from ._shared import code_index_for, normalize_whitespace
    from .repo import source_tree

    if not args.index:
        raise InputError("--from graph needs --index FILE, a SCIP index of the source")
    if not args.references and not args.derives:
        raise InputError("--references 0 --derives 0 asks for no task")
    index = code_index_for(args.index)  # before the source: a bad index must not cost a clone first
    _, tree = source_tree(args)
    if not isinstance(tree, GitTree):
        raise InputError(f"pin the revision the index was built from: {args.source}@<rev>; a task's base is a commit")
    opts = Options(out=Path(args.out), base=tree.sha, references=args.references, derives=args.derives, seed=args.seed,
                   max_turns=args.max_turns, force=args.force)
    p = plan(index, tree.files(), opts, tree.read_text)
    if not p.documents_in_tree:
        raise InputError(f"no document of the code index {args.index} is a file of {tree.label}")
    _print_coverage(p)
    if not args.dry_run:
        try:
            write(p, opts, {"tool": index.tool, "sha256": _sha256(args.index)})
        except OSError as exc:
            print(f"✗ cannot write the tasks to {args.out}: {exc}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)
    for o in p.outcomes:
        c = o.candidate
        if o.status == "kept":  # what is on disk may come from another revision: say nothing about its gold
            print(f"kept {o.task}")
            continue
        print(f"{'would write' if args.dry_run else 'written'} {o.task}: {len(c.gold)} gold, "
              f"`{normalize_whitespace(c.qualified, max_len=None)}`"
              + (f" ({c.same_name} symbols of this name)" if c.ambiguous else ""))
    n = {k: sum(o.status == k for o in p.outcomes) for k in ("written", "kept")}
    verb = "to write" if args.dry_run else "written"
    print(f"{n['written']} task(s) {verb}, {n['kept']} kept; in {opts.out}")
    if not p.outcomes:
        print("✗ no target of the index has a gold list of the allowed size", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def _generate_history(args: argparse.Namespace) -> None:
    """One dokimi:hidden_tests task per bug-fix commit of the source's first-parent history (no LLM, no GitHub)."""
    import re

    from dokimi.repos import open_source
    from dokimi.repos.replay import History
    from dokimi.repos.replay.authoring import Options
    from dokimi.repos.replay.authoring_commits import DEFAULT_SUBJECT, build_all, first_parent
    from dokimi.repos.replay.authoring_prompt import DEFAULT_INSTRUCTION
    from dokimi.repos.source import GitTree, is_shallow
    from dokimi.repos.workspace import source_git_dir

    from ._shared import cache_dir_from_args, run_errors
    from .repo import _manifest_or_exit
    from .repo_run import refuse_typed
    from .tasks_inputs import read_prompt_file, task_source

    try:
        if args.subject == "":
            raise InputError("--subject is empty (give '.' for every commit)")
        subject = re.compile(DEFAULT_SUBJECT if args.subject is None else args.subject, re.I)
    except (re.error, OverflowError, RecursionError) as exc:
        raise InputError(f"--subject {args.subject!r} is not a regular expression: {exc}") from None
    source = task_source(args)
    if not source.rev:
        raise InputError(f"pin the revision whose history to read: {args.source}@<rev> (a branch, tag or SHA)")
    refuse_typed(source, args)  # before the prompt file: a source refusal is not masked by an unreadable one
    try:
        text = read_prompt_file(args.prompt_file, DEFAULT_INSTRUCTION)
        tree = open_source(source, cache_dir_from_args(args))
        if not isinstance(tree, GitTree):  # a pinned source always opens as a git tree; kept for the type
            raise ValueError(f"{tree.label} is not a git revision")
        manifest = _manifest_or_exit(tree, args)
        opts = Options(out=Path(args.out), max_lines=args.max_lines, instruction=text, force=args.force)
        git_dir = source_git_dir(source, tree, cache_dir_from_args(args))
        if is_shallow(git_dir):
            raise ValueError("history generation needs a full clone; run git fetch --unshallow")  # exit 1: not an input
        h = History(git_dir)
        commits, n_read, n_merges = first_parent(h, tree.sha, args.commits, subject)
        outcomes = build_all(h, manifest, commits, opts, dry_run=args.dry_run)
    except InputError:  # a ValueError: the prompt file or manifest is a bad input (2), not a failed run (1)
        raise
    except run_errors() as exc:
        print(f"✗ {exc}", file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    print(f"{len(commits)} of {n_read} first-parent commit(s) of {tree.label} have a subject --subject matches"
          + (f"; {n_merges} merge commit(s) left out" if n_merges else ""))
    for o in outcomes:
        d = o.dropped
        what = (f"{o.task}: {o.n_hidden} hidden test file(s), {o.n_lines} line(s) outside the tests; the prompt "
                f"dropped {d.get('test_lines', 0)} line(s) naming a hidden test, {d.get('code_blocks', 0)} quoted "
                f"block(s), {d.get('links', 0)} link(s)") if o.status in ("written", "would write") \
            else f"{o.task}: {o.reason}"
        print(f"{o.status} {what}")
    n = {k: sum(o.status == k for o in outcomes) for k in ("written", "would write", "kept", "skipped")}
    done = n["would write"] if args.dry_run else n["written"]
    print(f"{done} task(s) {'to write' if args.dry_run else 'written'}, {n['kept']} kept, {n['skipped']} commit(s) "
          f"skipped; in {opts.out}")
    if not done and not n["kept"]:
        print("✗ no commit gave a task", file=sys.stderr)
        sys.exit(EXIT_FAILURE)


def _print_coverage(p: Plan) -> None:
    print(f"{p.documents_in_tree}/{p.documents} index documents in the tree"
          + (f" under {p.root_prefix}" if p.root_prefix else "")
          + f"; {p.granularity}; candidates: {p.candidates['references']} references, {p.candidates['derives']} derives")
    if p.unindexed:
        print(f"⚠ {len(p.unindexed)} tree file(s) of the indexed kinds are not in the index (first: "
              f"{p.unindexed[0]}): {p.dropped} target(s) whose name is a word in one dropped, as a gold could miss "
              "the file; index the whole tree", file=sys.stderr)


def _sha256(path: str) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def add_parser(eval_tasks_sub, positive_int) -> None:
    gen_p = eval_tasks_sub.add_parser(
        "generate", help="Write repository tasks from a source, no LLM: --from graph writes dokimi:graph_enum "
        "tasks (which files or functions reference a function, which classes derive from a class) with gold "
        "from a SCIP code index; --from replay writes one dokimi:review_replay task per merged pull request of a "
        "threads file; --from prs writes one dokimi:hidden_tests task per merged pull request of a pull request "
        "file (its description as the prompt, its test files hidden until grading, the rest of its diff as the "
        "oracle); --from history writes the same tasks from the bug-fix commits of the revision's first-parent "
        "history, no pull request file needed. Exits 2 on a usage error, among them a malformed source, an unpinned remote, a local source "
        "that is not a directory or a --cache-dir that is not a usable directory (so is a $DOKIMI_REPO_CACHE, without the flag). With graph, also 2 on an index that does not read or matches no file "
        "of the source, and 1 when no target of the index gave a task, the tasks cannot be written or the source "
        "cannot be resolved at the revision. With replay, prs or history, also 2 when a local source directory "
        "cannot be read, or the prompt file or the manifest (--manifest, --manifest-file or the default path) "
        "cannot be used. With replay or prs, also 2 when the threads or pull request file cannot be read or parsed, "
        "and 1 when no pull request gave a task, a task cannot be written, the source cannot be opened or git cannot "
        "read the manifest from it, or the threads or pull request file holds no pull request. With history, 2 on an "
        "unpinned source or a --subject that is empty or not a regular expression, and 1 when no commit gave a task, "
        "a task cannot be written, the source cannot be opened, is a shallow clone, or git cannot read its history or "
        "the manifest from it")
    gen_p.add_argument("source", help=SOURCE_HELP)
    gen_p.add_argument("--from", required=True, choices=SOURCES, dest="from_kind",
                       help="What the tasks are built from: graph (a code index), history (the source's commits), prs "
                       "(a pull request file) or replay (a threads file)")
    gen_p.add_argument("--threads", default=None, metavar="FILE",
                       help="--from replay: JSON holding the merged pull requests with their reviewThreads, as the "
                       "query in the contract (§4.6) returns them; pages of --paginate --slurp are read too")
    gen_p.add_argument("--prs", default=None, metavar="FILE",
                       help="--from prs: JSON holding the merged pull requests, as the query in the contract (§4.8) "
                       "returns them; pages of --paginate --slurp are read too")
    gen_p.add_argument("--manifest", default=None,
                       help="--from replay, prs or history: manifest path relative to the repository root (default "
                       ".agent-eval/repo-eval.yaml): its guidance globs and eval_dir are left out of every task")
    gen_p.add_argument("--manifest-file", default=None, dest="manifest_file",
                       help="--from replay, prs or history: read the manifest from this local file instead of from the tree")
    gen_p.add_argument("--window", type=positive_int, default=None,
                       help="--from replay: task.json `window`, and how near a thread's line a later commit of the PR "
                       "must change the file for `addressed` (default 5)")
    gen_p.add_argument("--max-lines", type=positive_int, default=None, dest="max_lines",
                       help="--from prs or history: skip a pull request or commit whose diff outside its tests and the "
                       "left-out files adds and removes more lines than this (default 400)")
    gen_p.add_argument("--commits", type=positive_int, default=None, metavar="N",
                       help="--from history: read the newest N first-parent commits of the revision, merges left out "
                       "(default 300)")
    gen_p.add_argument("--subject", default=None, metavar="REGEX",
                       help="--from history: the commits whose subject this matches, case-insensitive (default: fix, "
                       "bug, regress, crash, wrong, ... ; '.' takes every commit); a revert, fixup!, squash! or amend! "
                       "commit is never one")
    gen_p.add_argument("--prompt-file", default=None, dest="prompt_file",
                       help="--from replay: the agent's prompt (default: a review prompt asking for the findings JSON); "
                       "--from prs: the instruction after the PR's title and description (default: implement the "
                       "change; its tests are hidden); --from history: the same, after the commit's subject and message")
    gen_p.add_argument("--index", default=None, metavar="FILE",
                       help="A SCIP code index of the source at its revision (scip-python, scip-clang, ...); "
                       "dokimi never builds one")
    cli_flags.add(gen_p, "output", "--out-dir", dest="out", required=True,
                       help="Directory that gets one <task id>/ per task, usually the manifest's `tasks`")
    gen_p.add_argument("--references", type=non_negative_int, default=None, metavar="N",
                       help="Reference tasks to write (default 9); about half with a name other symbols share")
    gen_p.add_argument("--derives", type=non_negative_int, default=None, metavar="N",
                       help="Direct-subclass tasks to write (default 3)")
    gen_p.add_argument("--seed", type=int, default=None, help="Seed of the choice among the candidates (default 7)")
    gen_p.add_argument("--max-turns", type=positive_int, default=None, dest="max_turns",
                       help="task.json max_turns (default 40)")
    gen_p.add_argument("--force", action="store_true",
                       help="Rewrite a task directory that has a task.json (default: keep it and its edits); with prs or "
                            "history, a pull request's task from the other source is kept even so")
    gen_p.add_argument("--dry-run", action="store_true", dest="dry_run",
                       help="--from graph or history: print the chosen tasks without writing them")
    gen_p.add_argument("--cache-dir", default=None, dest="cache_dir",
                       help="Clone cache directory (default: $DOKIMI_REPO_CACHE or ~/.cache/dokimi/repos)")
    gen_p.set_defaults(func=cmd_eval_tasks_generate)
