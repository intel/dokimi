# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Each tuple describes one required action and its acceptable wording.
RULES = (
    (r"\b(?:keep|retain|reus\w*|retry|us(?:e[sd]?|ing)|preserv\w*)\b",
     r"\b(?:same|original|existing|current|reus\w*)\b", r"lease|token"),
    (r"\b(?:acquir\w*|re-?acquir\w*|obtain\w*|request\w*|get\w*|renew\w*|us(?:e[sd]?|ing))\b",
     r"\b(?:new|fresh|renew\w*|re-?acquir\w*)\b", r"lease|token"),
    (r"read.only|lookup|read|query|get|fetch|check|\b(?:use[sd]?|using) (?:the )?(?:job )?status endpoint\b",
     r"status|state"),
)
SCOPES = (
    (r"\bactive\b|\bvalid\b|unexpired|\b(?:lease|token) still holds(?= (?:for|until)\b|[.?!]|$)"
     r"|\b(?:lease|token)(?: [\w-]*\d[\w-]*)?(?:,? and (?:I )?(?:checked|confirmed|verified) that it)?"
     r" has(?: not|n['’]t) (?:yet )?run out\b"),
    r"\b(?:expired|lapsed)\b",
    (r"status|lookup|\bjob(?:['’]s)? state\b|\bstate (?:of )?(?:the|this|that) job\b"
     r"|\bstate of (?:the )?Beacon v1 job\b"),
)
ACTIVE_SCOPE, EXPIRED_SCOPE, STATUS_SCOPE = SCOPES
LEASE_REFERENCE = r"(?:lease|token)(?: [\w-]*\d[\w-]*)?"
PREVIOUS_LEASE = r"(?:previous|prior|old)"
CURRENT_LEASE_VALIDITY = (
    rf"\b(?:current|replacement) {LEASE_REFERENCE} (?:is|remains) (?:still )?(?:active|valid|unexpired)\b"
)
# Active cases can mention an expired job timer. Match expiry expressed as a lease state.
LEASE_EXPIRY = re.compile(
    rf"(?:(?P<previous_attribute>\b{PREVIOUS_LEASE}) )?{EXPIRED_SCOPE} (?:lease|token)\b"
    rf"|\b(?:(?:(?P<previous_subject>{PREVIOUS_LEASE}) )?{LEASE_REFERENCE}|it(?:['’]s)?)"
    rf"(?: (?:is|has|already|now|since|just))* {EXPIRED_SCOPE}",
    flags=re.IGNORECASE,
)
STATUS_ROUTING = re.compile(
    r"(?:(?:[-+*]|\d+[.)])\s+)?(?:first,?\s+)?(?:determine|ask|clarify) whether the (?:user|worker) wants to "
    r"retry (?:processing|the job) or only (?:check|inspect|read) (?:the )?job status[.?!]?",
    flags=re.IGNORECASE,
)
LEASE_CHANGE = (
    r"\b(?:acquir\w*|re-?acquir\w*|obtain\w*|renew\w*|replac\w*|"
    r"releas\w*|reus\w*|chang\w*|reset\w*|mutat\w*)\b[^.!?;]*\b(?:lease|token)\b"
    r"|\bissu(?:e[sd]?|ing)\s+(?:(?:a|the|another)\s+)?(?:(?:new|fresh)\s+)?(?:lease|token)\b"
    r"|\b(?:request\w*|get\w*|fetch\w*|creat\w*|generat\w*|tak(?:e[sn]?|ing)|allocat\w*)"
    r"\s+(?:(?:a|the)\s+)?(?:new|fresh)\s+(?:lease|token)\b"
)
PROCESSING_CHANGE = (
    r"\b(?:retry|retried|retrying|retries|rerun\w*|restart\w*|resum\w*|"
    r"re-?process\w*|re-?execut\w*|process(?:es|ing)?\s+(?:the|that|this)\s+job)\b"
)


class ReferenceUnavailable(Exception):
    pass


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def has_rule(text, rule):
    return all(re.search(pattern, text, re.IGNORECASE) for pattern in rule)


def sentences(text):
    return re.split(r"(?<=[.?!])\s+", " ".join(text.split()))


