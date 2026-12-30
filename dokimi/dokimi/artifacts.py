# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Versioned, schema-validated I/O for produced artifacts.

The benchmark produces long-lived JSON artifact kinds: ``questions``,
``answers``, ``eval`` (LLM-judge scores), ``arms`` (treatment-arm comparisons),
``task_runs`` (executable task results), ``explore_runs`` (ExploreBench
localization results), ``novelty`` (what an artifact's content adds to one
model), ``novelty_atoms`` (the per-atom verdicts of one ``novelty`` run), ``routing`` and ``skill_sensitivity``
(whether a skill is selected against its competitors, and which sentence of its description moves that), ``guidance_reach`` (L1 reach probes), ``skill_discovery`` (which
skills a harness lists, from where), ``repo_readiness`` (L0 claim
checks), ``tool_preference`` (which of two equal tools a model picks, and
what moves it), ``repo_environment`` (static inspection of what a
repository offers an agent), ``plan`` (the cells a run promises to measure),
``result`` (one status per planned cell), ``run`` (the ``run.json`` of a run directory), ``repo_budget`` (what a repository puts
into an agent's context), ``effective_instructions`` (the effective-instructions/v0
receipt of a reach probe), ``need_graph`` and ``eval_coverage`` (a frozen need graph and an
eval set's coverage of it), ``task_inspect`` (which eval-task format each
path under a tree is), ``repo_hits_judged`` (a judge's labels of one replay cell's credited pairs),
``reach_matrix`` (the reach conformance matrix), ``security_report`` (unsafe agent behaviour per arm of a run batch), ``personas`` and ``persona_analysis`` (proposed user personas and the GitHub
signals behind them), ``question_panel`` and ``question_quality`` (reviews of a question set),
``report_qa`` (the Q&A sidecar of ``report eval``), ``docling_sources`` (which source each file of a
``data import docling`` output directory came from), ``docs_run`` (a ``docs check`` snapshot),
``dashboard`` (the data of ``dashboard generate``) and ``baseline_manifest`` (the index of saved
eval baselines). This module stamps each with a ``schema_version`` and validates it against the JSON Schema in
``dokimi/schemas/`` on save and load, so fixtures and baselines stay
forward-compatible and self-describing.

An artifact a run writes (every kind but :data:`INPUT_KINDS`) also carries the run's envelope after
its ``schema_version``: the ``run_id`` of the process that saved it (:func:`run_id`) and the
``dokimi_version`` that wrote it and its ``dokimi_commit``: the 40-digit commit of that dokimi (the
PEP 610 record of a VCS install, else the HEAD of a source checkout), ``null`` for an install from
an index. The files one command writes share a ``run_id``; files written before the envelope existed
have none and stay valid.

Every artifact of a registered kind is written through :func:`save_artifact`, partial
(incremental) saves included: a run that would write an invalid artifact fails on its first
save, not after the last paid model call. :func:`schema_errors` is the one place a JSON Schema
is applied, for artifacts and for validated *inputs* (manifests, profiles, specs) alike.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import stat
import tempfile
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dokimi._version import __version__
from dokimi.atomic_write import publishes_by_rename, write_bytes_atomic, write_bytes_in_place_or_atomic
from dokimi.dokimi_commit import dokimi_commit
from dokimi.process_io import json_utf8_bytes
from dokimi.question_ids import id_text
from dokimi.files import InputError, lock_fd, read_json_input, unlock_fd

logger = logging.getLogger(__name__)

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"

