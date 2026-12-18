# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Candidate cards and file identity for skill routing."""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass

from dokimi.files import InputError


@dataclass
class Candidate:
    """One selectable artifact, as the selector sees it.

    ``path`` is the file it was read from (``""`` for a text artifact). Two candidates can share
    a ``name`` when they are two copies of one skill; their paths tell them apart.
    """

    name: str
    description: str
    path: str = ""

    @property
    def card(self) -> str:
        """The text a tool schema exposes: name plus one-line description, nothing else."""
        return f"{self.name} {self.description}".strip()


class RoutingInputError(InputError):
    """A competitor field or query file in which selection is not a measurement."""


def _identity(candidate: Candidate) -> tuple[int, int] | tuple[str, str]:
    if not candidate.path:
        return "name", candidate.name
    try:
        info = os.stat(candidate.path)
    except OSError:
        # A constructed candidate may refer to an unavailable file.
        pass
    else:
        if info.st_ino:
            return info.st_dev, info.st_ino
    return "path", os.path.normcase(os.path.realpath(candidate.path))


def check_field(gold: Candidate, competitors: list[Candidate]) -> None:
    """Refuse a competitor field in which selection is not a measurement.

    A competitor is one file: a copy of the skill under test under another path is a competitor
    of its own, and only the same file twice (or the same file as the gold card) is refused.

    Raises:
        RoutingInputError: No competitors (that measures whether the model uses a tool at
            all); the artifact's own file among its competitors (the tie break puts the gold
            card last, so it scores 0 against itself); a competitor file given twice (counted
            twice in "vs N competitors", and splitting the lexical tie-break between two copies
            of one card, so the rates describe a different field).
    """
    if not competitors:
        raise RoutingInputError(
            "routing needs competitors (--competitors, or --against for a skill's siblings): "
            "selecting from one candidate measures whether the model will use a tool at all, "
            "not whether this artifact wins"
        )
    identities = [(_identity(candidate), candidate.name) for candidate in competitors]
    gold_identity = _identity(gold)
    if any(identity == gold_identity for identity, _ in identities):
        raise RoutingInputError(
            f"`{gold.name}` appears in --competitors as well as the skill under test; selection "
            "against itself is not a measurement. Drop it from the competitor list."
        )
    counts = Counter(identity for identity, _ in identities)
    repeated = sorted({name for identity, name in identities if counts[identity] > 1})
    if repeated:
        raise RoutingInputError(f"--competitors names {', '.join(f'`{n}`' for n in repeated)} "
                                "more than once; pass each competitor once")
