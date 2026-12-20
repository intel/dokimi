# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo run``: one agent per (task, arm, model, rep) cell, then ``grade`` (contract §1.1, §4).

A cell is a run directory under the batch directory:

- the workspace is prepared on the host (:mod:`.workspace`) and ``meta.json``
  written;
- the agent runs in its own container, which mounts only the workspace, the
  per-run ``home``, ``config`` and scratch directories (those ``image.env``
  places under ``{run_dir}``), the caches, the harness executable and the
  framework's helper scripts, all at the fixed paths. ``{eval_dir}`` and
  ``{source_dir}`` are never mounted;
- after it exits, its trace becomes ``events.jsonl`` and ``answer.txt``, and
  ``task.json`` is copied in;
- ``grade`` runs in a separate container and the framework's verdict goes to
  ``result.json``. A cell with ``result.json`` is done and is skipped unless
  ``force``; a cell without one is *missing* (it never finished), not failed.
- a cell whose task's ``host`` requirements this host does not meet
  (:mod:`.host`) is not run: its directory holds only ``unsupported.json``
  with the reason, and it is neither failed nor missing. A later run on a host
  that meets them runs it.
- a cell such a task has when the host probe itself failed is not run either:
  ``probe_failed.json`` with the reason joins what an earlier run left in its
  directory, except an old ``unsupported.json``, which goes. It is no verdict on the host, so not unsupported, and not missing;
  a later run whose probe works removes it.

The agent must reach its model. The contract gives it one route, a proxy that
allows only the harness profile's ``egress`` hosts; until that proxy exists a
run needs an explicit ``agent_network`` (``host`` or ``bridge``), which is
recorded in ``meta.json`` and flagged by the report.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import stat
import subprocess
import sys
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Container, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dokimi.provenance import UNKNOWN, status_of

from .agent_env import add_harness_env
from .container import (
    DEFAULT_NAME_PREFIX,
    HARNESS_DIR,
    RUN_DIR,
    SUPPORT_DIR,
    WORKSPACE,
    ContainerError,
    BatchInterrupted,
    ContainerResult,
    ContainerSpec,
    DockerError,
    EgressNotImplemented,
    Mount,
    clear_halt,
    docker_network,
    halt_and_kill_started,
    halted,
)
from . import batch_ledger
from .answers import convert_answer
from .arms import skill_unmeasured, skill_usage, slug
from .batch_ledger import (  # re-exported: the names callers and tests take from the runner
    ExecutionMismatch,  # noqa: F401
    UnreadableResult,
    cell_name,
    finished_result,
    harness_sha256,
    write_json as _write_json,
)
from .cell_replace import kept_until_replaced, remove_tree, settle_replaced
from .bases import MCP_CONFIG, NOT_UTF8, mcp_config_error
from .batch_spend import SPEND_FILE, _read_batch_spend, _reserve, _write_batch_spend
from .events import convert
from .choices import with_choices
from .transcript import Transcript
from . import run_context
from .probes import effective_patterns, probes_for, with_probes
from .uptake import arm_uptake
from .useful import first_useful
from .grading import EvalContext, failed_outcome, outcome, run_entry
from .egress import PROXIED_NETWORK, EgressSidecar, allowed_hosts
from .harness_profile import HarnessProfile
from .login_carry import drop_login
from .held_guidance import HeldGuidance, held_guidance
from .host import fingerprint_id, log_labelled, match_report, probe_host, unmet, validate_tasks
from .guidance_globs import matches_guidance
from .manifest import scratch_name
from .process_metrics import process_metrics
from .workspace import OVERLAY_ARM, PrepError, Task, parse_arm, prepare_workspace

SUPPORT_HOST = Path(__file__).resolve().parent / "support"
CONFIG_DIR = f"{RUN_DIR}/config"


def host_config_values(config_dir: Path) -> dict[str, str]:
    """What fills {config_dir} and {support_dir} in a profile's config files when the harness runs on the host."""
    return {"config_dir": config_dir.as_posix(), "support_dir": SUPPORT_HOST.as_posix()}


_MOUNTED_ENTRIES = frozenset({"workspace", "home", "config"})  # mounted whatever image.env says


@dataclass
class AgentOptions:
    profile: HarnessProfile
    model: str
    harness_bin: Path              # host executable, mounted read-only at /eval/harness/<name>
    agent_network: str | None = None  # explicit opt-in while the egress proxy is missing
    egress_proxy: bool = False     # --egress-proxy: the agent's requests go through a per-cell sidecar (repos/egress.py)
    harness_version: str | None = None
    tools: str = "all"
    delegation: str = "native"     # DELEGATION_MODES; "none" runs the profile's no-subagent tool arguments
    timeout_s: float = 2700
    max_turns: int = 200
    budget_usd: float = 2.0
    probes: dict[str, tuple[str, ...]] | None = None  # the run's --probes, over the manifest's (repos/probes.py)
    candidates: dict[str, dict[str, tuple[str, ...]]] | None = None  # the run's --candidates (repos/choices.py)