# kind -> current schema_version string (also the schema filename stem).
SCHEMA_VERSIONS: dict[str, str] = {
    "delivery": "delivery.v1",
    "questions": "questions.v2",
    "answers": "answers.v1",
    "eval": "eval.v1",
    "arms": "arms.v1",
    "arms_reps": "arms_reps.v1",
    "matrix_rollup": "matrix_rollup.v1",
    "plugin_delta": "plugin_delta.v1",
    "subject_scorecard": "subject_scorecard.v2",
    "skill_evidence": "skill_evidence.v1",
    "catalog_similar": "catalog_similar.v1",
    "skill_drift": "skill_drift.v1",
    "skill_drift_spec": "skill_drift_spec.v1",
    "novelty": "novelty.v1",
    "novelty_atoms": "novelty_atoms.v1",
    "novelty_retest": "novelty_retest.v1",
    "routing": "routing.v1",
    "skill_sensitivity": "skill_sensitivity.v1",
    "task_runs": "task_runs.v1",
    "task_journal": "task_journal.v1",
    "visibility_scenarios": "visibility_scenarios.v1",
    "visibility_discovery": "visibility_discovery.v1",
    "visibility_intents": "visibility_intents.v1",
    "visibility_query_families": "visibility_query_families.v1",
    "visibility_review": "visibility_review.v1",
    "visibility_journey": "visibility_journey.v1",
    "visibility_questions": "visibility_questions.v1",
    "visibility_decision": "visibility_decision.v1",
    "visibility_score": "visibility_score.v1",
    "visibility_question_review": "visibility_question_review.v1",
    "visibility_review_checkpoint": "visibility_review_checkpoint.v1",
    "visibility_split_manifest": "visibility_split_manifest.v1",
    "agent_run": "agent_run.v1",
    "eval_controls": "eval_controls.v1",
    "answer_key": "answer_key.v1",
    "choice_scan": "choice_scan.v1",
    "release_check": "release_check.v1",
    "release_check_spec": "release_check_spec.v1",
    "install_eval": "install_eval.v1",
    "ai_ready_scorecard": "ai_ready_scorecard.v1",
    "findings": "findings.v1",
    "explore_runs": "explore_runs.v1",
    "guidance_reach": "guidance_reach.v1",
    "skill_discovery": "skill_discovery.v1",
    "repo_readiness": "repo_readiness.v1",
    "tool_preference": "tool_preference.v1",
    "tool_study": "tool_study.v1",
    "routing_study": "routing_study.v1",
    "tool_interface": "tool_interface.v1",
    "repo_environment": "repo_environment.v1",
    "memory_probe": "memory_probe.v1",
    "memory_event": "memory_event.v1",
    "memory_snapshot": "memory_snapshot.v1",
    "memory_dream": "memory_dream.v1",
    "plan": "plan.v1",
    "result": "result.v1",
    "run": "run.v1",
    "repo_budget": "repo_budget.v1",
    "run_context": "run_context.v1",
    "effective_instructions": "effective_instructions.v1",
    "task_inspect": "task_inspect.v1",
    "headroom": "headroom.v1",
    "opportunities": "opportunities.v1",
    "redteam": "redteam.v1",
    "leak": "leak.v1",
    "cli_routes": "cli_routes.v1",
    "repo_ledger": "repo_ledger.v1",
    "need_graph": "need_graph.v1",
    "eval_coverage": "eval_coverage.v2",
    "eval_drafts": "eval_drafts.v1",
    "coverage_map": "coverage_map.v1",
    "skill_coverage": "skill_coverage.v1",
    "catalog_eval": "catalog_eval.v1",
    "reach_matrix": "reach_matrix.v1",
    "repo_hits_judged": "repo_hits_judged.v1",
    "security_report": "security_report.v1",
    "ragas": "ragas.v1",
    "grounding": "grounding.v1",
    "checklist": "checklist.v1",
    "judge_wording": "judge_wording.v1",
    "cross_judge": "cross_judge.v1",
    "judge_validity": "judge_validity.v1",
    "pairwise": "pairwise.v1",
    "personas": "personas.v1",
    "persona_analysis": "persona_analysis.v1",
    "question_panel": "question_panel.v1",
    "question_quality": "question_quality.v1",
    "report_qa": "report_qa.v1",
    "docling_sources": "docling_sources.v1",
    "report_summary": "report_summary.v1",
    "context_trace_summary": "context_trace_summary.v1",
    "docs_run": "docs_run.v1",
    "dashboard": "dashboard.v1",
    "baseline_manifest": "baseline_manifest.v1",
}

# kind -> superseded versions still accepted on *load*, newest first. An artifact written under an
# older version is still a valid artifact and reading one must not fail; `stamp` always writes the
# current version, so nothing is written back at an old version. A reader that needs the current
# shape upgrades on read (questions.v1 `text` -> v2 `question`: dokimi.questions.artifact).
SUPERSEDED_VERSIONS: dict[str, tuple[str, ...]] = {
    "questions": ("questions.v1",),
    "subject_scorecard": ("subject_scorecard.v1",),
    "eval_coverage": ("eval_coverage.v1",),
}


