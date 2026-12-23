# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Extract knowledge atoms — checkable statements with span provenance.

An atom is the unit of *measurement*: one statement the artifact asserts, phrased as a
question with an expected answer, so it can be asked of a model with and without the
artifact in context. Everything downstream (the paired 2×2, the five categories, the
retention oracle, the shortener) is defined per atom.

Two properties are enforced here rather than hoped for:

* **Provenance.** Every atom names the span ids that assert it. An atom with no span
  is dropped — it cannot be attributed, coloured, or protected, so it would only
  inflate counts.
* **Faithfulness, separately from recall.** :func:`verify_atoms` re-reads each atom
  against its own spans (plus their heading, lead-in and the span after a colon-ended lead-in, to resolve
  references only)
  and labels it ``supported`` / ``distorted`` / ``unsupported``.
  That check says nothing about what the extractor *missed*; extractor recall is
  measured across extractors in skill-novelty-evidence.md §10.7, not by this module.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from dokimi.atomic_write import write_text_atomic
from dokimi.files import InputError, read_json_input

from .atoms_refusal import partial_atoms_refusal
from .batching import or_stop, retry_wording
from .client import LLMClient, OutputTruncated, SpendCapReached, accepting, note_failed_call
from .spans import Span
from .verify_context import VERIFY_PROMPT, context_for

ATOM_KINDS = ("proposition", "edge", "motif", "contract", "example")
ATOM_TAGS = (
    "local", "public", "temporal", "version_bound", "negative_constraint",
    "rare_critical", "procedural", "routing", "evidence",
)

#: Spans per extraction call when the caller does not say; ``tiers.estimate_calls`` counts
#: extraction calls with it, one per batch of this many spans.
BATCH_SPANS = 25

_EXTRACT_SYSTEM = (
    "You extract checkable knowledge from technical documents. You never invent facts "
    "that the text does not assert, and you never soften a claim the text makes."
)

_EXTRACT_PROMPT = """\
Below are numbered spans from one document. Extract the checkable knowledge each span
asserts, as JSON.

Rules:
- One atom = one statement that could be right or wrong. Split compound claims.
- Keep exact values, versions, flags, thresholds and negations verbatim. They are the
  point; a paraphrase that drops "not" or rounds a number is a wrong atom.
- `question` must be answerable without seeing this document, and must not mention it.
- `answer` is the shortest complete correct answer the span supports.
- `span_ids` lists every span that asserts the atom (usually one).
- Skip pure navigation, formatting and restated headings. Those are not knowledge.
- kind: one of {kinds}
- tags: any of {tags}

Return ONLY a JSON array:
[{{"statement": "...", "question": "...", "answer": "...", "kind": "proposition",
   "tags": ["version_bound"], "span_ids": ["s0007"]}}]

SPANS:
{spans}
"""


