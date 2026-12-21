# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``eval graph``: build the need graph ``eval coverage`` scores against, then freeze it (#331).

The graph is built from the skill's name and description only; the body is read off the
disk with the frontmatter but never reaches the model. The written file is the frozen
input: the command never replaces an existing file, since the coverage map (``eval coverage``)
points at its ids.
"""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, TypeVar

from dokimi.exit_codes import EXIT_FAILURE
from dokimi.files import InputError

if TYPE_CHECKING:
    from collections.abc import Callable

    from dokimi.novelty.client import LLMClient
    from dokimi.novelty.needs import NeedGraph

T = TypeVar("T")


def _frozen(out: Path) -> InputError:
    return InputError(f"{out} exists; a need graph is frozen once written (delete it to rebuild)")


def _publish(graph: dict, out: Path) -> dict:
    """Validate and write ``graph`` to a staged sibling, then publish it without replacing ``out``.

    ``os.link`` fails when ``out`` exists, so a file that appeared during the model call
    (another run, an editor) is refused rather than replaced. A filesystem with no hard
    links (vfat, some SMB and FUSE mounts) is refused with exit 2 and ``out`` is never
    created there: a create-then-write could be killed half-way, and the truncated file
    would be frozen, so every later run refused it.

    The staging happens in a directory made fresh for this write, so its name cannot be
    guessed and planted: a symlink at a predictable staging name would send the write to
    an unrelated file in a shared directory.
    """
    from dokimi.artifacts import ArtifactValidationError, save_artifact

    stage_dir = None
    keep_stage = False  # a rejected payload is kept beside the staged file, and the message names it
    try:
        stage_dir = Path(tempfile.mkdtemp(prefix=".eval-graph-", dir=out.parent))
        staged = stage_dir / out.name
        published = save_artifact("need_graph", graph, staged)
        try:
            os.link(staged, out)
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno in _NO_HARD_LINKS:
                raise InputError(
                    f"cannot write {out}: no hard links on this filesystem, so the graph is not "
                    f"published there ({exc.strerror or exc}); write it to a filesystem with hard links"
                ) from exc
            raise  # a full disk or an I/O error: the outer handler names it
        return published
    except ArtifactValidationError:
        keep_stage = True
        raise
    except FileExistsError:
        raise _frozen(out) from None
    except OSError as exc:
        raise InputError(f"cannot write {out}: {exc.strerror or exc}") from exc
    finally:
        if stage_dir is not None and not keep_stage:
            shutil.rmtree(stage_dir, ignore_errors=True)


def _publish_json(graph: dict, out: Path, cost: dict) -> None:
    """Report the model spend even if publication fails after the call."""
    from dokimi import cli_output
    from dokimi.artifacts import ArtifactValidationError

    try:
        published = _publish(graph, out)
    except InputError as exc:
        code, message = "input", str(exc)
    except ArtifactValidationError as exc:
        code, message = "infra", str(exc)
    else:
        cli_output.emit_leaf("eval graph", published, artifacts={"out": str(out)}, cost=cost)
        return
    cli_output.emit(cli_output.error_document("eval graph", code, message, run_id=cli_output.current_run_id(),
                                              reason=message, cost=cost))
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(cli_output.EXIT_OF_ERROR[code])


def _preflight(out: Path, skill: str) -> tuple[str, str]:
    """Refuse a frozen or unwritable --out, or an unloadable skill, before the paid call; return the skill's name and description."""
    from dokimi.novelty.artifact import load_artifact_ref

    try:
        present = out.exists() or out.is_symlink()
    except OSError as exc:  # a parent this user cannot search
        raise InputError(f"cannot stat {out}: {exc.strerror or exc}") from exc
    if present:
        raise _frozen(out)
    try:
        _kind, name, description, _frontmatter, _body = load_artifact_ref(_as_skill(skill))
    except InputError as exc:  # the loader's message names --artifact, which this command does not have
        raise InputError(f"cannot load skill {skill}: {str(exc).partition(': ')[2] or exc}") from exc
    try:  # before the paid call, not after it: a missing directory is made, as save_artifact does
        out.parent.mkdir(parents=True, exist_ok=True)
        writable = os.access(out.parent, os.W_OK | os.X_OK)
    except OSError as exc:
        raise InputError(f"cannot write to {out.parent}: {exc.strerror or exc}") from exc
    if not writable:
        raise InputError(f"cannot write to {out.parent}: checked before the paid call")
    _check_hard_links(out)
    return name, description