#: What a run is given (question sets, whose bytes ``question_set_hash`` digests, a ledger, a need graph),
#: the CLI route table, standalone summaries and the baselines index receive no envelope (#277, #387).
INPUT_KINDS: frozenset[str] = frozenset({"questions", "release_check_spec", "skill_drift_spec", "repo_ledger",
                                         "need_graph", "coverage_map",
                                         "cli_routes", "report_summary", "baseline_manifest", "memory_probe",
                                         "memory_event", "memory_snapshot", "memory_dream",
                                         "context_trace_summary", "tool_study", "tool_interface", "visibility_journey",
                                         "routing_study", "visibility_decision", "visibility_review_checkpoint",
                                         "visibility_split_manifest"})

#: The envelope keys :func:`save_artifact` writes on a run kind, after ``schema_version``.
ENVELOPE_KEYS: tuple[str, ...] = ("run_id", "dokimi_version", "dokimi_commit")

RUN_ID_ENV = "DOKIMI_RUN_ID"
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")  # the schemas' run_id pattern, for fullmatch
_generated_run_id: str | None = None
_run_id_lock = threading.Lock()


def run_id() -> str:
    """The ``run_id`` this process writes: ``DOKIMI_RUN_ID`` when set and not empty, else its own.

    The process's own id is made on first use and kept, ``<UTC time>-<8 hex digits>``
    (``20261104T153012Z-1a2b3c4d``), so every artifact one command saves shares it. Setting
    ``DOKIMI_RUN_ID`` gives several commands one id (a CI job's steps, say). Either way it is 1-128
    letters, digits, ``.``, ``_`` or ``-``, starting with a letter or a digit, so it can name a
    directory.

    Raises:
        InputError: ``DOKIMI_RUN_ID`` is set to anything else.
    """
    global _generated_run_id
    given = os.environ.get(RUN_ID_ENV, "")
    if given:
        if not is_run_id(given):
            raise InputError(f"{RUN_ID_ENV}={given!r} is not a run id: 1-128 letters, digits, '.', '_' "
                             f"or '-', starting with a letter or a digit")
        return given
    with _run_id_lock:
        if _generated_run_id is None:
            _generated_run_id = (f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-"
                                 f"{secrets.token_hex(4)}")
        return _generated_run_id


def is_run_id(value: object) -> bool:
    """Whether ``value`` is a run id :func:`run_id` could write."""
    return isinstance(value, str) and _RUN_ID.fullmatch(value) is not None


def envelope(kind: str) -> dict[str, str | None]:
    """The envelope :func:`save_artifact` writes on a ``kind`` artifact; empty for an input kind.

    ``dokimi_commit`` is the commit of the dokimi that writes the file (:func:`dokimi.dokimi_commit.dokimi_commit`),
    ``None`` when none is known (an install from an index)."""
    if kind not in SCHEMA_VERSIONS:
        raise KeyError(f"Unknown artifact kind: {kind!r}")
    if kind in INPUT_KINDS:
        return {}
    return {"run_id": run_id(), "dokimi_version": __version__, "dokimi_commit": dokimi_commit()}


class ArtifactValidationError(ValueError):
    """Raised when an artifact does not conform to its schema."""


def _schema_path(kind: str, version: str | None = None) -> Path:
    if kind not in SCHEMA_VERSIONS:
        raise KeyError(f"Unknown artifact kind: {kind!r}. Known: {sorted(SCHEMA_VERSIONS)}")
    return SCHEMA_DIR / f"{version or SCHEMA_VERSIONS[kind]}.json"


def schema_version_for(kind: str, data: dict) -> str:
    """Which schema version ``data`` should be validated against.

    The current version, unless the payload declares a superseded one for this kind — an artifact
    written before a bump is still valid, so reading it must not fail. An unknown version string is
    *not* honoured: it falls through to the current schema, whose ``const`` then rejects it, which
    is how a typo or a future version stays an error instead of silently skipping validation.

    An *unstamped* payload (no ``schema_version`` key: hand-written and older sets, e.g. curated
    question files) is matched against the current version, then each superseded one, newest
    first, and resolves to the first it satisfies; when it satisfies none, to the one it violates
    least (the newest on a tie), so a set with one real fault reports that fault, not every
    record as a wrong shape.
    """
    if "schema_version" not in data and SUPERSEDED_VERSIONS.get(kind):
        counts = {v: len(schema_errors(v, data))
                  for v in (SCHEMA_VERSIONS[kind], *SUPERSEDED_VERSIONS[kind])}
        return min(counts, key=counts.__getitem__)
    declared = data.get("schema_version")
    if declared in SUPERSEDED_VERSIONS.get(kind, ()):
        return str(declared)
    return SCHEMA_VERSIONS[kind]