def execution_record(opts: AgentOptions, arm: str | None = None, *,
                     manifest_probes: dict[str, tuple[str, ...]] | None = None) -> dict[str, str]:
    """How the cell's agent was started, as ``meta.json`` and ``result.json`` record it.

    The executable is digested for each cell, not once per batch: a cell records the bytes it actually ran, so a
    binary replaced mid-batch shows up as cells of two executions, which the next run refuses. A cell of the
    overlay arm also records the profile's overlay: the arm keeps that overlay's file, so another one is another run."""
    beside = opts.harness_bin.resolve().parent  # where harness_mounts takes the companions from
    companions = {n: harness_sha256(beside / n) if (beside / n).is_file() else None
                  for n in opts.profile.bin_companions}
    overlay = opts.profile.overlay if arm is not None and parse_arm(arm).base == OVERLAY_ARM else None
    probes = {**(manifest_probes or {}), **(opts.probes or {})} or None
    inputs: dict[str, Any] = {"candidates": opts.candidates, "probes": probes}
    if opts.egress_proxy:  # added only when on: the other cells keep their execution ids
        inputs["egress_proxy"] = True
    return batch_ledger.execution_record(opts.profile, opts.tools, opts.delegation, harness_sha256(opts.harness_bin),
                                         opts.harness_version, companions, overlay, inputs)


def check_batch_executions(batch_dir: Path, options: list[AgentOptions], replacing: set[str] | None = None,
                           *, manifest_probes: dict[str, tuple[str, ...]] | None = None) -> None:
    """Refuse, before anything runs, a batch dir whose finished cells ran with another execution than ``options``
    (see :func:`batch_ledger.check_batch_executions`). Each option's plain cells and its overlay cells are both
    this execution, so a batch may hold either kind of cell of one profile."""
    wanted = {execution_record(o, a, manifest_probes=manifest_probes)["id"] for o in options for a in (None, OVERLAY_ARM)}
    batch_ledger.check_batch_executions(batch_dir, wanted, replacing)


def agent_egress_hosts(opts: AgentOptions, task: Task) -> tuple[str, ...]:
    """The hosts an agent of this profile and task must reach: the harness profile's and the task's ``egress``."""
    return tuple(opts.profile.egress) + tuple(task.egress)


def agent_network(opts: AgentOptions, ctx: EvalContext, task: Task) -> str:
    """The agent container's network: offline only when nothing needs egress, else the explicit opt-in.

    With ``--egress-proxy`` it is the cell's own internal network, which :func:`run_cell` creates with its sidecar;
    this returns the marker :data:`PROXIED_NETWORK` and checks the allowlist before any container starts."""
    if opts.egress_proxy:
        allowed_hosts(agent_egress_hosts(opts, task))
        return PROXIED_NETWORK
    needs = agent_egress_hosts(opts, task)
    network = ctx.manifest.image.network if ctx.manifest.image else "none"
    if not needs or network == "public":
        return opts.agent_network or docker_network(network)
    if opts.agent_network:
        return opts.agent_network
    raise EgressNotImplemented(
        f"egress proxy not implemented: the {opts.profile.name} agent must reach {', '.join(needs)} "
        "through the contract §2 proxy. Pass --agent-network host (or bridge) to give the agent's "
        "container that network instead; it is recorded in meta.json and flagged in the report.")


def agent_layout(ctx: EvalContext, run_dir: Path, task: Task) -> tuple[list[Mount], dict[str, str]]:
    """Mounts and environment of the agent's container, without the harness itself."""
    run_dir = run_dir.resolve()
    mounts = [Mount(run_dir / "workspace", WORKSPACE)]
    for sub in ("home", "config", *scratch_dirs(ctx)):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
        mounts.append(Mount(run_dir / sub, f"{RUN_DIR}/{sub}"))
    return mounts + ctx.cache_mounts(), ctx.base_env(task)


def scratch_dirs(ctx: EvalContext) -> list[str]:
    """Top-level run-dir entries ``image.env`` points at (``{run_dir}/ob`` -> ``ob``): per-run state."""
    out: list[str] = []
    for key, value in (ctx.manifest.image.env if ctx.manifest.image else {}).items():
        try:
            name = scratch_name(value)
        except ValueError as exc:  # parse_manifest refuses it too; this guards a manifest built another way
            raise PrepError(f"image.env {key}: {exc}") from exc
        if name and name not in _MOUNTED_ENTRIES and name not in out:
            out.append(name)
    return out


def task_caps(task: Task, opts: AgentOptions) -> dict[str, float]:
    """The agent's timeout, turn and USD caps: ``task.json``'s, else the run's. Each must be finite and > 0."""
    caps = {}
    for key, default in (("timeout_s", opts.timeout_s), ("max_turns", opts.max_turns),
                         ("budget_usd", opts.budget_usd)):
        value = task.raw.get(key)
        value = default if value is None else value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            # NaN would make charged_usd, and so the batch total, NaN: --max-usd would never trip
            raise PrepError(f"task {task.id}: {key} must be a positive, finite number, got {value!r}")
        caps[key] = float(value)
    caps["max_turns"] = int(caps["max_turns"])
    return caps


def _add_arm_use(record: dict[str, Any], meta: dict[str, Any], task: Task, skills: dict[str, Any] | None,
                 uptake_of: tuple[list[str], list[str]], events: list[Any] | None, resolve: Callable[[str], str | None] | None = None) -> None:
    """Did the agent use what the arm installed (skills) or added (files, MCP servers)? ``resolve``: the links."""
    if meta.get("skills"):  # without a trace the usage is unmeasured, not zero
        record["skills"] = skills if skills is not None else skill_unmeasured(
            [s["name"] for s in meta["skills"]], task.expected_skill)
    if meta.get("guidance_skill"):  # apart from the catalog's usage: it is not in the names the catalog's usage counts
        record["guidance_skill_loaded"] = (None if events is None else
                                           bool(skill_usage(events, [meta["guidance_skill"]["name"]], None, resolve)["skills_used"]))
    if any(uptake_of):  # an arm that added something to use: did the agent use it (#41 D4)
        record["uptake"] = arm_uptake(events, *uptake_of, WORKSPACE, resolve)