def _provider_and_model(args: argparse.Namespace) -> tuple[str, str]:
    """The graph author's provider and model; provenance records gemini/x as google-vertex/x."""
    from dokimi.llm import PROVIDER_ALIASES

    provider, model = args.extract_model
    return PROVIDER_ALIASES.get(provider, provider), model


def _graph_failed(args: argparse.Namespace, client: LLMClient, message: str,
                  *, status: str = "failed", reason: str | None = None) -> NoReturn:
    if args.json:
        from dokimi.cli_output import emit_leaf
        from dokimi.novelty.cost import cost_block

        emit_leaf("eval graph", None, status=status, reason=reason or message,
                  cost=cost_block(client, args.max_usd))
    print(message, file=sys.stderr)
    sys.exit(EXIT_FAILURE)


def _asked(call: Callable[[int], T]) -> T:
    """``call(attempt)``, asked once more when its reply is unusable: no JSON, or no node (#331).

    The second ask has its own draw index, so the response cache cannot replay the first reply (a
    reply with a node is cached even when it is only a goal restatement). It is billed to the run's
    one cap like every call. A second bad reply propagates to the caller.
    """
    from dokimi.novelty.client import UnparseableReply

    try:
        return call(0)
    except UnparseableReply as exc:
        print(f"Warning: the model's reply was unusable ({exc}); asking once more", file=sys.stderr)
    return call(1)


def _author(name: str, description: str, args: argparse.Namespace,
            client: LLMClient) -> tuple[NeedGraph, bool, int]:
    """Ask the graph author for the graph. Returns (graph, unmetered, goal nodes removed); exits 1 on a failed call.

    A reply is unusable when no node is left once the ``Goal:`` restatement is removed, so the
    retry covers a goal-only reply too.
    """
    from dokimi.novelty.client import SpendCapReached, UnparseableReply
    from dokimi.novelty.needs import build_need_graph, drop_goal_nodes

    no_node = f"Error: the model returned no usable need node for {name}; nothing was written"

    def ask(attempt: int) -> tuple[NeedGraph, bool, int]:
        try:
            graph = build_need_graph(name, description, client=client, strict=True, draw=attempt)
            unmetered = False
        except SpendCapReached as exc:
            reply = exc.reply
            # A reply cut at the output ceiling is no graph, priced or not (as LLMClient.text refuses it).
            if exc.reason != "no_price" or reply is None or exc.truncated:
                raise
            # The call is paid for and its reply is the graph, as measure.py keeps such a reply.
            graph, unmetered = _graph_from_unmetered(name, description, reply), True
        goal_nodes = drop_goal_nodes(graph)
        if not graph.nodes:
            if unmetered:  # the spend cap cannot authorize a retry after an unpriced call
                _graph_failed(args, client, no_node)
            raise UnparseableReply("no usable need node")
        return graph, unmetered, goal_nodes

    try:
        return _asked(ask)
    except SpendCapReached as exc:
        _graph_failed(args, client, f"{exc}; nothing was written", status="budget_stopped")
    except UnparseableReply:
        _graph_failed(args, client, no_node)
    except Exception as exc:  # noqa: BLE001 - an unreachable model exits non-zero, not "an empty graph"
        _graph_failed(args, client, f"Error: the graph-author call failed: {exc}; nothing was written",
                      reason="The graph-author call failed. See stderr.")