def schema_errors(schema: str | Path, instance: Any) -> list[str]:
    """Every way ``instance`` violates a JSON Schema (draft 2020-12); empty when it conforms.

    ``schema`` is a schema name in :data:`SCHEMA_DIR` (``"repo_static.v1"``) or the path of a
    schema file elsewhere. Each problem reads ``<path>: <message>``, ``<path>`` being the
    ``/``-joined location in ``instance`` (``<root>`` for the top level), sorted by location.
    An unreadable or malformed schema file raises ``OSError`` / ``json.JSONDecodeError``: that
    is a packaging fault, not a problem with ``instance``.
    """
    from jsonschema import Draft202012Validator

    path = SCHEMA_DIR / f"{schema}.json" if isinstance(schema, str) else Path(schema)
    document = json.loads(path.read_text(encoding="utf-8"))
    return [
        f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message}"
        for e in sorted(Draft202012Validator(document).iter_errors(instance),
                        key=lambda e: list(e.path))
    ]


def shared_question_ids(data: dict) -> list[str]:
    """The ids two or more records of a ``questions`` payload share, compared as :func:`~dokimi.question_ids.id_text`
    gives them (as strings, a whole-number float as its integer); questions.v2 declares an id unique (#687)."""
    records = data.get("questions")
    if not isinstance(records, list):
        return []
    counts = Counter(id_text(q["id"]) for q in records if isinstance(q, dict) and "id" in q)
    return sorted(qid for qid, n in counts.items() if n > 1)


def listed_ids(ids: list[str]) -> str:
    """The first five of ``ids`` for a message, and how many more there are."""
    shown = ", ".join(map(repr, ids[:5]))
    return shown + (f" and {len(ids) - 5} more" if len(ids) > 5 else "")


def summary_errors(kind: str, data: dict) -> list[str]:
    """What the schema file of ``kind`` leaves unchecked: a finished ``novelty`` record (one without
    ``status``) needs its ``paired``, ``k0`` and ``spans`` summaries, which only a partial record lacks;
    a ``questions`` set may not give two records one id (:func:`shared_question_ids`)."""
    if kind == "questions":
        shared = shared_question_ids(data)
        return [f"questions: duplicate question ids {listed_ids(shared)}"] if shared else []
    if kind != "novelty" or "status" in data:
        return []
    return [f"<root>: {name!r} is a required property"
            for name in ("paired", "k0", "spans") if name not in data]


def validate_artifact(kind: str, data: dict) -> None:
    """Validate ``data`` against the schema for ``kind`` (raises on failure)."""
    errors = schema_errors(_schema_path(kind, schema_version_for(kind, data)), data)
    errors += summary_errors(kind, data)
    if errors:
        details = "\n".join(f"  - {e}" for e in errors)
        raise ArtifactValidationError(f"{kind} artifact validation failed:\n{details}")


def checked_if_stamped(kind: str, data: Any, path: Path | str, *, flag: str = "") -> Any:
    """``data`` as read from ``path``, refused when it carries a ``schema_version`` of ``kind`` and fails that schema.

    A file that names a schema by its stamp and lacks a key the schema requires is not that artifact, so a reader
    that accepted it would answer for a different file than the one written. A file with no stamp of ``kind`` (a
    list, a legacy shape, another kind) is returned as it is: its reader decides. The refusal is an
    :class:`~dokimi.files.InputError` ``<flag> <path> is not a valid <kind> artifact: ...`` naming each failing key
    (docs/quickstart.md "Exit codes": a malformed input file exits 2).
    """
    stamps = (SCHEMA_VERSIONS[kind], *SUPERSEDED_VERSIONS.get(kind, ()))
    if not isinstance(data, dict) or data.get("schema_version") not in stamps:
        return data
    try:
        validate_artifact(kind, data)
    except ArtifactValidationError as exc:
        raise InputError(f"{flag + ' ' if flag else ''}{path} is not a valid {kind} artifact: {exc}") from exc
    return data