def _workspace_args(task: Task, opts: AgentOptions, rd: Path, meta: dict[str, Any]) -> frozenset[str]:
    """Record the ``args_if_present`` the cell runs with, and check the MCP config it gets; returns the files present."""
    present = frozenset(n for n in opts.profile.args_if_present if (rd / "workspace" / n).exists())
    meta["args_if_present"] = opts.profile.applied_args(opts.tools, present)  # the ones the cell runs with
    if MCP_CONFIG in meta["args_if_present"]:  # the arm may have written it: check what the agent is given
        try:
            problem = mcp_config_error((rd / "workspace" / MCP_CONFIG).read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            problem = NOT_UTF8
        if problem:
            raise PrepError(f"task {task.id}: {MCP_CONFIG} in the workspace is {problem}; the agent's CLI would exit "
                            "on it before its first turn")
    return present


def _write_trace_events(rd: Path, transcript: Transcript, ctx: EvalContext, opts: AgentOptions,
                        errors: list[str]) -> None:
    """Write probe and choice events while keeping grading independent of either matcher."""
    try:
        probed = with_probes(transcript.events, probes_for(ctx.manifest.probes, opts.probes), errors)
    except Exception as exc:  # noqa: BLE001  # the events go on without probes: the grade must not depend on them
        probed = transcript.events
        errors.append(f"probe matching failed ({type(exc).__name__}): {str(exc)[:200]}")
    try:
        shown = with_choices(probed, opts.candidates or {}, transcript.added_text)
    except Exception as exc:  # noqa: BLE001  # optional choice evidence must not cost a cell its grade
        shown = probed
        errors.append(f"choice matching failed ({type(exc).__name__}): {str(exc)[:200]}")
    (rd / "events.jsonl").write_text(transcript.events_jsonl(shown), encoding="utf-8", errors="replace")


def _cpu_provenance(cpus: float | None, key: str) -> dict[str, float]:
    return {} if cpus is None else {key: cpus}


def run_cell(ctx: EvalContext, task: Task, arm: str, rep: int, batch_dir: Path, opts: AgentOptions,
             force: bool = False, host: dict[str, Any] | None = None,
             match: dict[str, Any] | None = None) -> dict[str, Any]:
    """Prepare, run the agent, grade. Returns the cell's ``result.json`` (``skipped`` when it existed).

    ``host`` (the probed facts of :func:`.host.probe_host`) is recorded in ``meta.json``; ``match`` (a
    labelled run's :func:`.host.match_report`) too, and in ``result.json`` as ``host_match``."""
    rd = batch_dir / cell_name(task.id, arm, opts.model, rep)
    execution = execution_record(opts, arm, manifest_probes=ctx.manifest.probes)
    done = batch_ledger.reused_result(rd, execution, force)
    if done is not None:
        return {**done, "skipped": True}
    network = agent_network(opts, ctx, task)
    grade_network = docker_network(ctx.manifest.image.network if ctx.manifest.image else "none", task.egress)
    caps = task_caps(task, opts)
    cpus = getattr(ctx.runner, "cpus", None)
    if rd.exists():
        remove_tree(rd)
    rd.mkdir(parents=True)
    meta = prepare_workspace(ctx.git_dir, ctx.manifest, task, arm, rd, opts.profile, ctx.content_dir,
                             base_git_dir=ctx.git_dir_for(task.id))
    held = held_guidance(rd, ctx.manifest)  # before the agent runs: a file it creates is not guidance it read
    meta.update(harness=opts.profile.name, harness_version=opts.harness_version, model=opts.model, rep=rep,
                batch=batch_dir.name, agent_network=network, egress_proxy=opts.egress_proxy, execution=execution, host=host,
                isolation=opts.profile.isolation, **_cpu_provenance(cpus, "container_cpus"))
    _add_origin(meta, ctx, task, match)
    present = _workspace_args(task, opts, rd, meta)
    _write_json(rd / "meta.json", meta)
    skills: dict[str, Any] | None = None
    login_note = ""

    mounts, env = agent_layout(ctx, rd, task)
    bin_in = f"{HARNESS_DIR}/{opts.harness_bin.name}"
    mounts += [*harness_mounts(opts), Mount(SUPPORT_HOST, SUPPORT_DIR, read_only=True)]
    passed = add_harness_env(opts.profile, env, CONFIG_DIR)  # credentials by name only
    env["DOKIMI_HOOK_LOG"] = f"{CONFIG_DIR}/hook.log"
    # Opened after the last step that can fail before the try below, whose finally closes it on every exit.
    sidecar = EgressSidecar.open(ctx.runner, rd.name, agent_egress_hosts(opts, task)) if opts.egress_proxy else None
    if sidecar is not None:
        env.update(sidecar.proxy_env())
    try:  # the cell's dir is kept: a carried login must not stay in it, whatever fails once it is copied
        opts.profile.write_config(rd / "config", {"config_dir": CONFIG_DIR, "support_dir": SUPPORT_DIR})
        config_sha = run_context.config_digests(rd, opts.profile, present)  # before the agent can change them
        argv = opts.profile.argv(prompt=opts.profile.prompt(str(task.raw["prompt"])), model=opts.model,
                                 tools=opts.tools, delegation=opts.delegation, max_turns=int(caps["max_turns"]),
                                 budget_usd=caps["budget_usd"], bin_path=bin_in, present=present)
        spec = ContainerSpec(image=ctx.image, argv=argv, workdir=WORKSPACE, mounts=mounts, env=env, pass_env=passed,
                             network=sidecar.network if sidecar is not None else network,
                             own_network=sidecar is not None, name=container_name(rd.name, "agent"))
        result = ctx.runner.run(spec, stdout=rd / "agent.stdout", stderr=rd / "agent.stderr",
                                timeout_s=caps["timeout_s"])
    finally:  # a failed write-back is noted below: it must not cost the finished call its grade and charge
        try:
            drop_login(opts.profile, rd / "config")
        except OSError as exc:
            login_note = f"the carried login could not be written back or removed: {exc}"
        if sidecar is not None:  # the decisions go to egress.jsonl and the sidecar goes, whatever the agent did
            sidecar.close(rd)

    # The agent has run and may have spent its cap: from here on the cell is graded, never dropped,
    # except a crash before its first trace line (CellCrash below).
    agent: dict[str, Any] = {
        "rc": result.returncode, "timed_out": result.timed_out, "wall_s": result.wall_s, "cost_usd": None,
        # A killed harness reports no cost; the batch budget counts the cell's cap instead of $0.
        "charged_usd": caps["budget_usd"], "num_turns": None, "is_error": None, "result_subtype": None,
        "input_tokens": None, "output_tokens": None, "cache_read_tokens": None,
        "cache_write_tokens": None, "usage_scope": None, "first_prompt_tokens": None, "subagent_calls": None,
        "plugins": [], "over_budget": False, "caps": caps, "network": network,
        "trace_errors": [login_note] if login_note else [], **_cpu_provenance(cpus, "cpus")}
    if sidecar is not None:
        agent["egress_proxy"] = sidecar.summary()
    process: dict[str, Any] | None = None  # null when the trace could not be read
    added = meta.get("arm_patch") or {}
    uptake_of = (added.get("added") or [], added.get("mcp_servers") or [])
    events = None  # the trace's events once it parsed; none: the uptake is unmeasured
    useful_events = None  # the same events when no line of the trace was dropped: a dropped line may hold the hit
    probe_errors: list[str] = []  # a probe matcher that raises costs the probe events only, and is noted
    meta["probes"] = effective_patterns(ctx.manifest.probes, opts.probes)  # the patterns the cell ran with
    try:
        raw = (rd / "agent.stdout").read_text(encoding="utf-8", errors="replace")
        transcript = convert(opts.profile.trace, raw, WORKSPACE)
        _write_trace_events(rd, transcript, ctx, opts, probe_errors)
        failed = transcript.is_error or not result.ok  # a crashed review is missing, not clean
        answer = convert_answer(opts.profile.answer_format, transcript.answer, WORKSPACE, failed=failed,
                                messages=transcript.agent_messages)
        (rd / "answer.txt").write_text(answer, encoding="utf-8", errors="strict")
        _write_json(rd / "task.json", task.raw)
        meta["harness_version"] = transcript.harness_version or opts.harness_version
        meta["model_resolved"] = transcript.model_resolved()  # an alias can map `model` to another one
        _write_json(rd / "meta.json", meta)
        started = bool(transcript.events) or transcript.result_seen  # else the agent never started
        _refuse_a_crash_before_the_trace(opts, raw, transcript, result, started, float(agent["charged_usd"]))
        if started:
            events = transcript.events
            useful_events = None if transcript.dropped_lines else events
        cost = transcript.cost_usd
        agent.update(
            cost_usd=cost, charged_usd=cost if cost is not None else caps["budget_usd"],
            num_turns=transcript.num_turns, is_error=transcript.is_error,
            result_subtype=transcript.result_subtype, input_tokens=transcript.input_tokens,
            output_tokens=transcript.output_tokens, cache_read_tokens=transcript.cache_read_tokens,
            cache_write_tokens=transcript.cache_write_tokens, usage_scope=transcript.usage_scope,
            first_prompt_tokens=transcript.first_prompt_tokens,
            subagent_calls=transcript.subagent_calls, plugins=transcript.plugins,
            over_budget=cost is not None and cost > caps["budget_usd"],
            trace_errors=([login_note] if login_note else []) + (transcript.errors + probe_errors[:1])[:5])  # one probe note: five would fill the list
        run_context.save(rd, run_context.build(opts.profile, model=opts.model, harness_version=opts.harness_version,
                                               argv=argv, transcript=transcript, config_sha256=config_sha),
                         agent["trace_errors"])
        if events is not None:  # after the cost is recorded: a metric that fails must not cost the cell its record
            process = _process_or_null(ctx, events, agent["trace_errors"], transcript.unknown_reads, held)
        if meta.get("skills") and started:
            skills = skill_usage(transcript.events, [s["name"] for s in meta["skills"]], task.expected_skill, held.resolved)
        # A Ctrl-C does not kill the grade: the cell is past its agent, so it is recorded (contract §9).
        graded = run_entry(ctx, "grade", task, rd, grade_network, container_name(rd.name, "grade"))
        grade = outcome(task, rd, graded)
    except CellCrash:  # the harness failed before its trace: the cell is not graded, it has no result
        raise
    except Exception as exc:  # noqa: BLE001  # the grade run failed to start, or the host failed around it
        # What the agent left behind (a read-only .git, a hostile trace) can break any host step after it.
        # Excluding the run would favour arms that break workspaces (contract §4.2): it fails the task.
        what = "grade run failed" if isinstance(exc, ContainerError) else f"host error after the agent ran ({type(exc).__name__})"
        detail = "\n".join([str(exc)[:300], *getattr(exc, "__notes__", [])])
        grade = failed_outcome(f"{what}: {detail}")
    record: dict[str, Any] = {"task": task.id, "family": task.family, "arm": arm, "model": opts.model,
                              "model_resolved": meta.get("model_resolved"), "rep": rep,
                              "harness": opts.profile.name, "harness_version": meta["harness_version"],
                              "base_date": meta["base_date"], "execution": execution, "score_task": bool(task.score),
                              "score_max": task.score["max"] if task.score else None, "agent": agent,
                              "process": process, "first_useful": first_useful(task.useful, useful_events, held.resolved), "grade": grade,
                              "host_fingerprint": fingerprint_id(host) if host is not None else None}
    if match is not None:
        record["host_match"] = match
    return _finish_record(record, rd, task, meta, (skills, uptake_of, events, held.resolved), float(agent["charged_usd"]))


def _add_origin(meta: dict[str, Any], ctx: EvalContext, task: Task, match: dict[str, Any] | None) -> None:
    """The additive ``meta.json`` keys: ``host_match`` of a labelled run, ``base_repo`` of a suite task."""
    if match is not None:
        meta["host_match"] = match
    if ctx.suite is not None and task.id in ctx.suite.meta:  # only a suite task's base is elsewhere
        meta["base_repo"] = ctx.suite.meta[task.id]


def _finish_record(record: dict[str, Any], rd: Path, task: Task, meta: dict[str, Any], arm_use: tuple[Any, Any, Any, Any],
                   charged_usd: float) -> dict[str, Any]:
    """The cell's ``record`` with its task status and arm use, saved as ``result.json``; a run dir it cannot be
    written to is a :class:`CellCrash` that keeps the charge."""
    if status_of(task.raw) != UNKNOWN:  # absent means unknown to the report: a task without one writes no key
        record["task_status"] = status_of(task.raw)
    _add_arm_use(record, meta, task, *arm_use)
    try:
        _own_dir(rd)  # the grader had the run dir read-write, and may have taken write access away
        _write_json(rd / "result.json", record)
    except OSError as exc:
        raise CellCrash(f"cannot write result.json: {exc}", charged_usd) from exc
    return record


def run_process_metrics(ctx: EvalContext, events: list[dict[str, Any]], unknown_reads: int = 0,
                        held: Container[str] | None = None) -> dict[str, Any]:
    """``result.json`` ``process``: the framework's counts and the manifest's ``process_metrics`` (contract §4.1).

    ``held``: the guidance files the workspace held as the agent started; a path outside it is no guidance read
    (a multi-file read cannot say which file failed). None: any path the globs match."""
    globs = ctx.manifest.guidance_globs
    return process_metrics(events, lambda path: matches_guidance(globs, path) and (held is None or path in held),
                           ctx.manifest.process_metrics, unknown_reads,
                           held.resolved if isinstance(held, HeldGuidance) else None)


def _process_or_null(ctx: EvalContext, events: list[dict[str, Any]], errors: list[str],
                     unknown_reads: int = 0, held: Container[str] | None = None) -> dict[str, Any] | None:
    """The cell's ``process``, or None when its metrics raise: a best-effort count must not fail the task."""
    try:
        return run_process_metrics(ctx, events, unknown_reads, held)
    except Exception as exc:  # noqa: BLE001  # a metric that fails is recorded, the grade still counts
        errors.append(f"process metrics failed ({type(exc).__name__}): {str(exc)[:200]}")
        return None


def _is_infra(exc: BaseException) -> bool:
    """A failure of the machinery (docker, a file that cannot be written or read, a subprocess), not of a cell's
    input: a refused input (PrepError, an unreadable kept result, an egress the run cannot have) stays exit 1."""
    return isinstance(exc, (DockerError, OSError, subprocess.SubprocessError))


def _refuse_a_crash_before_the_trace(opts: AgentOptions, raw: str, transcript: Transcript, result: ContainerResult,
                                     started: bool, charged_usd: float) -> None:
    """Raise :class:`CellCrash` when the harness exited nonzero before its first trace line: a crash of the
    machinery, not a verdict on the cell."""
    traced = started or bool(transcript.start_record) or (opts.profile.trace == "text" and bool(raw.strip()))
    no_trace = not traced and not transcript.is_error and not transcript.errors  # nothing the harness wrote
    if no_trace and result.returncode != 0 and not result.timed_out:
        raise CellCrash(f"the harness exited {result.returncode} before its first trace line", charged_usd)


class CellCrash(Exception):
    """A cell whose agent ran but whose ``result.json`` could not be written, or whose harness exited nonzero before
    any trace line (no result is written, so the next run runs the cell again; a ``--force`` rerun's keeps the one it
    would replace): its cost still counts."""

    def __init__(self, message: str, charged_usd: float):
        super().__init__(message)
        self.charged_usd = charged_usd


def _own_dir(path: Path) -> None:
    mode = os.lstat(path).st_mode
    if stat.S_ISDIR(mode) and mode & stat.S_IRWXU != stat.S_IRWXU:
        os.chmod(path, stat.S_IMODE(mode) | stat.S_IRWXU)


def _log_cell(log, name: str, rec: dict[str, Any]) -> None:
    g, a = rec["grade"], rec["agent"]
    verdict = ("GRADER FAILURE" if g["status"] == "grader_failure"
               else f"score {g['score']}" if g["score_only"] else "pass" if g["success"] else "fail")
    log(f"{name}: {verdict}; ${a['cost_usd'] or 0:.4f}, {a['num_turns']} turns, {a['wall_s']}s"
        + (" (agent timed out)" if a["timed_out"] else ""))


def _probe_failed(batch_dir: Path, cells: list, verdicts: dict) -> list[str]:
    """Tasks whose host probe failed and that still have an unrun cell: a finished cell keeps its result."""
    return [task_id for task_id, (_, by) in verdicts.items() if by == "host-probe"
            and any(not batch_ledger.is_done(batch_dir / cell_name(t.id, a, o.model, r))
                    for t, a, o, r in cells if t.id == task_id)]


def _clear_unsupported_markers(batch_dir: Path, cells: list, unsupported: dict) -> None:
    """This host meets the requirements of the other tasks: an old marker would hide a cell this run never reaches."""
    for t, a, o, r in cells:
        if t.id not in unsupported:
            for marker in (UNSUPPORTED_FILE, PROBE_FAILED_FILE):
                (batch_dir / cell_name(t.id, a, o.model, r) / marker).unlink(missing_ok=True)


def _verdicts(ctx: EvalContext, tasks: list[Task], host: dict[str, Any], label_host: bool) -> tuple[dict, dict]:
    """``(unmet verdicts, match reports)``: a block-mode batch has the verdicts, a labelled one the reports
    (and only the suite gaps as verdicts)."""
    gaps = ctx.base_gaps()  # a task whose base repository is missing is unsupported, as a host miss is
    suite = {t.id: (gaps[t.id], "suite") for t in tasks if t.id in gaps}
    if label_host:
        return suite, {t.id: match_report(t, host) for t in tasks}
    return {t.id: suite.get(t.id) or unmet(t, host) for t in tasks}, {}


def _run_unsupported(batch_dir: Path, name: str, cell: tuple[Task, str, AgentOptions, int], reason: str, verdict: Any,
                     host: Any, state: dict[str, Any], lock: threading.Lock, log: Callable[[str], None]) -> None:
    """Mark a cell of an unsupported task as not run, and count it."""
    try:
        counted = _unsupported_cell(batch_dir / name, cell, reason, verdict, host)
    except (UnreadableResult, OSError) as exc:
        with lock:
            state["errors"].append({"cell": name, "error": str(exc), "infra": _is_infra(exc)})
        log(f"✗ {name}: {exc}")
        return
    with lock:
        state[counted] += 1


def run_batch(ctx: EvalContext, tasks: list[Task], arms: list[str], options: list[AgentOptions], reps: int,
              batch_dir: Path, jobs: int = 1, force: bool = False, max_batch_usd: float | None = None,
              log=print, label_host: bool = False, preflight: Callable[[Task, AgentOptions], float] | None = None,
              ) -> dict[str, Any]:
    """Every (task, arm, model, rep) cell; returns counts. Cells that crash are reported, not raised.

    The host is probed once, before any cell (``_eval/host.json``); a cell of a task whose ``host``
    requirements it does not meet is marked unsupported instead of run. One that already has a
    ``result.json`` (from a host that met them) keeps it, even with ``force``; one that cannot be read is
    that cell's error.

    ``label_host`` runs every cell whatever the host: a cell of a task whose requirements it misses runs and
    records its :func:`.host.match_report` (``host_match`` in ``meta.json`` and ``result.json``) instead.
    ``preflight`` (the sign-in check) runs once, in the first cell left to run, and its charge counts."""
    validate_tasks(tasks)
    cells = [(t, a, o, r) for t in tasks for a in arms for o in options for r in range(1, reps + 1)]
    _refuse_shared_cells(cells)
    execution_of = _plan_execution(cells, ctx.manifest.probes)
    settle_replaced(batch_dir, execution_of, log)  # what a killed --force run left aside, before any cell is read
    check_batch_executions(batch_dir, options, {cell_name(t.id, a, o.model, r) for t, a, o, r in cells} if force else None,
                           manifest_probes=ctx.manifest.probes)
    host = probe_host(ctx, batch_dir / "_eval")
    _write_json(batch_dir / "_eval" / "host.json", host)
    verdicts, matches = _verdicts(ctx, tasks, host, label_host)
    unsupported = {task_id: why for task_id, (why, _) in verdicts.items() if why}
    if force and unsupported:  # --force keeps their finished cells, so those must match this run too
        check_batch_executions(batch_dir, options, {cell_name(t.id, a, o.model, r) for t, a, o, r in cells
                                                    if t.id not in unsupported}, manifest_probes=ctx.manifest.probes)
    batch_ledger.record_plan(batch_dir, [cell_name(t.id, a, o.model, r) for t, a, o, r in cells])
    probe_failed = _probe_failed(batch_dir, cells, verdicts)
    for task_id, why in unsupported.items():
        log(f"{task_id}: UNSUPPORTED, its cells are not run: {why}")
    log_labelled(matches, log)
    _clear_unsupported_markers(batch_dir, cells, unsupported)
    lock = threading.Lock()
    # The cap counts what earlier invocations of this batch spent (under the batch lock the caller holds), and
    # what cells in flight may still spend: each reserves its harness budget until its charge is known.
    state: dict[str, Any] = {"spent": _read_batch_spend(batch_dir, max_batch_usd is not None), "reserved": 0.0,
                             "ran": 0, "skipped": 0, "errors": [], "budget_stopped": 0, "unsupported": 0,
                             "this_run": 0.0}
    spent_out = max_batch_usd is not None and state["spent"] >= max_batch_usd
    _settle(state, lock, batch_dir, 0.0, batch_ledger.preflight_charge(preflight, cells, unsupported, batch_dir, force, spent_out), None)

    def one(cell: tuple[Task, str, AgentOptions, int]) -> None:
        task, arm, opts, rep = cell
        name = cell_name(task.id, arm, opts.model, rep)
        _drop_if_halted(name)
        if task.id in unsupported:
            _run_unsupported(batch_dir, name, cell, unsupported[task.id], verdicts[task.id][1], host, state, lock, log)
            return
        # the harness's cap on this cell (task.json's, else --max-usd-per-cell)
        reserved = _reserve(state, lock, max_batch_usd, batch_dir / name,
                            task_caps(task, opts)["budget_usd"], force)
        if reserved is None:
            return
        charged, rec = 0.0, None
        try:
            with kept_until_replaced(batch_dir / name, force, execution_of, log):  # no new result: the old one
                rec = run_cell(ctx, task, arm, rep, batch_dir, opts, force=force, host=host, match=matches.get(task.id))
        except BatchInterrupted as exc:  # dropped, with nothing recorded: only the charge of an agent that ran
            charged = exc.charged_usd
            raise
        except CellCrash as exc:
            charged = exc.charged_usd
            with lock:
                state["errors"].append({"cell": name, "error": str(exc), "infra": True})
            log(f"✗ {name}: {exc}")
        except (PrepError, ContainerError, OSError, subprocess.SubprocessError) as exc:
            with lock:
                state["errors"].append({"cell": name, "error": str(exc), "infra": _is_infra(exc)})
            log(f"✗ {name}: {exc}")
        finally:  # the charge is counted and saved even when the cell's result.json was not written (CellCrash)
            _settle(state, lock, batch_dir, reserved, charged, rec)
        if rec is not None and not rec.get("skipped"):
            _log_cell(log, name, rec)

    _run_cells(cells, one, jobs)
    return {"cells": len(cells), "ran": state["ran"], "skipped": state["skipped"],
            "errors": state["errors"], "budget_stopped": state["budget_stopped"],
            "unsupported": state["unsupported"], "unsupported_tasks": unsupported, "probe_failed": probe_failed,
            "spent_usd": round(state["this_run"], 6), "batch_spent_usd": round(state["spent"], 6)}


KILL_RETRY_S = 2.0


def _plan_execution(cells: list[tuple[Task, str, AgentOptions, int]],
                    probes: dict[str, tuple[str, ...]] | None) -> Callable[[str], str | None]:
    """The execution id this run gives a cell of its plan, by name; None for a cell outside it."""
    plan = {cell_name(t.id, a, o.model, r): (a, o) for t, a, o, r in cells}
    return lambda name: execution_record(plan[name][1], plan[name][0], manifest_probes=probes)["id"] if name in plan else None


def _drop_if_halted(name: str) -> None:
    """Ctrl-C set the halt: the cell is dropped with nothing reserved, prepared or recorded, so a resume runs it."""
    if halted():
        raise BatchInterrupted(f"the batch was interrupted: cell {name} is not started after Ctrl-C")


def _run_cells(cells: list[Any], one: Callable[[Any], None], jobs: int) -> None:
    """Run every cell in worker threads. A Ctrl-C reaches this main thread only: see _stop_on_interrupt."""
    pool = ThreadPoolExecutor(max(1, jobs))
    futures: list[Future[None]] = []  # filled as cells are submitted: an interrupt may land in the middle
    try:
        for cell in cells:
            futures.append(pool.submit(one, cell))
        for future in futures:  # a worker's exception is raised here, as pool.map raised it
            future.result()
    except KeyboardInterrupt:
        _stop_on_interrupt(pool)
        raise
    except BaseException:  # a worker's error: as pool.map did, the cells not started are cancelled
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        pool.shutdown(wait=True)


def _stop_on_interrupt(pool: ThreadPoolExecutor) -> None:
    """Ctrl-C reached the main thread, not the cells in worker threads. Set the halt and kill the agent containers
    the running cells started, by name, then cancel the cells not started, and kill again until every worker
    returns: a container started between two kills is caught by the next one. A grading container is not killed: its
    cell is past its agent, so the wait includes its grade (contract §9). The halt stays until then, so a cell that
    starts drops with nothing recorded and one that asks for an agent container gets an error. The signal waits for
    the main thread to run its handler, and a cell that starts in that window is not stopped before the halt.
    Waiting is on the pool, not on the futures: a cell submitted just before the interrupt has no future yet. A
    further Ctrl-C does not stop the kills."""
    idle = threading.Event()

    def drain() -> None:
        pool.shutdown(wait=True)
        idle.set()

    started = False
    try:
        while not idle.is_set():
            try:
                halt_and_kill_started()
                if not started:  # the cancel and the drain are retried too: a Ctrl-C can land on either
                    pool.shutdown(wait=False, cancel_futures=True)
                    threading.Thread(target=drain, daemon=True).start()
                    started = True
                idle.wait(KILL_RETRY_S)
            except KeyboardInterrupt:
                continue
    finally:
        clear_halt()


def _settle(state: dict[str, Any], lock: threading.Lock, batch_dir: Path, reserved: float, charged: float,
            rec: dict[str, Any] | None) -> None:
    """Release the cell's reservation and count what it charged, and whether it ran or was skipped. A spend file
    that cannot be written is recorded as an error: this run's count stays right, a resume would miss the charge."""
    with lock:
        state["reserved"] -= reserved
        if rec is not None and not rec.get("skipped"):
            charged = rec["agent"].get("charged_usd", rec["agent"]["cost_usd"]) or 0.0
            state["ran"] += 1
        elif rec is not None:
            state["skipped"] += 1
        if charged:
            state["spent"] += charged
            state["this_run"] += charged
            try:
                _write_batch_spend(batch_dir, state["spent"])
            except OSError as exc:
                state["errors"].append({"cell": SPEND_FILE, "error": str(exc), "infra": True})


def _refuse_shared_cells(cells: list[tuple[Task, str, AgentOptions, int]]) -> None:
    """Refuse a plan naming one cell directory twice, or two names one case-insensitive volume maps to one
    directory: with --concurrency 2 both would run in it and mix their files (or one would delete the other's)."""
    names = Counter(cell_name(t.id, a, o.model, r) for t, a, o, r in cells)
    problems = [f"cell {name} is planned {names[name]} times" for name in sorted(names) if names[name] > 1]
    by_fold: dict[str, list[str]] = {}
    for name in names:
        by_fold.setdefault(name.casefold(), []).append(name)
    problems += [f"cells {' and '.join(sorted(group))} are one directory on a case-insensitive volume"
                 for group in by_fold.values() if len(group) > 1]
    if problems:
        raise ValueError("; ".join(problems) + " (a repeated --task or --model, two --model strings with one name "
                         "on disk, or names that differ only in case); give each once")


UNSUPPORTED_FILE = "unsupported.json"
PROBE_FAILED_FILE = "probe_failed.json"  # not run because the host probe failed: no verdict, the cell is kept
KEPT_HINT = ("this host cannot run the task, so --force keeps the file; remove it, and the cell runs on a host "
             "that meets the task's requirements")


def _unsupported_cell(rd: Path, cell: tuple[Task, str, AgentOptions, int], why: str, by: str | None,
                      host: dict[str, Any]) -> str:
    """The count of a cell of a task this host cannot run: ``skipped`` when it keeps a finished result, else
    ``unsupported``. A kept ``result.json`` that cannot be read raises, the file left as it is."""
    if batch_ledger.is_done(rd):
        finished_result(rd / "result.json", KEPT_HINT)
        return "skipped"
    if by == "host-probe":  # no verdict: an earlier run's files stay, but for unsupported.json
        _note_probe_failed(rd, cell, why)
    else:
        _mark_unsupported(rd, cell, why, host)
    return "unsupported"


def _note_probe_failed(rd: Path, cell: tuple[Task, str, AgentOptions, int], reason: str) -> None:
    """Add ``probe_failed.json`` to the cell's directory, so ``repo report`` does not count it missing. An
    ``unsupported.json`` an earlier probe left goes: this run could not tell, and a cell has one state."""
    task, arm, opts, rep = cell
    (rd / UNSUPPORTED_FILE).unlink(missing_ok=True)
    _write_json(rd / PROBE_FAILED_FILE, {"task": task.id, "family": task.family, "arm": arm, "model": opts.model,
                                         "rep": rep, "harness": opts.profile.name, "reason": reason})


def _mark_unsupported(rd: Path, cell: tuple[Task, str, AgentOptions, int], reason: str,
                      host: dict[str, Any]) -> None:
    """Leave only ``unsupported.json`` in the cell's directory: what an earlier, unfinished run left goes."""
    task, arm, opts, rep = cell
    if rd.exists():
        remove_tree(rd)
    rd.mkdir(parents=True)
    _write_json(rd / UNSUPPORTED_FILE, {"task": task.id, "family": task.family, "arm": arm, "model": opts.model,
                                        "rep": rep, "harness": opts.profile.name, "reason": reason, "host": host})


class BatchBusy(ContainerError):
    """Another ``repo run`` holds the batch directory."""


@contextlib.contextmanager
def batch_lock(batch_dir: Path) -> Iterator[None]:
    """Hold ``<batch>/_eval/lock`` for one invocation: a second one on a live batch would replace its
    cells' run directories while their agents run, and grade them."""
    path = batch_dir / "_eval" / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8", errors="replace") as f:
        try:
            _lock_file(f)
        except OSError as exc:
            raise BatchBusy(f"batch {batch_dir} is in use by another `repo run`; wait for it, or give "
                            "`repo run` another --name") from exc
        yield


def _lock_file(f: Any) -> None:
    if sys.platform == "win32":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def harness_version(ctx: EvalContext, opts: AgentOptions, work: Path) -> str:
    """Run the profile's ``version_cmd`` in the image with the mounted harness: it must start there."""
    work.mkdir(parents=True, exist_ok=True)
    bin_in = f"{HARNESS_DIR}/{opts.harness_bin.name}"
    spec = ContainerSpec(image=ctx.image, argv=opts.profile.version_argv(bin_in), workdir="/",
                         mounts=harness_mounts(opts),
                         # HOME is the probe container's own /tmp, never a host path.
                         env={"HOME": "/tmp"}, network="none",  # nosec B108
                         name=container_name("version", "probe"))
    result = ctx.runner.run(spec, stdout=work / "version.out", stderr=work / "version.err", timeout_s=120)
    text = (work / "version.out").read_text(encoding="utf-8", errors="replace").strip()
    if not result.ok:
        err = (work / "version.err").read_text(encoding="utf-8", errors="replace").strip()
        raise ContainerError(f"{opts.harness_bin} does not run in {ctx.image}: exit {result.returncode}: "
                             f"{(err or text)[-300:]}")
    match = re.search(r"\d+\.\d+\.\d+", text)
    return match.group(0) if match else (text.splitlines()[0] if text else "unknown")


def harness_mounts(opts: AgentOptions) -> list[Mount]:
    """The harness executable and its ``bin_companions``, read-only, side by side under /eval/harness."""
    real = opts.harness_bin.resolve()
    mounts = [Mount(real, f"{HARNESS_DIR}/{opts.harness_bin.name}", read_only=True)]
    for name in opts.profile.bin_companions:
        companion = real.parent / name
        if not companion.is_file():
            raise ContainerError(f"{opts.profile.name} needs {name} beside its executable: missing {companion}; "
                                 "pass the --bin of a complete install")
        mounts.append(Mount(companion, f"{HARNESS_DIR}/{name}", read_only=True))
    return mounts


def container_name(cell: str, kind: str) -> str:
    return f"{DEFAULT_NAME_PREFIX}-{slug(cell)[:90]}-{kind}-{uuid.uuid4().hex[:8]}"
