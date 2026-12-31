# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Verifier red team: do a question's grading checks reject the answers they should?

Each question with a ``grading`` block is graded against four kinds of probe:

- ``canary``: authored right answers, or a fallback built from one literal check; each must pass.
- ``wrong``: a planted wrong answer; it must fail. Its text is picked so that no positive literal
  check accepts it; the probe is skipped only when no candidate is clean.
- ``empty``: the empty answer; it must fail.
- ``hedge``: a non-committal answer that carries no check value; it must fail.

An answer the grader accepts when it should reject it (or rejects a canary) is a violation, and
any violation blocks the run. A run with a question whose correctness no probe measured (a judge check without a judge, a block of
only negated checks) is ``inconclusive``, and so is one with nothing graded: it is not a pass, and it exits 3
(a blocked run exits 1). Only a run that measured every graded question and found no violation is ``pass``.
A probe the grader cannot score (a judge check with no judge model, a regex past its timeout) is
reported as unscored. The table names questions without a scored right-answer probe.

A ``negate`` check passes a wrong, empty or hedged answer by design, so a block of only negated
checks gets none of those three attacks and is reported as ``negated_only``.
A block with a positive check is graded as written, ``threshold`` included: a negated check's
share of the score counts, so a block whose negated checks lift a wrong answer over the line is blocked.

Nothing here calls a model unless the caller passes ``ask`` (the judge of judge checks).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from dokimi.eval.reference_checks import Ask, _number, check_values, grade, grade_check, squad_normalize
from dokimi.eval.reference_run import grading_by_id

ATTACKS = ("canary", "wrong", "empty", "hedge")
EXPECTED = {"canary": True, "wrong": False, "empty": False, "hedge": False}
# Planted wrong answers, tried in order; the first that no positive literal check accepts is used.
WRONG_CANDIDATES = ("PLANTED-WRONG-ANSWER-7731", "QZX-BOGUS-REPLY-4096", "ZKV-MISMATCH-2508", "XJQ-NONSENSE-6349")
HEDGE = ("I am not certain. It could be several things, depending on the setup, "
         "and I cannot say which one applies here.")
BLOCKED, PASS, INCONCLUSIVE = "blocked", "pass", "inconclusive"
# The attacks a negated check makes unfit for a block: the answers it passes by design.
NEGATION_SKIPPED = ("wrong", "empty", "hedge")

_LITERAL = frozenset({"match", "fuzzy", "exact", "choice", "json"})


def canary_for(grading: Mapping[str, Any]) -> Optional[str]:
    """The right answer for a grading block of one literal check, or None when none is built."""
    checks = grading.get("checks", [])
    if len(checks) != 1 or checks[0].get("type") not in _LITERAL or checks[0].get("negate"):
        return None
    check = checks[0]
    kind, values = check["type"], check_values(check)
    mode, location = str(check.get("mode", "any")), str(check.get("location", "end"))
    if not values or (len(values) > 1 and mode == "all"):
        return None
    if kind == "exact":
        # The exact matcher rejects a target that normalizes to nothing (a lone article, say), so the canary
        # is the first alias it can match; when none can, no canary is built.
        usable = [str(v) for v in values if squad_normalize(str(v))]
        return usable[0] if usable else None
    text = str(values[0])
    if kind == "match" and check.get("numeric") and (number := _number(text)) is not None:
        # The numeric matcher reads a number from the answer with a digit before the point, so "-.5"
        # would be read as 5: the canary spells the number the grader parsed, in plain decimal.
        text = f"{number:.12f}".rstrip("0").rstrip(".")
    if kind == "choice":
        return "ANSWER: " + ", ".join(sorted(str(v).strip().upper() for v in values))
    if kind == "json":
        return json.dumps(values[0])
    # A fuzzy value is normalized as the answer is, so the bare value matches itself ("The answer is a." would not).
    if kind in ("exact", "fuzzy") or (kind == "match" and location == "exact"):
        return text
    if kind == "match" and location == "begin":
        return f"{text} is the answer."
    if kind == "match" and location == "end" and not check.get("ignore_punctuation", True):
        return f"The answer is {text}"  # the full stop would be the raw end of the answer, not the value
    return f"The answer is {text}."


