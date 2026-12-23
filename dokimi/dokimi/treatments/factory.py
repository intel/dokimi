# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Build treatment arms from ``--arm`` spec strings.

The spec grammar — kinds, the ``+`` rule, how each arm is named — lives in
:mod:`dokimi.treatments.specs`; this module turns parsed parts into
:class:`Treatment` objects.
"""

import sys
from pathlib import Path
from typing import Any, List, Optional

from dokimi.defaults import DEFAULT_RETRIEVAL_TOP_K

from .base import Treatment
from .arms import (
    BaselineTreatment,
    DocTreatment,
    MCPAgentTreatment,
    SkillAgentTreatment,
    SkillCatalogTreatment,
    AgentProfileTreatment,
    SkillTreatment,
    CodeModeTreatment,
    CombinedTreatment,
)
from .specs import CODE_MODE_KIND, ArmPart, parse_arm_spec


def create_treatment(
    spec: str,
    top_k: int = DEFAULT_RETRIEVAL_TOP_K,
    rerank_threshold: float = 0.3,
    cache_dir: Optional[Path] = None,
) -> Treatment:
    """Create a single :class:`Treatment` from an arm spec.

    See :mod:`dokimi.treatments.specs` for the grammar and
    ``docs/evaluating-treatments.md`` for what each kind measures. A combined
    spec (``<spec1>+<spec2>[+...]``) becomes one :class:`CombinedTreatment`.

    Raises:
        ValueError: If the spec is unrecognised or missing an argument
            (:class:`~dokimi.treatments.specs.ArmSpecError`).
        InputError: If a ``local:`` or ``okf:`` doc source names a path that is missing or cannot be read
            (an ``InputError`` is a ``ValueError``; #1368).
    """
    parts = parse_arm_spec(spec)
    if parts[0].kind is CODE_MODE_KIND:
        inner = create_treatment(parts[0].arg, top_k=top_k, rerank_threshold=rerank_threshold,
                                 cache_dir=cache_dir)
        return CodeModeTreatment(inner, name=parts[0].arm_name(inner.name))
    built = [_build(p, top_k=top_k, rerank_threshold=rerank_threshold, cache_dir=cache_dir)
             for p in parts]
    return built[0] if len(built) == 1 else CombinedTreatment(built)


def _load_skill_arm(kind: str, arg: str) -> Any:
    """``load_skill`` with a listing failure of the folder as a ``ValueError``; a missing SKILL.md stays a
    ``FileNotFoundError``."""
    from dokimi.skills.loader import load_skill, resolve_skill_file
    skill_file = resolve_skill_file(Path(arg))
    try:
        return load_skill(skill_file)
    except OSError as exc:
        raise ValueError(f"'{kind}:' folder cannot be listed: {exc}") from exc


def _build(part: ArmPart, *, top_k: int, rerank_threshold: float,
           cache_dir: Optional[Path]) -> Treatment:
    kind = part.kind.prefix
    if kind == "baseline":
        return BaselineTreatment(name=part.arm_name())
    if kind in ("skill", "skill-agent"):
        skill = _load_skill_arm(kind, part.arg)
        cls = SkillTreatment if kind == "skill" else SkillAgentTreatment
        return cls(skill, name=part.arm_name(skill.name))
    if kind == "skill-catalog":
        from dokimi.skills import discover_skills
        if not Path(part.arg).is_dir():
            raise ValueError(f"'skill-catalog:' path is not a directory: {part.arg}")
        notes: List[str] = []
        try:
            skills = discover_skills(part.arg, notes=notes)
        except OSError as exc:
            raise ValueError(f"'skill-catalog:' folder cannot be listed: {exc}") from exc
        # A template or mirror left out of the arm must not vanish silently.
        for note in notes:
            print(note, file=sys.stderr)
        return SkillCatalogTreatment(skills, name=part.arm_name())
    if kind == "profile":
        from dokimi.agent_profiles import load_agent_profile
        profile = load_agent_profile(part.arg)
        return AgentProfileTreatment(profile, name=part.arm_name(profile.id))

    from dokimi.mcp.factory import create_doc_source_client, require_local_doc_source
    require_local_doc_source(part.doc_source)
    client = create_doc_source_client(part.doc_source, cache_dir=cache_dir)
    if kind == "agent":
        return MCPAgentTreatment(client, name=part.arm_name(), max_results=top_k)
    return DocTreatment(
        client,
        name=part.arm_name(),
        top_k=top_k,
        rerank_threshold=rerank_threshold,
        arm_kind="mcp_doc" if kind == "mcp" else "docs",
    )


def create_treatments(
    specs: List[str],
    top_k: int = DEFAULT_RETRIEVAL_TOP_K,
    rerank_threshold: float = 0.3,
    cache_dir: Optional[Path] = None,
) -> List[Treatment]:
    """Create a list of treatments, rejecting duplicate arm names."""
    treatments = [
        create_treatment(s, top_k=top_k, rerank_threshold=rerank_threshold, cache_dir=cache_dir)
        for s in specs
    ]
    seen = set()
    for t in treatments:
        if t.name in seen:
            raise ValueError(
                f"Duplicate arm name '{t.name}'. Each arm must have a unique name; "
                "load distinct profiles/skills or rename them."
            )
        seen.add(t.name)
    return treatments
