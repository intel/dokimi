# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Eval prompts that name their own skill, and the implicit queries derived from them.

A skill-creator ``evals/evals.json`` whose prompts say "Use $my-skill to ..." scores what the
skill's content does once it is loaded, but never whether the agent loads it: the prompt hands
the agent the answer. :func:`eval_naming_findings` reports such a set on ``catalog check``
(``evals-name-skill``), and :func:`derive_queries` strips the name and its lead-in so the same
prompts can probe triggering (``eval triggers derive``). Both are free: no model is called.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .findings import Finding

CODE = "evals-name-skill"
EVALS_FILE = Path("evals") / "evals.json"


def _variants(name: str) -> list[str]:
    """The ways a prompt spells the skill: ``my-skill``, ``my skill``, ``my_skill``."""
    base = name.strip().lower()
    return sorted({base, base.replace("-", " "), base.replace("_", " "), base.replace("_", "-")})


_SKILL_WORD = r"(?:\s+(?:agent\s+)?skills?\b)"
_QUOTE = "[`\"\u201c\u201d]?"


def _mention(name: str) -> str:
    """A regex for one mention of *name*, with its ``skill`` suffix and any quotes around it.

    A mention is the name with a ``$``/``/``/``@`` sigil, or followed by the word ``skill``; a
    name written as one token (``pdf``, ``my-skill``, ``my_skill``) is a bare mention only when
    it has a hyphen or underscore. A sigil must start a token, so a path or URL (``https://x.org/pdf``,
    ``docs/pdf``) is no mention. A single word (``pdf``) and a spaced phrase (``brand
    guidelines``) are otherwise just words of the task. Whole words only.
    """
    def core(variants: list[str], sep: str = r"[\s_-]+", guard: str = "") -> str:
        alts = "|".join(re.escape(v).replace(r"\ ", sep) for v in variants)
        return rf"{_QUOTE}{guard}(?<![\w-])(?:{alts})(?![\w-]){_QUOTE}"

    every = core(_variants(name))
    # A sigil starts a token: ``https://x.org/pdf``, ``docs/pdf`` and ``/pdf/a.md`` are paths.
    sigil = rf"{_QUOTE}(?<![\w/.:~\\-])[$/@]{every}(?![/\\]|\.\w)"
    # ``Open https://x.org/pdf skill docs``: the name ends a path, so ``skill`` after it is no suffix.
    unpathed = core(_variants(name), guard=r"(?<![/\\.:~])")
    marked = rf"(?:{sigil}(?:{_SKILL_WORD})?|{unpathed}{_SKILL_WORD})"
    if re.search(r"[_-]", name):  # ``my-skill``, ``my_skill``: a bare mention too, unlike ``my skill``
        joined = core(_variants(name), r"[_-]+")
        bare = rf"{_QUOTE}(?<![\w/.:~\\-])[$/@]{joined}(?![/\\]|\.\w)|{_QUOTE}(?<![/\\.:~$@]){joined}(?![/\\]|\.\w)"
        return rf"(?:{marked}|(?:{bare})(?:{_SKILL_WORD})?)"
    return marked


def names_skill(text: str, name: str) -> bool:
    """Whether *text* names the skill *name* (case-insensitive, whole words)."""
    return bool(name.strip()) and re.search(_mention(name), text, re.IGNORECASE) is not None


_VERBS = r"use|using|invoke|invoking|run|apply|applying|call|load|with|via|through"
_VERB = rf"(?:please\s+)?(?:{_VERBS})"
_CONNECTOR = r"(?:to|in\s+order\s+to|and(?:\s+then)?|for)\b"
_FILLER = r"(?:[,;.]\s*|\b(?:first|then|next|also|now)\b[\s,]*)"


def _unstrippable(text: str, mention: str) -> bool:
    """Whether removing the invocation would invert or break the request, so it is left as written.

    ``Do not use $x for this`` and ``without using $x`` ask for the opposite of an invocation;
    ``First, run $x on the log`` leaves ``on the log`` with no verb. Such a prompt keeps its name,
    so ``derive`` counts it as still naming the skill for the author to edit by hand.
    """
    negated = rf"(?:\bnot|\bnever|\bwithout|n't)\s+(?:(?:please|ever|just)\s+)?(?:(?:{_VERBS})\s+)?(?:the\s+)?{mention}"
    orphaned = rf"{_FILLER}(?:{_VERBS})\s+(?:the\s+)?{mention}\s+(?:on|against|over)\b"
    return any(re.search(rx, text, re.IGNORECASE) for rx in (negated, orphaned))


def _drop_tail(match: "re.Match[str]", text: str) -> str:
    """Replacement for a removed ``use $x``: nothing, but a sentence end the removal doubled goes too."""
    before, after = text[:match.start()][-1:], text[match.end():][:1]
    if before in (".", "!", "?") and after == "." and text[match.end():][1:2] in ("", " ", "\n"):
        return "\0"  # marker for the doubled stop; removed below
    return ""