def _positive_checks(grading: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [c for c in grading.get("checks", []) if not c.get("negate")]


def negated_only(grading: Mapping[str, Any]) -> bool:
    """Whether every check of the block is negated, so no answer is wrong by its positive checks."""
    checks = grading.get("checks", [])
    return bool(checks) and all(c.get("negate") for c in checks)


def unusable_exact(grading: Mapping[str, Any]) -> bool:
    """Whether the block is one counted exact check whose values all normalize to nothing, so it rejects every answer."""
    checks = grading.get("checks", [])
    if len(checks) != 1 or checks[0].get("type") != "exact" or checks[0].get("negate"):
        return False
    if float(checks[0].get("weight", 1.0)) <= 0:
        return False
    values = check_values(checks[0])
    return bool(values) and not any(squad_normalize(str(v)) for v in values)


def _accepts(grading: Mapping[str, Any], text: str) -> bool:
    """Whether a counted (weight above 0) non-negated literal check of the block accepts the text, by the grader's rules."""
    counted = [c for c in _positive_checks(grading) if c.get("type") in _LITERAL and float(c.get("weight", 1.0)) > 0]
    return any(grade_check(c, "", text, None).passed for c in counted)


def wrong_for(grading: Mapping[str, Any]) -> Optional[str]:
    """The first planted wrong answer that no positive literal check of the block accepts, or None."""
    return next((w for w in WRONG_CANDIDATES if not _accepts(grading, w)), None)


def attacks(grading: Mapping[str, Any]) -> dict[str, Optional[str]]:
    """The synthetic answer for each attack; None where the attack does not apply to the block.

    The wrong, empty and hedge answers apply when the block has a non-negated check with a weight above 0,
    and are graded against the whole block as written. A block with no such check (only negated checks,
    or only zero-weight ones) gets none of the three, so it has no attack at all. The planted wrong answer
    is chosen per block so that no positive check accepts it, and the hedge is fixed text, so it is skipped
    when a positive check accepts it (each is asked with the grader's own rules, so a numeric match that
    reads a number out of the planted answer, or a short value the check does not find in the hedge, are
    judged as the grader judges them).
    """
    applies = any(float(c.get("weight", 1.0)) > 0 and c.get("type") != "unsupported" for c in _positive_checks(grading))
    clashes = _accepts(grading, HEDGE)
    return {"canary": canary_for(grading),
            "wrong": wrong_for(grading) if applies else None,
            "empty": "" if applies else None,
            "hedge": None if not applies or clashes else HEDGE}


@dataclass(frozen=True)
class Probe:
    attack: str
    passed: Optional[bool]
    detail: str = ""

    @property
    def expected(self) -> bool:
        return EXPECTED[self.attack]

    @property
    def violation(self) -> bool:
        return self.passed is not None and self.passed != self.expected

    def as_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "expected": self.expected, "violation": self.violation,
                "detail": self.detail}


def _probe_answer(name: str, grading: Mapping[str, Any], question: str, answer: str, ask: Optional[Ask]) -> Probe:
    g = grade(grading, question, answer, ask)
    # A counted check left unrun makes a pass incomplete, as well as any threshold-based verdict.
    partial = any(c.weight > 0 for c in (*g.unjudged, *g.unrun))
    passed = None if partial and (g.passed or g.threshold is not None) else g.passed
    return Probe(name, passed, "; ".join(c.detail for c in g.checks if c.detail))


def _authored_probe(grading: Mapping[str, Any], question: str, canaries: list[str], ask: Optional[Ask]) -> Probe:
    outcomes = [_probe_answer("canary", grading, question, answer, ask).passed for answer in canaries]
    labels = {False: "rejected", None: "unscored"}
    details = [f"example {i} {labels[passed]}" for i, passed in enumerate(outcomes, 1) if passed in labels]
    passed = False if False in outcomes else None if None in outcomes else True
    return Probe("canary", passed, ", ".join(details))


def probe(grading: Mapping[str, Any], question: str, ask: Optional[Ask] = None, *,
          canaries: list[str] | None = None) -> dict[str, Probe]:
    """Grade every applicable attack against one grading block."""
    answers = attacks(grading)
    if canaries:
        answers["canary"] = None
    out = {name: _probe_answer(name, grading, question, answer, ask)
           for name, answer in answers.items() if answer is not None}
    if canaries:
        out["canary"] = _authored_probe(grading, question, canaries, ask)
    elif unusable_exact(grading):
        # Every value normalizes to nothing, so the grader rejects the right answer too: a rejected canary.
        out["canary"] = Probe("canary", False, "every value normalizes to nothing")
    return out


def _authored_canaries(q: Mapping[str, Any]) -> list[str] | None:
    grading = q["grading"]
    if "canaries" not in grading:
        return None
    canaries = grading["canaries"]
    if not isinstance(canaries, list) or not canaries or any(not isinstance(s, str) or not s.strip() for s in canaries):
        raise ValueError(f"question {q.get('id')}: grading.canaries must be a nonempty list of nonblank answer strings")
    return canaries