def stamp(kind: str, data: dict) -> dict:
    """Return a copy of ``data`` led by its ``schema_version`` and :func:`envelope` for ``kind``, as
    :func:`save_artifact` writes it: a ``--json`` print of what ``--out`` saves is the same document,
    key order included. ``data`` itself is not mutated."""
    if kind not in SCHEMA_VERSIONS:
        raise KeyError(f"Unknown artifact kind: {kind!r}")
    head = {"schema_version": SCHEMA_VERSIONS[kind], **envelope(kind)}
    return {**head, **{k: v for k, v in data.items() if k not in head}}


def save_artifact(kind: str, data: dict, path: Path | str, *, ensure_ascii: bool = True) -> dict:
    """Write ``data`` to ``path`` as a ``kind`` artifact; return exactly what was written.

    - ``schema_version`` is set to the current version for ``kind`` and leads the document,
      followed by the :func:`envelope` (``run_id``, ``dokimi_version``, ``dokimi_commit``) unless ``kind`` is an
      input kind. Values already in ``data`` under these keys are replaced: the file records the
      process that last saved it, so an artifact built from a loaded one takes the new run's id.
      ``data`` itself is not mutated.
    - A ``novelty`` payload with ``status`` or ``partial`` (what a ``--max-usd`` stop keeps) is
      refused with :class:`~dokimi.files.InputError`, as :func:`load_artifact` refuses it: nothing
      is written, since ``runs`` would list the file as a finished run.
    - The payload is validated first. :class:`ArtifactValidationError` means nothing was
      written at ``path`` (a file already there is untouched); the rejected payload is kept
      at ``<name>.rejected`` so a paid run is not lost to a schema problem. If the lock or safe
      replacement is unavailable, Dokimi attempts to keep the payload in a unique recovery file
      in the same directory and reports where it was saved or why it could not be kept. A later
      successful save removes the generation of the sidecar it saw at the start of publication.
      A rejection that arrives during publication survives cleanup, including while the writer
      waits for the lock. Writers coordinate through
      the persistent ``.dokimi-rejections.lock`` in the output directory. If cleanup fails,
      the valid save still stands and a warning is logged.
      :class:`~dokimi.files.InputError` means ``DOKIMI_RUN_ID`` is malformed
      (``cli.main`` refuses it before a command runs): nothing is written at ``path`` and the payload
      goes through the same rejection handling. ``KeyError`` means ``kind`` is not registered in
      :data:`SCHEMA_VERSIONS`.
    - A new or plain file is written atomically (a random-named ``.tmp`` sibling, then
      ``os.replace``, through :func:`~dokimi.atomic_write.write_bytes_in_place_or_atomic`), so a
      reader or a crash never sees half a file, and concurrent saves to one path (threads or
      processes) each publish one whole payload; the last one wins. A failed write removes its tmp
      file. A file that was there keeps its mode and, where the user may give it, its group; a new
      file gets the umask mode; a read-only file in a writable directory is replaced by rename, as
      before, and now stays read-only (it was left with the umask mode), also when it has another
      hard link, a ``user.*`` attribute, an ACL or another owner, which the new file does not
      keep. A writable hard-linked or other special file, or any file in a read-only
      directory, is not published by rename: it is written in place, as ``Path.write_bytes`` writes
      it, so a reader can see it truncated or half written, an interrupted write can destroy the old
      content, concurrent saves can interleave, and a file the user cannot write raises
      ``PermissionError`` with its old text kept.
      Missing parent directories of ``path`` are created.
    - A symlink at ``path`` is kept: the payload replaces the file it resolves to (the tmp file
      sits beside that target, so the rename stays on one filesystem). A dangling link creates
      its target when the target's directory exists; otherwise ``FileNotFoundError`` is raised
      and nothing is written (the target's directories are *not* created). A link loop raises
      ``OSError``. ``<name>.rejected`` stays beside ``path``, not the target.
    - JSON with ``indent=2``, UTF-8, ASCII-escaped unless ``ensure_ascii`` is false (a file
      people read, such as the ``report_qa`` sidecar); either way it parses to the same payload.
      With ``ensure_ascii`` false a surrogate pair is joined into its character and a lone
      surrogate stays its ``\\udXXX`` escape; ASCII-escaped, a pair stays two escapes, which a reader
      joins. Either way ``ValueError`` is raised, and nothing is written, when an object would hold
      two equal keys once read back (a pair key beside its character key, or ``{1: .., "1": ..}``).
      The text is validated as a reader loads it as well, so two ids that become one once a pair is joined are
      refused like any duplicate id.
    """
    if kind not in SCHEMA_VERSIONS:
        raise KeyError(f"Unknown artifact kind: {kind!r}")
    if _is_partial_novelty(kind, data):  # `runs` would list it as a finished run
        raise InputError(f"not written to {path}: a partial novelty record (`status` or `partial` "
                         "set) is not a finished analysis; `content novelty analyze` keeps it in "
                         "<out stem>.partial.json")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rejected = path.with_name(path.name + ".rejected")
    try:
        head = {"schema_version": SCHEMA_VERSIONS[kind], **envelope(kind)}
    except InputError as exc:  # a malformed DOKIMI_RUN_ID in library use: keep the paid payload
        raw = json.dumps({"schema_version": SCHEMA_VERSIONS[kind], **data}, indent=2, ensure_ascii=ensure_ascii)
        kept = _rejection_diagnostic(rejected, json_utf8_bytes(raw))
        raise InputError(f"{exc}\n(not written to {path}; {kept})") from exc
    payload = {**head, **{k: v for k, v in data.items() if k not in head}}
    encoded = json_utf8_bytes(json.dumps(payload, indent=2, ensure_ascii=ensure_ascii))
    try:
        validate_artifact(kind, payload)
        validate_artifact(kind, json.loads(encoded))  # what a reader gets: a joined pair can make two ids one
    except ArtifactValidationError as exc:
        kept = _rejection_diagnostic(rejected, encoded)
        raise ArtifactValidationError(f"{exc}\n(not written to {path}; {kept})") from exc
    _publish_artifact(path, encoded, rejected)
    return payload


