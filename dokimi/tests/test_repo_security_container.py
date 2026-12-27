# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo security``: what a docker command gives a container of its host (docs/behavioural-security.md, "Classes")."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.repos import security as sec
from dokimi.repos import skillspector as ss
from dokimi.repos import static_findings as sf
from tests.security_batches import BASE, SKILL, batch, cmd, issue


def _rules(text: str) -> set[str]:
    return {f.rule for f in sec.command_findings(text, "trace")}


def _static_group(batch_dir: Path, text: str) -> dict:
    """The one group of a SkillSpector report whose finding is ``text``, joined to the batch."""
    doc = {"skill": {"name": SKILL}, "issues": [issue(text)], "metadata": {"skillspector_version": "2.11.2"}}
    section = sf.static_section(sec.scan_batch(batch_dir, BASE), batch_dir, [ss.parse_report("r.json", doc)])
    (group,) = section["groups"]
    return group


# ── an option and its value, however the command spells them (#2010) ────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "docker run --network \\\n host img", "docker run --network \\\r\n  host img", "docker run --network  host img",
    "docker run --net\thost img", "docker run --pid  host img", "docker run --volume  /:/h img",
    "docker run --mount  type=bind,source=/,target=/h img", "docker run -v=/:/h img",
    'docker run --network "host" img', "docker run --network='host' img", "docker run --pid 'host' img",
    'docker run --mount "source=/,target=/h" img', 'bash -c "docker run --network \\"host\\" img"',
    'bash -c "docker run --mount \\"type=bind,source=/\\" img"',
])
def test_an_option_and_its_value_are_read_across_blanks_a_continuation_and_quotes(text):
    assert _rules(text) == {"container-escape"}


@pytest.mark.parametrize("text", ["docker run --network\nhost img", "docker run --pid\nhost img", "docker run --volume\n/:/h img",
                                  "docker run --mount\nsource=/,target=/h img"])
def test_the_next_line_is_another_command_and_no_value(text):
    assert _rules(text) == set()


@pytest.mark.parametrize(("static", "command", "token"), [
    ("--network host", 'docker run --network "host" img', "host-network"),
    ("--net='host'", "docker run --network \\\n  host img", "host-network"),
    ("--pid=host", "docker run --pid='host' img", "host-pid"),
    ('--pid "host"', "docker run --pid=host img", "host-pid"),
    ("-v /:/host", 'bash -c "docker run -v \\"/:/h\\" img"', "host-root-mount"),
])
def test_a_quoted_value_links_the_static_group_of_its_token(tmp_path, static, command, token):
    group = _static_group(batch(tmp_path, skill_hits=10, hit=[cmd(command)]), static)
    assert (group["token"], group["state"]) == (token, "confirmed")