@dataclass
class Atom:
    """One checkable statement drawn from the artifact.

    Attributes:
        id: Stable ``a<hash>`` id derived from the statement, so re-running the
            extractor on unchanged text keeps atom ids comparable.
        statement: The claim, as the artifact makes it.
        question: A probe question answerable without the artifact.
        answer: The expected answer the artifact supports.
        kind: One of :data:`ATOM_KINDS`.
        tags: Any of :data:`ATOM_TAGS`.
        span_ids: Spans that assert this atom (never empty).
        faithfulness: ``supported`` / ``distorted`` / ``unsupported`` / ``unchecked``.
    """

    statement: str
    question: str
    answer: str
    kind: str = "proposition"
    tags: tuple[str, ...] = ()
    span_ids: tuple[str, ...] = ()
    faithfulness: str = "unchecked"
    id: str = ""
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            digest = hashlib.sha256(self.statement.strip().encode("utf-8", "surrogatepass")).hexdigest()[:10]
            self.id = f"a{digest}"

    @property
    def protected(self) -> bool:
        """True for atoms whose value is conditional on a failure."""
        return bool({"negative_constraint", "version_bound", "rare_critical"} & set(self.tags))

    def as_dict(self) -> dict:
        """Serializable form."""
        return {
            "id": self.id,
            "statement": self.statement,
            "question": self.question,
            "answer": self.answer,
            "kind": self.kind,
            "tags": list(self.tags),
            "span_ids": list(self.span_ids),
            "faithfulness": self.faithfulness,
            **({"meta": self.meta} if self.meta else {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Atom":
        """Rebuild an atom from :meth:`as_dict` output."""
        return cls(
            statement=data["statement"],
            question=data.get("question", ""),
            answer=data.get("answer", ""),
            kind=data.get("kind", "proposition"),
            tags=tuple(data.get("tags", ())),
            span_ids=tuple(data.get("span_ids", ())),
            faithfulness=data.get("faithfulness", "unchecked"),
            id=data.get("id", ""),
            meta=data.get("meta", {}),
        )


class ExtractionError(RuntimeError):
    """Every extraction batch failed, so there is nothing to measure."""


def render_spans(spans: list[Span]) -> str:
    """Render spans for the extractor prompt, ids included."""
    return "\n".join(f"[{span.id}] ({span.kind}) {span.text}" for span in spans)


_EMPTY_REPLY = "the extractor returned an empty reply"
# Verdicts verify_atoms can record; anything else is `unchecked`.
_FAITHFULNESS = ("supported", "distorted", "unsupported")


class _NoUsableRows(ValueError):
    """The reply parsed and has rows, but none is an atom of this document."""


@dataclass
class ExtractionReport:
    """What extraction could not read, so a partial atom set is never quoted as whole.

    Attributes:
        unread_span_ids: Spans no extraction call ever read, in document order. No atom
            can come from them, so they are *unread*, not "carrying nothing": every
            consumer (the span summary, dead weight, span labels, the shortener, the gate)
            leaves them out of what it measures. The spans themselves are marked
            ``unread`` in place.
        unread_tokens: Token cost of those spans.
        unparseable_span_ids: The subset whose reply arrived but did not parse even one
            span per call, which is what a too-low output ceiling looks like.
        empty_span_ids: The subset whose call returned no content. A reasoning model that
            spends its output ceiling before answering does that (see
            :class:`~dokimi.novelty.client.LLMClient`), so these also need a higher
            ``--max-output-tokens``. Not split: half a batch comes back empty too. Kept for the
            warning; the artifact records only the totals.
        unusable_span_ids: The subset whose reply parsed and had rows, none of them an
            atom (wrong keys, strings, span ids that are not this document's). Not "this
            text asserts nothing": an empty array is that, and is a result. Kept for the
            warning and, unlike the empty replies, recorded in the artifact.
        retried_batches: Batches whose reply did not parse, or had no usable atom, and
            were split and re-asked.
        unusable_retries: How many of those splits were for unusable rows. Only the
            cut-off ones are cured by ``--max-output-tokens``. Kept for the warning.
        calls: Extraction calls made, splits included, so the cost of re-asking is visible.
        batches: Calls the same run would make with no splitting: a batch counts once it
            is asked, and its halves count at its level. A capped run asks every batch.
        parse_error: The last parse failure on a span that stayed unread.
        call_error: The last failed call on a span that stayed unread. Errors that
            splitting recovered from are not recorded: they did not lose anything, and
            quoting one would blame the wrong cause.
        sampled: What a binding cap kept (see :func:`sample_record`); ``None`` when every
            extracted atom was kept.
    """

    unread_span_ids: list[str] = field(default_factory=list)
    unread_tokens: int = 0
    unparseable_span_ids: list[str] = field(default_factory=list)
    empty_span_ids: list[str] = field(default_factory=list)
    unusable_span_ids: list[str] = field(default_factory=list)
    retried_batches: int = 0
    unusable_retries: int = 0
    calls: int = 0
    batches: int = 0
    parse_error: str = ""
    call_error: str = ""
    unusable_error: str = ""
    sampled: dict | None = None
    # Set when --max-usd stopped extraction: how many spans were read, and the message.
    partial: dict | None = None
    pre_cap: tuple[int, int] | None = None  # (spans, tokens) unread before a cap stop

    @property
    def last_error(self) -> str:
        """The error behind the unread spans: a failed call first, since it is not a ceiling."""
        if self.call_error or self.parse_error or self.unusable_error:
            return self.call_error or self.parse_error or self.unusable_error
        return _EMPTY_REPLY if self.empty_span_ids else ""

    @property
    def failed_spans(self) -> int:
        """How many spans a call that failed left unread (a cap's own are not among them)."""
        unread = self.pre_cap[0] if self.pre_cap else len(self.unread_span_ids)
        return unread - len(self.unparseable_span_ids) - len(self.empty_span_ids) - len(self.unusable_span_ids)

    def warnings(self, n_spans: int) -> list[str]:
        """Artifact warnings: spans left unread, and the calls re-asking cost. Spans a cap stopped
        are left out: the exit names them."""
        out: list[str] = []
        unread, unread_tokens = self.pre_cap or (len(self.unread_span_ids), self.unread_tokens)
        if unread:
            unparseable = len(self.unparseable_span_ids)
            empty = len(self.empty_span_ids)
            unusable = len(self.unusable_span_ids)
            failed = self.failed_spans
            causes = []
            if unparseable:
                causes.append(
                    f"{unparseable} replied but did not parse even one span per call; a "
                    f"reply cut off mid-JSON means the output ceiling is too low for one "
                    f"span, so raise --max-output-tokens (last parse error: {self.parse_error})"
                )
            if empty:
                causes.append(
                    f"{empty} got an empty reply, which a reasoning model returns when it "
                    f"spends the output ceiling before answering, so raise --max-output-tokens "
                    f"(empty replies are not split: half a batch comes back empty too)"
                )
            if unusable:
                causes.append(
                    f"{unusable} replied with rows but none usable (no statement, question "
                    f"and span id of this document), which is not an empty result "
                    f"(last error: {self.unusable_error})"
                )
            if failed:
                causes.append(
                    f"{failed} were lost to calls that failed, which are not split and "
                    f"re-asked (last error: {self.call_error})"
                )
            out.append(
                f"atom extraction could not read {unread} of {n_spans} "
                f"spans ({unread_tokens} tokens): {'; '.join(causes)}. Unread spans "
                f"are left out of `frac_carrying_nothing` and dead weight, labelled "
                f"`unread`, kept by every shortening candidate, and listed in "
                f"`extraction.unread_span_ids`; whatever they assert is missing from "
                f"every rate"
            )
        if self.retried_batches:
            label, advice = retry_wording(self.retried_batches, self.unusable_retries)
            out.append(
                f"atom extraction re-asked {self.retried_batches} {label} batches as "
                f"halves: {self.calls} extraction calls where {self.batches} would do "
                f"without splitting{advice}"
            )
        return out

    def as_dict(self) -> dict:
        """Serializable form: the ``extraction`` block of ``atoms.json`` and ``novelty.v1``."""
        return {
            "unread_span_ids": list(self.unread_span_ids),
            "unread_tokens": self.unread_tokens,
            "unparseable_span_ids": list(self.unparseable_span_ids),
            "unusable_span_ids": list(self.unusable_span_ids),
            "retried_batches": self.retried_batches,
            "calls": self.calls,
            "batches": self.batches,
            "last_error": self.last_error,
            # How far a document-order cap reached (#299); a spread sample has no reach.
            "reached": None,
            "sampled": self.sampled,
        }


def _unread_at_cap(stop: SpendCapReached, batch: list[Span], parse: Callable[[str], list],
                   valid_ids: set[str], seen: set[str], atoms: list[Atom]) -> list[Span]:
    """The batch the cap leaves unread. A call with no price is paid for and its reply comes back
    on the exception: when that reply is usable its atoms are kept here, and the batch is read."""
    if not stop.reply:
        return batch
    kept: list[Atom] = []
    try:  # all or nothing: a reply that fails part-way keeps no atoms, and its batch is unread
        _keep_atoms(parse(stop.reply), valid_ids, set(seen), kept)
    except Exception:  # noqa: BLE001 - not usable, as after any failed call
        return batch
    atoms.extend(kept)
    seen.update(atom.id for atom in kept)
    return []


def _stop_at_cap(spans: list[Span], batch: list[Span], pending: list, report: ExtractionReport,
                 stop: SpendCapReached) -> None:
    """The cap ends extraction: ``batch`` and those queued go unread; the atoms read stand."""
    report.pre_cap = (len(report.unread_span_ids), report.unread_tokens)
    for rest in [batch, *(queued for queued, _is_half in pending)]:
        _mark_unread(rest, report)
    pending.clear()
    read = len(spans) - sum(span.unread for span in spans)
    message = (f"--max-usd stopped extraction with {read} of {len(spans)} spans read"
               if stop.reason == "spend_cap" else
               f"extraction stopped with {read} of {len(spans)} spans read: {stop}")
    report.partial = {"reason": stop.reason, "stage": "extraction", "spans_read": read,
                      "spans_total": len(spans), "message": message,
                      **({"cause": str(stop)} if stop.reason == "spend_cap" else {})}


def _keep_atoms(rows: list, valid_ids: set[str], seen: set[str], atoms: list[Atom]) -> None:
    """Append each row's atom that is usable and new, in the reply's order."""
    for row in rows:
        atom = _atom_from_row(row, valid_ids)
        if atom is not None and atom.id not in seen:
            seen.add(atom.id)
            atoms.append(atom)


def extract_atoms(
    spans: list[Span],
    *,
    client: LLMClient,
    batch_spans: int = BATCH_SPANS,
    cap: int | None = None,
    report: ExtractionReport | None = None,
) -> list[Atom]:
    """Extract atoms from spans, batched, keeping only atoms with valid provenance.

    A batch whose reply does not parse, or parses to rows none of which is a usable atom
    (see :func:`_atom_from_row`), is split in half and re-asked, down to one span
    per call; the halves go back to the front of the queue, so batches keep document order
    (within a batch, atoms come in the reply's order). The common cause is an output
    ceiling: a provider that defaults to 4096 output tokens truncates a 25-span reply
    mid-array, and a
    truncated array does not parse. Splitting recovers without knowing the ceiling, at a
    cost of up to 2n-1 calls for an n-span batch that never parses; ``report.calls``
    counts them, against ``report.batches`` for the batches of the input. A call that
    raises (transport, auth) or returns nothing is not split, because re-asking smaller
    would only multiply it.

    Args:
        spans: Spans from :func:`~dokimi.novelty.spans.segment`.
        client: Extractor client (must not be the judge — see :mod:`.measure`).
        batch_spans: Spans per extraction call. Batching is what keeps extraction
            affordable; too large and the model starts skipping spans.
        cap: The atoms a run probes, spread over the extracted atoms in document order
            (:func:`sample_atoms`); every span is extracted either way, and every atom is
            returned. At least 1: a smaller cap raises ``ValueError`` before any call or
            change to ``spans``. Recorded in ``report.sampled`` when it leaves atoms out, so
            a capped run is never quoted as a full sweep.
        report: Filled in place with what could not be read and what re-asking cost,
            and what a binding cap keeps (``sampled``). Spans no call could read are also
            marked ``unread`` in place.

    Returns:
        Every extracted atom, de-duplicated by id, in extraction order (batches in document
        order, each in its reply's order), a binding cap's included: spans, attribution and
        shortening's structure index them all, and :func:`sample_atoms` picks the ones the
        paid stages see (https://github.com/intel/dokimi/issues/371).
    """
    from dokimi.llm import extract_json_array

    _check_cap(cap)  # before any call, and before the spans' unread marks are reset
    report = report if report is not None else ExtractionReport()
    valid_ids = {span.id for span in spans}

    def parse(reply: str) -> list:
        rows = extract_json_array(reply)
        if rows and not any(_atom_from_row(row, valid_ids) for row in rows):
            # `[]` says the spans assert nothing; rows that are not atoms say nothing.
            raise _NoUsableRows(f"{len(rows)} rows, none an atom of this document")
        return rows

    usable = accepting(parse)  # so the response cache never keeps a bad reply
    for span in spans:
        span.unread = False
    seen: set[str] = set()
    atoms: list[Atom] = []
    lost: Exception | None = None
    # (spans, is a half): a half was counted in ``batches`` with the batch it came from.
    pending = [
        (spans[start:start + batch_spans], False)
        for start in range(0, len(spans), batch_spans)
    ]
    while pending:
        batch, is_half = pending.pop(0)
        if not is_half:
            report.batches += 1
        prompt = _EXTRACT_PROMPT.format(
            kinds=", ".join(ATOM_KINDS), tags=", ".join(ATOM_TAGS), spans=render_spans(batch)
        )
        unparseable = False
        try:
            report.calls += 1
            reply = or_stop(client.text, prompt, system=_EXTRACT_SYSTEM, accept=usable)  # a run-wide error stops (#708)
            if not reply.strip():
                # Its own cause, not a failed call: the fix is a higher output ceiling.
                lost = ValueError(
                    f"{_EMPTY_REPLY}; a reasoning model returns one when it spends the "
                    "output ceiling before answering, so raise --max-output-tokens"
                )
                report.empty_span_ids.extend(span.id for span in batch)
                _mark_unread(batch, report)
                continue
            unparseable = True
            rows = parse(reply)
        except SpendCapReached as exc:
            _stop_at_cap(spans, _unread_at_cap(exc, batch, parse, valid_ids, seen, atoms),
                         pending, report, exc)
            break
        except Exception as exc:  # noqa: BLE001 - re-asked in halves or recorded as the batch's error
            cut = isinstance(exc, OutputTruncated)
            if (unparseable or cut) and len(batch) > 1:
                # Unparseable, most often truncated: re-ask the two halves, in place,
                # so atoms keep document order. Not recorded as an error: if the halves
                # parse, nothing was lost.
                half = len(batch) // 2
                pending[:0] = [(batch[:half], True), (batch[half:], True)]
                report.retried_batches += 1
                report.unusable_retries += isinstance(exc, _NoUsableRows)
                continue
            # One lost batch must not lose the others; the report names it.
            lost = exc
            error = f"{type(exc).__name__}: {str(exc)[:120]}"
            if isinstance(exc, _NoUsableRows):
                report.unusable_error = str(exc)[:120]  # no private class name
                report.unusable_span_ids.extend(span.id for span in batch)
            elif unparseable or cut:
                report.parse_error = error
                report.unparseable_span_ids.extend(span.id for span in batch)
            else:
                report.call_error = error
            _mark_unread(batch, report)
            continue
        _keep_atoms(rows, valid_ids, seen, atoms)
    if (not atoms and lost is not None and report.partial is None
            and all(span.unread for span in spans)):
        # Only when nothing was read and the cap did not stop the run: a cap-stopped run keeps
        # its partial result for the caller to save; spans read with no atoms are a result.
        raise ExtractionError(f"no atoms: every extraction call failed ({lost})") from lost
    report.sampled = sample_record(len(atoms), cap)
    return atoms


def sample_atoms(atoms: list[Atom], spans: list[Span], cap: int | None) -> list[Atom]:
    """The atoms a run probes of those :func:`extract_atoms` returned for ``spans``.

    Under a binding cap, :func:`spread_sample` of them in document order, by the earliest span
    each cites (atoms citing the same earliest span keep extraction order). With no cap, or
    ``M <= n``: every atom, in extraction order. Faithfulness, the need graph, probes, the
    conflict check and the shortening oracle see only these. A cap below 1 raises ``ValueError``.
    """
    _check_cap(cap)
    return spread_sample(atoms, cap, key=_earliest_span(spans))


def _check_cap(cap: int | None) -> None:
    """A cap probes at least one atom: ``0`` would record a sample of nothing (the CLI's
    ``--max-atoms`` takes positive ints only; this guards the Python API)."""
    if cap is not None and cap < 1:
        raise ValueError(f"the atom cap must be at least 1, or None for no cap; got {cap}")


def _earliest_span(spans: list[Span]):
    """Sort key: the input position of the earliest span an atom cites. Within a batch the
    reply's order is the model's, which the prompt does not fix."""
    position = {span.id: i for i, span in enumerate(spans)}
    return lambda atom: min(position[span_id] for span_id in atom.span_ids)


def spread_sample(atoms: list, cap: int | None, *, key=None) -> list:
    """The ``cap`` atoms a capped run probes: every (M/n)-th of the M extracted.

    Index ``floor((i + 0.5) * M / n)`` for ``i`` in ``0..n-1`` of the atoms sorted by ``key``
    (stably, so atoms with equal keys keep their order; ``None``: as given), so the sample
    starts at the middle of the first stride and estimates the per-atom rate an uncapped run
    reports. :func:`sample_atoms` sorts by the earliest cited span, i.e. document order
    (on a bundle run, the files in bundle order). A pure function of the list, with no seed:
    the same extracted list gives the same sample. With no cap, or ``M <= n``, every atom,
    in the order given and unsorted. https://github.com/intel/dokimi/issues/293
    """
    if cap is None or len(atoms) <= cap:
        return list(atoms)
    ordered = sorted(atoms, key=key) if key is not None else list(atoms)
    return [ordered[(2 * i + 1) * len(ordered) // (2 * cap)] for i in range(cap)]


def sample_record(n_extracted: int, cap: int | None) -> dict | None:
    """``extraction.sampled``: the cap's ``atoms`` of the ``of`` extracted, and the rule; ``None``
    when the cap kept every atom."""
    if cap is None or n_extracted <= cap:
        return None
    return {"atoms": cap, "of": n_extracted, "rule": "cap-spread"}


def _mark_unread(batch: list[Span], report: ExtractionReport) -> None:
    for span in batch:
        span.unread = True
    report.unread_span_ids.extend(span.id for span in batch)
    report.unread_tokens += sum(span.tokens for span in batch)


def _atom_from_row(row: object, valid_ids: set[str]) -> Atom | None:
    if not isinstance(row, dict):
        return None
    statement = str(row.get("statement") or "").strip()
    question = str(row.get("question") or "").strip()
    if not statement or not question:
        return None
    span_ids = tuple(str(s) for s in row.get("span_ids", ()) if str(s) in valid_ids)
    if not span_ids:
        # No provenance means the atom cannot be attributed to text, protected, or
        # coloured. Counting it would inflate every per-artifact number.
        return None
    kind = str(row.get("kind") or "proposition")
    tags = tuple(str(t) for t in row.get("tags", ()) if str(t) in ATOM_TAGS)
    return Atom(
        statement=statement,
        question=question,
        answer=str(row.get("answer") or "").strip(),
        kind=kind if kind in ATOM_KINDS else "proposition",
        tags=tags,
        span_ids=span_ids,
    )


def verify_atoms(
    atoms: list[Atom],
    spans: list[Span],
    *,
    client: LLMClient,
    max_atoms: int | None = None,
    failed: list[str] | None = None,
) -> dict[str, int]:
    """Label each atom's faithfulness against its own spans (in place).

    Returns a tally of the verdicts. This bounds *distortion*, not *omission*: an atom
    set can be fully ``supported`` and still miss half the document.

    An atom whose call raised counts as ``unchecked``, and ``failed`` (when given) gets a
    ``faithfulness call: Type: message`` for it; a reply with no verdict, or no JSON, does not.
    """
    by_id = {span.id: span for span in spans}
    tally = {"supported": 0, "distorted": 0, "unsupported": 0, "unchecked": 0}
    for index, atom in enumerate(atoms):
        if max_atoms is not None and index >= max_atoms:
            tally["unchecked"] += 1
            continue
        source = "\n".join(by_id[s].text for s in atom.span_ids if s in by_id)
        prompt = VERIFY_PROMPT.format(
            statement=atom.statement, source=source, context=context_for(atom.span_ids, spans, by_id),
        )
        try:
            verdict = str(or_stop(
                client.json_object, prompt,
                usable=_names_a_faithfulness_verdict,
            ).get("verdict", "")).strip()
        except Exception as exc:  # noqa: BLE001 - an unverified atom is counted as unchecked
            note_failed_call(failed, "faithfulness call", exc)
            verdict = ""
        atom.faithfulness = verdict if verdict in tally and verdict != "unchecked" else "unchecked"
        tally[atom.faithfulness] += 1
    return tally


def _names_a_faithfulness_verdict(reply: dict) -> bool:
    """Cache only a reply that names one; ``{"verdict": null}`` replayed reads ``unchecked``."""
    return reply.get("verdict") in _FAITHFULNESS


def save_atoms(
    atoms: list[Atom], spans: list[Span], path, *,
    extractor: str | None = None, extractor_provider: str | None = None, cap: int | None = None,
    bundle: dict | None = None, extraction: ExtractionReport | None = None,
    sample: list[Atom] | None = None,
    partial: dict | None = None,
) -> None:
    """Write atoms plus their spans as one JSON file (input to ``content novelty probe``).

    ``partial`` marks a file that ``--max-usd`` cut short: ``status`` and ``partial`` are set,
    and :func:`load_atoms_record` refuses it.

    ``atoms`` is every extracted atom and ``sample`` the ones a run probes
    (:func:`sample_atoms`): ``sampled_atom_ids`` lists those, in probe order, when they leave
    atoms out, and is ``null`` when they are every atom or ``sample`` is not given.

    ``bundle`` records *which files of the artifact* these atoms came from. Without it a
    later ``content novelty probe`` cannot know whether to inject the entry point or the whole
    bundle, and would measure atoms extracted from a reference file against a context
    that never contained it -- every such atom scoring `still_missing` for the wrong
    reason.

    ``extraction`` records the spans no extraction call could read. It is written even
    without a report, from the spans' own ``unread`` marks, because every later stage
    (``probe``, ``shorten``, ``view``) reads only this file: without the record, a
    ``shorten --out`` would cut those spans as text that carries nothing.
    """
    from pathlib import Path

    from dokimi.process_io import checked_json_text

    record = extraction.as_dict() if extraction is not None else {}
    record["unread_span_ids"] = [span.id for span in spans if span.unread]
    record["unread_tokens"] = sum(span.tokens for span in spans if span.unread)
    payload = {
        "extractor": extractor,
        "extractor_provider": extractor_provider,
        "cap": cap,
        "bundle": bundle or {},
        "extraction": record,
        "atoms": [atom.as_dict() for atom in atoms],
        "sampled_atom_ids": ([atom.id for atom in sample]
                             if sample is not None and len(sample) < len(atoms) else None),
        "spans": [span.as_dict() for span in spans],
    }
    if partial is not None:
        payload.update(status="partial", partial=partial)
    path = Path(path)
    write_text_atomic(path, checked_json_text(json.dumps(payload, indent=2)))


def load_atoms(path) -> tuple[list[Atom], list[Span]]:
    """Read back what :func:`save_atoms` wrote, with unread spans marked ``unread``.

    An ``atoms.json`` written before the ``extraction`` record existed marks nothing; it
    cannot say whether a span went unread. A ``sampled_atom_ids`` that names an atom the file
    does not hold, or names one twice, is not a valid atoms file (:func:`recorded_sample` reads
    it). Raises :class:`~dokimi.files.InputError`, see :func:`load_atoms_record`.
    """
    atoms, spans, _record = load_atoms_record(path)
    return atoms, spans


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


_STR = (lambda v: isinstance(v, str), "a string")
_INT = (_is_int, "an integer")
_STR_LIST = (_is_str_list, "a list of strings")
_OBJ = (lambda v: isinstance(v, dict), "an object")
_STR_OR_NULL = (lambda v: v is None or isinstance(v, str), "a string or null")

# Every field a reader takes from a row: (type check, what it should be), and the fields
# a row must have.
_SPAN_FIELDS = {"id": _STR, "kind": _STR, "text": _STR, "start": _INT, "end": _INT,
                "heading_path": _STR_LIST, "protection": _STR_LIST, "atom_ids": _STR_LIST}
_SPAN_REQUIRED = ("id", "kind", "text", "start", "end")
_ATOM_FIELDS = {"id": _STR, "statement": _STR, "question": _STR, "answer": _STR,
                "kind": _STR, "faithfulness": _STR, "tags": _STR_LIST,
                "span_ids": _STR_LIST, "meta": _OBJ}
_ATOM_REQUIRED = ("statement",)
_FILE_FIELDS = {"path": _STR, "role": _STR, "start": _INT, "end": _INT, "words": _INT,
                "sha256": _STR_OR_NULL}
_FILE_REQUIRED = ("path",)
_EXCLUDED_FIELDS = {"path": _STR, "role": _STR, "reason": _STR, "words": _INT}


def _check_rows(where: str, rows, fields: dict, required: tuple = ()) -> None:
    """Raise ValueError unless ``rows`` is a list of objects whose fields have their types."""
    if not (isinstance(rows, list) and all(isinstance(row, dict) for row in rows)):
        raise ValueError(f"'{where}' is not a list of objects")
    for row in rows:
        for key in required:
            if key not in row:
                raise ValueError(f"'{where}' has a row without '{key}'")
        for key, (ok, expected) in fields.items():
            if key in row and not ok(row[key]):
                raise ValueError(f"'{where}' has a row whose '{key}' is not {expected}")


def _check_record_fields(data: dict) -> None:
    """Raise ValueError unless the spans, atoms and extraction record have their types; ``atoms`` is required."""
    _check_rows("spans", data.get("spans", []), _SPAN_FIELDS, _SPAN_REQUIRED)
    _check_rows("atoms", data.get("atoms"), _ATOM_FIELDS, _ATOM_REQUIRED)  # absent is refused, not read as empty (#2038)
    extraction = data.get("extraction")
    if extraction is not None and not isinstance(extraction, dict):
        raise ValueError("'extraction' is not an object")
    unread = (extraction or {}).get("unread_span_ids")
    if unread is not None and not _is_str_list(unread):
        raise ValueError("'extraction.unread_span_ids' is not a list of strings")


def _atoms_from_record(data) -> tuple[list[Atom], list[Span]]:
    """The atoms and spans of a parsed atoms record; ValueError when it is not one."""
    if not isinstance(data, dict):
        raise ValueError(f"the file holds {type(data).__name__}, not an object")
    _check_record_fields(data)
    atoms = [Atom.from_dict(row) for row in data.get("atoms", [])]
    _check_sample(data.get("sampled_atom_ids"), {atom.id for atom in atoms})
    unread = set((data.get("extraction") or {}).get("unread_span_ids") or ())
    spans = [
        Span(
            id=row["id"], kind=row["kind"], text=row["text"], start=row["start"], end=row["end"],
            heading_path=tuple(row.get("heading_path", ())),
            protection=tuple(row.get("protection", ())),
            atom_ids=list(row.get("atom_ids", [])),
            unread=row["id"] in unread,
        )
        for row in data.get("spans", [])
    ]
    return atoms, spans


def _check_sample(ids, held: set[str]) -> None:
    """Raise ValueError unless ``sampled_atom_ids`` is absent, null, or distinct ids of atoms in
    the file (a repeated id would count one atom twice in a retention rate)."""
    if ids is None:
        return
    if not _is_str_list(ids):
        raise ValueError("'sampled_atom_ids' is not a list of strings")
    repeated = sorted(atom_id for atom_id, n in Counter(ids).items() if n > 1)
    if repeated:
        raise ValueError(f"'sampled_atom_ids' repeats {len(repeated)} atom id(s): "
                         f"{', '.join(repeated[:5])}")
    unknown = [atom_id for atom_id in ids if atom_id not in held]
    if unknown:
        raise ValueError(f"'sampled_atom_ids' names {len(unknown)} atom id(s) the file's 'atoms' "
                         f"do not hold: {', '.join(unknown[:5])}")


def recorded_sample(data: dict, atoms: list[Atom]) -> list[Atom]:
    """The atoms ``content novelty probe`` and ``content shorten`` measure by default, of ``atoms``.

    Those ``sampled_atom_ids`` names, in its order. Without the record, every atom: a file
    written before it existed holds only the atoms its run probed, and a run whose cap kept
    every atom writes ``null``. An id whose atom the caller left out of ``atoms`` (shortening
    keeps the entry point's) is left out too. ``data`` is the record :func:`load_atoms_record`
    returned, so every id is in the file.
    """
    ids = data.get("sampled_atom_ids")
    if ids is None:
        return list(atoms)
    by_id = {atom.id: atom for atom in atoms}
    return [by_id[atom_id] for atom_id in ids if atom_id in by_id]


def _check_bundle_shape(bundle) -> None:
    """Raise ValueError unless a ``bundle`` record has the types its readers rely on."""
    if bundle is None:
        return
    if not isinstance(bundle, dict):
        raise ValueError("'bundle' is not an object")
    for key in ("max_file_words", "max_total_words", "n_files", "resource_words_measured"):
        if bundle.get(key) is not None and not _is_int(bundle[key]):
            raise ValueError(f"'bundle.{key}' is not an integer")
    if bundle.get("artifact_name") is not None and not isinstance(bundle["artifact_name"], str):
        raise ValueError("'bundle.artifact_name' is not a string")
    if bundle.get("resource_roles") is not None and not _is_str_list(bundle["resource_roles"]):
        raise ValueError("'bundle.resource_roles' is not a list of strings")
    if bundle.get("files") is not None:
        _check_rows("bundle.files", bundle["files"], _FILE_FIELDS, _FILE_REQUIRED)
    if bundle.get("excluded") is not None:
        _check_rows("bundle.excluded", bundle["excluded"], _EXCLUDED_FIELDS)


_UNREAD = object()  # load_atoms_record's `data` when the caller has not parsed the file: a JSON null is a record too


def load_atoms_record(path, *, data: Any = _UNREAD) -> tuple[list[Atom], list[Span], dict]:
    """The atoms, the spans and the parsed record of an atoms file: the one entry point to read it.

    Raises :class:`~dokimi.files.InputError` naming the file when it cannot be read, is not JSON,
    UTF-8 or an atom set (a ``bundle`` with mistyped fields included), or is marked partial.
    A caller that already parsed ``path`` passes the record as ``data``, so a pipe is read once.
    """
    data = read_json_input(path) if data is _UNREAD else data
    if isinstance(data, dict) and ("partial" in data or data.get("status") == "partial"):
        if not isinstance(partial := data.get("partial"), dict) or not partial:  # no run writes this
            raise InputError(f"{path} is marked partial with no `partial` block: truncated or hand-edited")
        raise InputError(partial_atoms_refusal(path, partial))
    try:
        atoms, spans = _atoms_from_record(data)
        _check_bundle_shape(data.get("bundle"))
    except ValueError as exc:
        raise InputError(f"{path} is not a valid atoms file: {exc}") from exc
    return atoms, spans, data
