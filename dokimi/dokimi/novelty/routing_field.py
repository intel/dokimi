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

    A skill at another path can compete when its visible card differs from the gold card.
    The selector cannot distinguish any two files with identical visible cards.

    Raises:
        RoutingInputError: No competitors, a file given twice, or indistinguishable cards.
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

    if any(candidate.card == gold.card for candidate in competitors):
        raise RoutingInputError(
            f"`{gold.name}` has an identical routing card in --competitors; the selector only sees "
            "the name and description. Drop that competitor or give it a distinct description."
        )

    cards = Counter(candidate.card for candidate in competitors)
    repeated_cards = sorted({candidate.name for candidate in competitors if cards[candidate.card] > 1})
    if repeated_cards:
        names = ", ".join(f"`{name}`" for name in repeated_cards)
        raise RoutingInputError(
            f"--competitors gives {names} an identical routing card; the selector only sees "
            "the name and description. Keep one file per card or give each a distinct description."
        )