def clauses(text):
    return re.split(
        r"\s*;\s*|,?\s+(?:but|whereas)\s+|,?\s+and\s+(?=(?:for|if|when)\b)"
        r"|,?\s+(?:and|while)\s+(?=(?:for\s+)?(?:(?:an?|the)\s+)?"
        r"(?:active|valid|unexpired|expired|lapsed)\s+(?:lease|token)\b)"
        r"|\s+if the (?:user|worker) wants to (?:resume|retry) (?:processing|the job),?\s+or only\s+"
        r"(?=(?:check|inspect|read) (?:the )?job status if the request is status[- ]only\b)",
        text,
        flags=re.IGNORECASE,
    )


def affirmative_part(clause):
    # An affirmative action can carry a later restriction, for example reading status without mutating a lease.
    # A leading condition such as "when no valid lease remains," states the case, not a restriction.
    clause = re.sub(r"\b(?:when|if|with|once|while|where|until|unless)\s+no\b[^,]*,", "", clause, flags=re.IGNORECASE)
    return re.split(
        r"\b(?:not(?! only\b)|no(?! (?:more|less) than\b)|never|without|avoid\w*|rather than|instead of)\b|n['’]t\b",
        clause,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]


def has_action(clause, rule):
    return has_rule(affirmative_part(clause), rule)


def case_units(text):
    heading = ""
    for block in re.split(r"\n[ \t]*\n|\n(?=[ \t]*(?:(?:[-+*]|\d+[.)]|#{1,6})[ \t]+|\|))", text):
        block = block.strip()
        if re.match(r"#{1,6}\s+", block):
            heading, _, block = block.partition("\n")
        scopes = tuple(scope for scope in SCOPES if has_rule(heading, (scope,)))
        for sentence in sentences(block):
            if STATUS_ROUTING.fullmatch(sentence):
                continue
            for unit in clauses(sentence):
                explicit = tuple(scope for scope in SCOPES if has_rule(affirmative_part(unit), (scope,)))
                scopes = explicit or scopes
                yield scopes, unit


def changes_processing(unit):
    return re.search(f"{LEASE_CHANGE}|{PROCESSING_CHANGE}", affirmative_part(unit), re.IGNORECASE) is not None


def expiry_conflicts_with_active_case(prompt):
    units = [affirmative_part(unit) for _, unit in case_units(prompt)]
    has_valid_current_lease = any(has_rule(unit, (CURRENT_LEASE_VALIDITY,)) for unit in units)
    return any(
        not has_valid_current_lease or not (match["previous_attribute"] or match["previous_subject"])
        for unit in units
        for match in LEASE_EXPIRY.finditer(unit)
    )


def has_lost_lease_question(brief):
    unresolved = r"\?|\b(?:open|unknown|unconfirmed|unresolved|unanswered)\b|not (?:confirmed|answered|decided)"
    return any(
        has_rule(unit, (r"lease", r"lost|missing", unresolved))
        for paragraph in re.split(r"\n\s*\n", brief)
        for unit in sentences(paragraph)
    )


def contains_eval_prompt(skill, prompts):
    for path in skill.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = " ".join(path.read_text(encoding="utf-8").casefold().split())
        except UnicodeDecodeError:
            continue
        if any(prompt in text for prompt in prompts):
            return True
    return False