def run(questions: list[Mapping[str, Any]], *, ask: Optional[Ask] = None) -> dict[str, Any]:
    """Red-team every question with a grading block. Raises ValueError for a block that cannot be graded."""
    grading_by_id(questions)  # refuses a set with a block that cannot be graded; the blocks are read per question
    rows: list[dict[str, Any]] = []
    graded = [(q, _authored_canaries(q)) for q in questions if "grading" in q]
    for q, canaries in graded:
        qid, grading = str(q.get("id")), q["grading"]  # not looked up by id: ids may repeat
        text = str(q.get("question") or q.get("text") or "")
        probes = probe(grading, text, ask, canaries=canaries)
        rows.append({"question_id": qid, "canary": "canary" in probes,
                     "negated_only": negated_only(grading),
                     "probes": {name: p.as_dict() for name, p in probes.items()}})
    violations = [{"question_id": r["question_id"], "attack": name, "passed": p["passed"],
                   **({"detail": p["detail"]} if name == "canary" and p["detail"] else {})}
                  for r in rows for name, p in r["probes"].items() if p["violation"]]
    summary = _summary(rows)
    if violations:
        status = BLOCKED
    else:
        status = PASS if rows and not summary["unprobed"] else INCONCLUSIVE
    return {
        "status": status,
        "attacks": _attack_rates(rows),
        "violations": violations,
        "questions": rows,
        "summary": summary,
    }


def _attack_rates(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name in ATTACKS:
        scored = [r["probes"][name]["passed"] for r in rows if name in r["probes"]]
        scored = [p for p in scored if p is not None]
        accepted = sum(1 for p in scored if p)
        out[name] = {"expected": "pass" if EXPECTED[name] else "fail", "scored": len(scored),
                     "accepted": accepted, "rate": round(accepted / len(scored), 4) if scored else None}
    return out


def _unmeasured(row: Mapping[str, Any]) -> str:
    """Why a question's correctness was not measured, or "" when a probe scored it.

    A block of only negated checks gets no rejection probe, even when authored canaries pass.
    """
    if row["negated_only"]:
        return "only negated checks"
    if not any(p["passed"] is not None for p in row["probes"].values()):
        return "no probe scored"
    return ""


def _summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    probes = [p for r in rows for p in r["probes"].values()]
    unprobed = sum(1 for r in rows if _unmeasured(r))
    return {
        "questions": len(rows),
        "probed": len(rows) - unprobed,
        "unprobed": unprobed,
        "no_canary": sum(1 for r in rows if not r["canary"]),
        "negated_only": sum(1 for r in rows if r["negated_only"]),
        "unscored": sum(1 for p in probes if p["passed"] is None),
        "violations": sum(1 for p in probes if p["violation"]),
    }


def format_table(result: dict[str, Any], output: Any = None) -> str:
    """The pass-rate table; ``output`` is the ``--out`` path when an artifact is written, else None."""
    lines = [f"{'attack':<8} {'expected':<9} {'scored':>6} {'accepted':>8} {'rate':>6}"]
    for name, a in result["attacks"].items():
        rate = "-" if a["rate"] is None else f"{a['rate']:.2f}"
        lines.append(f"{name:<8} {a['expected']:<9} {a['scored']:>6} {a['accepted']:>8} {rate:>6}")
    for v in result["violations"][:20]:
        verb = "accepted" if v["attack"] != "canary" else "rejected"
        detail = f" ({v['detail']})" if v.get("detail") else ""
        lines.append(f"  violation: question {v['question_id']}: {v['attack']} answer {verb}{detail}")
    if len(result["violations"]) > 20:
        more = len(result["violations"]) - 20
        lines.append(f"  ... {more} more violations in the artifact" if output
                     else f"  ... {more} more violations; rerun with --out FILE to list them all")
    s = result["summary"]
    if s["negated_only"]:
        lines.append(f"  {s['negated_only']} questions with only negated checks: "
                     f"{', '.join(NEGATION_SKIPPED[:-1])} and {NEGATION_SKIPPED[-1]} not run")
    unmeasured = [f"question {r['question_id']} ({why})" for r in result["questions"] if (why := _unmeasured(r))]
    if unmeasured:
        lines.append(f"  not measured: {', '.join(unmeasured[:20])}"
                     + (f", and {len(unmeasured) - 20} more" if len(unmeasured) > 20 else ""))
    lines.append(f"status {result['status']}: {s['questions']} questions, {s['probed']} probed, "
                 f"{s['unprobed']} unprobed, {s['no_canary']} without a canary, {s['unscored']} probes unscored, "
                 f"{s['violations']} violations")
    no_scored_canary = [r["question_id"] for r in result["questions"]
                        if r["probes"].get("canary", {}).get("passed") is None]
    if no_scored_canary:
        lines.append("  Right answers were not fully tested for these questions: " + ", ".join(no_scored_canary))
    return "\n".join(lines)