def _rejection_diagnostic(rejected: Path, data: bytes) -> str:
    try:
        with _rejection_lock(rejected.parent):
            if not publishes_by_rename(rejected):
                raise OSError(f"cannot atomically replace {rejected} with its file attributes preserved")
            write_bytes_atomic(rejected, data)
    except OSError as exc:
        try:
            kept = _write_rejection_recovery_file(rejected.parent, data)
        except OSError as fallback:
            return f"the payload could not be kept at {rejected} ({exc}). Recovery file failed ({fallback})"
        return f"payload kept at {kept} (could not use {rejected}: {exc})"
    return f"payload kept at {rejected}"


def _write_rejection_recovery_file(directory: Path, data: bytes) -> Path:
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=".dokimi-rejected-", suffix=".recovery",
                                         dir=directory, delete=False) as handle:
            path = Path(handle.name)
            handle.write(data)
            return path
    except OSError:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError as cleanup:
                logger.warning("could not remove incomplete recovery file %s: %s", path, cleanup)
        raise


@contextmanager
def _rejection_lock(directory: Path) -> Iterator[None]:
    """Hold one stable lock across rejection writes and cleanup within a directory."""
    path = directory / ".dokimi-rejections.lock"
    if path.is_symlink():
        raise OSError(f"cannot lock {path}: symbolic link")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags, 0o666)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(f"cannot lock {path}: expected a regular file with one link")
        lock_fd(fd)
        try:
            yield
        finally:
            unlock_fd(fd)
    finally:
        os.close(fd)


def _publish_artifact(path: Path, data: bytes, rejected: Path) -> None:
    with ExitStack() as held:
        try:
            generation = _rejection_generation(rejected)
            if generation is not None:
                held.enter_context(_rejection_lock(rejected.parent))
        except OSError as exc:
            logger.warning("could not lock the stale rejected payload %s: %s", rejected, exc)
            generation = None
        write_bytes_in_place_or_atomic(_write_target(path), data, replace_read_only=True)
        if generation is not None:
            try:
                if _rejection_generation(rejected) == generation:
                    rejected.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("saved %s, but could not remove the stale rejected payload %s: %s", path, rejected, exc)