def cmd_eval_graph(args: argparse.Namespace) -> None:
    """Write a need_graph.v1 file; exit 2 on a bad input or an existing --out, 1 on a failed or empty build."""
    from dokimi.novelty.client import LLMClient
    from dokimi.novelty.cost import spend_cap
    from dokimi.novelty.needs import PROMPT_VERSION

    out = Path(args.out)
    name, description = _preflight(out, args.skill)
    provider, model = _provider_and_model(args)
    client = LLMClient(model=model, provider=provider, role="graph", cap=spend_cap(args, provider),
                       output_limit_configurable=False)
    graph, unmetered, goal_nodes = _author(name, description, args, client)
    if unmetered:  # said only once the reply is a graph: a refusal names no graph
        print(f"Warning: no price is known for {provider}/{model}, so this call could not be metered; "
              "its reply is the graph", file=sys.stderr)
    graph.provenance = {"model": f"{provider}/{model}", "prompt_version": PROMPT_VERSION, "draws": 1,
                        "removed": {"goal_label": goal_nodes}}
    data = graph.as_dict()
    if args.json:
        from dokimi.novelty.cost import cost_block

        _publish_json(data, out, cost_block(client, args.max_usd))
        return
    _publish(data, out)
    counts = graph.summary()["by_path_class"]
    print(f"{out}: {len(graph.nodes)} nodes ("
          + ", ".join(f"{c} {n}" for c, n in counts.items() if n) + ")")
    print("Every node is a hypothesis: review the file, then run `dokimi eval coverage` to map the evals to its ids.")


_NO_HARD_LINKS = {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP}


def _check_hard_links(out: Path) -> None:
    """Refuse a filesystem with no hard links before the paid call: the graph is published by one."""
    probe = None
    try:
        probe = Path(tempfile.mkdtemp(prefix=".eval-graph-probe-", dir=out.parent))
        (probe / "a").write_bytes(b"")
        os.link(probe / "a", probe / "b")
    except OSError as exc:
        if exc.errno in _NO_HARD_LINKS:
            raise InputError(
                f"cannot write {out}: no hard links on this filesystem, so the graph is not "
                f"published there ({exc.strerror or exc}); write it to a filesystem with hard links"
            ) from exc
        raise InputError(f"cannot write {out}: {exc.strerror or exc}") from exc
    finally:
        if probe is not None:
            shutil.rmtree(probe, ignore_errors=True)


def _graph_from_unmetered(name: str, description: str, reply: str):
    """The graph of a paid reply whose call had no known price (the reply is kept, as measure.py keeps it)."""
    from dokimi.novelty.client import parse_json_object
    from dokimi.novelty.needs import graph_from_reply

    try:
        data = parse_json_object(reply, strict=False)
    except ValueError:  # not a JSON object: no node, so the caller refuses it
        data = {}
    return graph_from_reply(name, description, data)


def _as_skill(ref: str) -> str:
    """A bare path is a ``skill:`` ref: a text artifact has no description to build from."""
    return ref if ref.startswith("skill:") else f"skill:{ref}"


def register(eval_sub) -> None:
    """Add ``eval graph`` to the ``eval`` group."""
    from dokimi.commands.novelty_run import add_spend_cap
    from dokimi.commands._shared import judge_ref as model_ref
    from dokimi.defaults import DEFAULT_EXTRACT_MODEL_REF as default
    p = eval_sub.add_parser(
        "graph",
        help="Build the need graph for `eval coverage` from a skill's name and description (one retry for an unusable reply)",
    )
    p.add_argument("skill", help="Skill directory or SKILL.md; only its name and description are sent")
    p.add_argument("--out", required=True,
                   help="need_graph.v1 file to write; refused when it exists (the graph is frozen)")
    p.add_argument("--json", action="store_true", help="Print cli_output.v1 with the published graph under data")
    p.add_argument("--extract-model", type=model_ref, default=model_ref(default), dest="extract_model",
                   metavar="PROVIDER/MODEL", help=f"Graph author (default: {default})")
    add_spend_cap(p)
    p.set_defaults(func=cmd_eval_graph, emits_cli_output=True, cli_kind="eval graph")