def strip_skill_name(text: str, name: str) -> str:
    """*text* with every mention of the skill and its lead-in removed.

    ``Use $my-skill to add a test`` -> ``Add a test``; ``Fix the build using the my-skill skill.``
    -> ``Fix the build.``; ``Can you use $my-skill to fix it?`` -> ``Can you fix it?``. The
    connector after the invocation (``to``, ``and``, ``for``) goes with it. A negated invocation
    (``Do not use $x``) or one whose object would be orphaned (``First, run $x on the log``) is
    returned as written, still naming the skill.
    """
    mention = _mention(name)
    if _unstrippable(text, mention):
        return text.strip()
    lead = rf"^\s*{_VERB}\s+(?:the\s+)?{mention}\s*(?:{_CONNECTOR}\s*|[,:;.-]\s*|$)"
    out = re.sub(lead, "", text, flags=re.IGNORECASE)  # anchored at ^: one match at most
    tail = rf"[\s,]*\b(?:{_VERBS})\s+(?:the\s+)?{mention}(?:\s+{_CONNECTOR})?"
    out = re.sub(tail, lambda m: _drop_tail(m, out), out, flags=re.IGNORECASE).replace("\0.", "")
    out = re.sub(rf"(?:the\s+)?{mention}", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+([,;:!?]|\.(?![.\w/]))", r"\1", re.sub(r"[ \t]{2,}", " ", out)).strip(" ,;:-")
    if not any(ch.isalnum() for ch in out):  # only punctuation left (``Use $x!``): no request remains
        return ""
    return out[:1].upper() + out[1:]


@dataclass
class EvalSet:
    """The prompts of one ``evals.json`` and the skill it is for."""

    path: Path
    skill: str
    prompts: list[tuple[str, str]]  # (eval id, prompt)

    @property
    def named(self) -> list[tuple[str, str]]:
        return [(i, p) for i, p in self.prompts if names_skill(p, self.skill)]


def read_eval_set(path: Path, skill: Optional[str] = None) -> EvalSet:
    """Read a skill-creator ``evals.json`` (or a skill directory holding ``evals/evals.json``).

    The skill is *skill*, else the file's ``skill_name``, else the directory above ``evals/``.
    Raises ``ValueError`` when the file is not an evals.json or names no skill.
    """
    path = Path(path)
    if path.is_dir():
        path = path / EVALS_FILE
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"{path}: cannot read an evals.json ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("evals"), list):
        raise ValueError(f"{path}: not a skill-creator evals.json (no `evals` list)")
    parent = path.resolve().parent
    name = skill or str(data.get("skill_name") or "").strip() or (
        parent.parent.name if parent.name == "evals" else "")
    if not name:
        raise ValueError(f"{path}: no skill_name and no <skill>/evals/ directory; cannot tell which skill it tests")
    prompts = [(str(row.get("id", i)), row["prompt"]) for i, row in enumerate(data["evals"])
               if isinstance(row, dict) and isinstance(row.get("prompt"), str) and row["prompt"].strip()]
    return EvalSet(path=path, skill=name, prompts=prompts)


def eval_naming_findings(skill_dir: Path, name: str) -> list[Finding]:
    """``evals-name-skill`` when most prompts of the skill's ``evals/evals.json`` name the skill.

    A set where a few prompts name it still tests triggering with the rest, so the warning fires
    only when more than half do; the message gives the count. A missing or unreadable file, a
    symlink (of the file or of its ``evals`` directory) and a file over a megabyte give no finding (the eval commands report the first two).
    """
    from .content_checks import MAX_BYTES

    path = Path(skill_dir) / EVALS_FILE
    try:  # a link (the file or its ``evals`` directory) could point outside the checkout
        if (path.is_symlink() or path.parent.is_symlink() or not path.is_file()
                or not path.resolve().is_relative_to(Path(skill_dir).resolve())
                or path.stat().st_size > MAX_BYTES):  # and a huge file is not read whole
            return []
    except OSError:
        return []
    try:
        evals = read_eval_set(path, skill=name)
    except ValueError:
        return []
    named, total = len(evals.named), len(evals.prompts)
    if named * 2 <= total:  # an empty set (0 <= 0) gives no finding
        return []
    return [Finding("warn", CODE,
                    f"{named} of {total} eval prompts in {EVALS_FILE.as_posix()} name the skill; they test "
                    "explicit invocation only, never whether it triggers. `dokimi eval triggers derive` "
                    "writes the same prompts with the name stripped (free, no model)",
                    path=EVALS_FILE.as_posix())]


def derive_queries(evals: EvalSet) -> list[dict[str, Any]]:
    """One implicit query per prompt: ``id``, ``text`` (name stripped), ``source_text``, ``stripped``.

    ``stripped`` is False for a prompt that did not name the skill or that the stripper left as written; a prompt
    that still names it after stripping (a spelling the stripper does not know) has ``still_named``.
    A prompt that is nothing but the invocation keeps its row with an empty ``text``, so the
    caller can report it rather than lose it.
    """
    rows = []
    for eid, prompt in evals.prompts:
        named = names_skill(prompt, evals.skill)
        text = strip_skill_name(prompt, evals.skill) if named else prompt
        rewritten = named and text.strip() != prompt.strip()
        rows.append({"id": f"{evals.skill}-{eid}", "text": text, "source_text": prompt, "stripped": rewritten,
                     "still_named": names_skill(text, evals.skill)})
    return rows