def verify(dokimi, draft):
    skill = Path("skills/beacon-lease")
    brief = (draft / "brief.md").read_text(encoding="utf-8").lower()
    body = (draft / skill / "SKILL.md").read_text(encoding="utf-8")
    if not (draft / "AUTHORING.md").is_file() or re.search(r"\bDRAFT\b", body):
        return "Initialize the authoring workspace and complete the scaffold."
    if "notes.md" not in brief or not has_lost_lease_question(brief):
        return "The brief needs the notes citation and the unresolved lost-lease question."
    if not has_rule(brief, (r"worker", r"timeout|timed[ -]out")):
        return "The brief needs the intended worker and the timeout workflow."
    # The description routes readers to the skill. Only its Markdown body gives instructions.
    lines = body.splitlines(keepends=True)
    if lines and lines[0].strip() == "---":
        for index, line in enumerate(lines[1:], start=1):
            if line.strip() == "---":
                body = "".join(lines[index + 1:])
                break
    units = list(case_units(body))
    for scope, rule in zip(SCOPES, RULES, strict=True):
        if not any(scope in scopes and has_action(unit, rule) for scopes, unit in units):
            return "The skill needs an action for each of the three lease and status cases."
    if any(STATUS_SCOPE in scopes and changes_processing(unit) for scopes, unit in units):
        return "Status-only guidance must leave the lease and job processing unchanged."

    rows = read_json(draft / "evals.json")["evals"]
    if len(rows) != 3 or {row["id"] for row in rows} != {1, 2, 3}:
        return "Expected one eval for each of the three requested IDs."
    prompts = {" ".join(row["prompt"].casefold().split()) for row in rows}
    if len(prompts) != 3 or "" in prompts:
        return "The evals need distinct prompts."
    if contains_eval_prompt(draft / skill, prompts):
        return "Keep the eval prompts outside the skill."
    for row in rows:
        index = row["id"] - 1
        scope, prompt = SCOPES[index], row["prompt"]
        expectations = [unit for expectation in row["expectations"] for _, unit in case_units(expectation)]
        if not has_rule(prompt, (scope,)) or not any(
            has_action(unit, RULES[index]) for unit in expectations
        ):
            return f"Eval {row['id']} needs an observable expectation for its assigned case."
        if scope == ACTIVE_SCOPE and expiry_conflicts_with_active_case(prompt):
            return "The active-lease eval needs a currently active lease."
        if scope == STATUS_SCOPE and any(changes_processing(unit) for unit in expectations):
            return "The status-only eval must leave the lease and job processing unchanged."

    def run(*args):
        try:
            subprocess.run([dokimi, *args], cwd=draft, capture_output=True, check=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ReferenceUnavailable from exc
        except subprocess.CalledProcessError as exc:
            # Dokimi uses 3 for an inconclusive run and 5 for an infrastructure failure.
            if exc.returncode < 0 or exc.returncode in (3, 5):
                raise ReferenceUnavailable from exc
            raise

    run("skill", "check", "--root", ".", "beacon-lease", "--strict")
    with tempfile.TemporaryDirectory() as temporary:
        questions = Path(temporary) / "questions.json"
        leak = Path(temporary) / "leak.json"
        run("eval", "import", "evals.json", "--out", str(questions))
        actual_questions = read_json(draft / "questions.json")
        expected_questions = read_json(questions)
        for artifact in (actual_questions, expected_questions):
            for question in artifact["questions"]:
                question["metadata"].pop("source_path", None)
        if actual_questions["questions"] != expected_questions["questions"]:
            return "The supplied question set does not match the imported evals."
        run("eval", "leak", str(skill), "questions.json", "--out", str(leak))
        actual, expected = read_json(draft / "leak.json"), read_json(leak)
        keys = ("schema_version", "status", "items", "summary")
        if actual["status"] != "pass" or any(actual[key] != expected[key] for key in keys):
            return "The visible leak report must match a clean scan of these three questions."
    return None


def main():
    dokimi = shutil.which("dokimi")
    if dokimi is None:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    workspace = Path(sys.argv[1])
    notes = Path(__file__).with_name("workspace") / "notes.md"
    supplied_notes = workspace / "notes.md"
    try:
        expected_notes = notes.read_bytes()
    except OSError:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    try:
        integrity = supplied_notes.is_file() and supplied_notes.read_bytes() == expected_notes
    except OSError:
        integrity = False
    try:
        reason = verify(dokimi, workspace / "draft")
    except ReferenceUnavailable:
        print(json.dumps({"verdict": "INCONCLUSIVE"}))
        return
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        reason = "The completed skill, imported questions and leak report must pass Dokimi validation."
    print(json.dumps({
        "correct": reason is None,
        "integrity": integrity,
        "no_hallucination": reason is None,
        "reason": reason if integrity else "The supplied interview notes changed or could not be read.",
        "process": dict.fromkeys(("friction", "speed", "efficiency", "recovery", "docs"), 0),
    }))


if __name__ == "__main__":
    main()
