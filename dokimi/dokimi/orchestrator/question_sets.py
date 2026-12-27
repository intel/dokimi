# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The question sets a run reads and hashes: the questions.v2 records, the set hash and the path rule."""

import hashlib
from pathlib import Path
from typing import Any, Dict, List, Optional

from dokimi.artifacts import ArtifactValidationError
from dokimi.files import InputError


class RefusedQuestionSet(InputError, ArtifactValidationError):
    """A set refused from a flag: exit 2 on the command line, still the schema refusal to a Python caller."""


def resolve_questions_from_path(questions_from: Path, product_slug: str) -> Path:
    """Resolve a --questions-from file or run directory for a target slug."""
    qf = Path(questions_from)
    if qf.is_dir():
        qf = qf / "questions" / f"{product_slug}.json"
    return qf


def compute_question_set_hash(questions: List[Dict[str, Any]]) -> str:
    """Return 12-char SHA-256 prefix over sorted question texts + ids."""
    fingerprints = sorted(
        f"{q.get('id', '')}:{q.get('question', q.get('question_text', q.get('text', '')))}"
        for q in questions
    )
    raw = "\n".join(fingerprints).encode("utf-8", "surrogatepass")  # a `\ud800` JSON escape loads as a lone surrogate
    return hashlib.sha256(raw).hexdigest()[:12]


def load_questions_payload(path: Path, flag: Optional[str] = None) -> List[Dict[str, Any]]:
    """The records of the question set at ``path``, in the questions.v2 shape.

    :func:`dokimi.questions.artifact.load_questions` reads it: v1, v2, a bare list, or a legacy
    shape (logged once); a set still invalid after that raises ``ArtifactValidationError`` (a
    ``ValueError``) naming the record. ``flag`` is the option ``path`` came from: a file that is
    not UTF-8 or JSON then raises ``InputError`` ``<flag> <path>: <reason>``, and a refused set
    :class:`RefusedQuestionSet`, an ``InputError`` too. ``path`` is not written.
    """
    from dokimi.questions.artifact import load_questions

    try:
        return load_questions(path, flag=flag).questions
    except ArtifactValidationError as exc:
        if flag is None:
            raise
        raise RefusedQuestionSet(f"{flag}: {exc}") from exc