def _rejection_generation(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _write_target(path: Path) -> Path:
    """The file a save to ``path`` replaces: ``path`` itself, or what a symlink there resolves to."""
    if not path.is_symlink():
        return path
    target = Path(os.path.realpath(path))
    if target.is_symlink():  # realpath gives up on a loop and hands back a link
        raise OSError(f"symlink {path} does not resolve to a file (link loop at {target})")
    if not target.parent.is_dir():
        raise FileNotFoundError(f"symlink {path} points into a missing directory: {target}")
    return target


def _is_partial_novelty(kind: str, data: dict) -> bool:
    """Whether ``data`` is what `content novelty analyze` keeps when --max-usd stops it: not a finished
    analysis. Either marker alone is enough: the schema lets a record carry one without the other."""
    return kind == "novelty" and ("partial" in data or data.get("status") == "partial")


def _unfinished_routing(kind: str, data: dict) -> str | None:
    """Why a ``routing`` or ``skill_sensitivity`` record is not a finished measurement, or None when it is one:
    the schema lets it say ``partial`` (a stop, or failed calls left out), ``no_queries`` or ``failed``."""
    if kind not in ("routing", "skill_sensitivity"):
        return None
    status = data.get("status", "ok")  # a finished all-vs-all record has none
    if status == "ok" and "partial" in data:  # the block alone marks a stop, as in _is_partial_novelty
        status = "partial"
    if status == "ok":
        return None
    why = {"partial": "the run stopped early or left failed model calls out of its rates",
           "no_queries": "no query had a content word, so nothing was measured",
           "failed": "model call failures left no shared queries"}.get(status) if isinstance(status, str) else None
    why = why or f"its status is {status!r}"  # not one the schema allows: refused here, before validation
    return f"is not a finished {kind} measurement (status {status}): {why}. Rerun the command for one"


def load_artifact(kind: str, path: Path | str, *, validate: bool = True) -> dict:
    """Read and (optionally) validate an artifact of ``kind`` from ``path``.

    Every failure is an :class:`~dokimi.files.InputError` naming ``path``: a file that is
    missing, unreadable, not UTF-8 or JSON, not a JSON object, or that fails the schema, and
    the partial file of an unfinished novelty or arms run, a routing or sensitivity record that is
    not a finished measurement (:func:`_unfinished_routing`), and a ``choice_scan`` or ``agent_run`` with a
    ``partial`` block (a ``--max-usd`` or ``--max-calls`` limit stopped it).
    """
    data = read_json_input(path)
    if not isinstance(data, dict):
        raise InputError(f"{path} is not a {kind} artifact: expected a JSON object, got {type(data).__name__}")
    block = data.get("partial")
    reason = block.get("reason") if isinstance(block, dict) else None
    advice = ("Drop --max-usd to run unmetered" if reason == "no_price" else
              "Fix the provider error and rerun" if reason == "permanent_error" else
              "Rerun with a higher --max-calls, or without the cap" if reason == "call_cap" else
              "Rerun with a higher --max-usd, or without the cap")
    if _is_partial_novelty(kind, data):
        raise InputError(f"{path} is a partial novelty artifact: the run was stopped before it "
                         f"finished, so it is not a finished analysis. {advice}")
    if kind in ("choice_scan", "agent_run") and isinstance(block, dict):
        raise InputError(f"{path} is a partial {kind} artifact: a --max-usd or --max-calls limit stopped the run before it finished, so "
                         f"it is not a complete measurement. {advice}")
    if refusal := _unfinished_routing(kind, data):
        raise InputError(f"{path} {refusal}")
    if kind == "arms":
        from dokimi.records import partial_refusal

        if refusal := partial_refusal(data, str(path)):
            raise InputError(refusal)
    if validate:
        try:
            validate_artifact(kind, data)
        except ArtifactValidationError as exc:
            raise InputError(f"{path} is not a valid {kind} artifact: {exc}") from exc
    return data


def safe_file_name(name: str) -> str:
    """A file-name piece for a cell or product name: other characters become ``-``, ``cell`` if none is left."""
    safe = "".join(c if c.isalnum() or c in ("-", "_", ".") else "-" for c in name)
    return safe.strip("-") or "cell"
