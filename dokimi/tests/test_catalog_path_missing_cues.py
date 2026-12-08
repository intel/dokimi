# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""external-content.md, ``path-missing``: which output cues skip a path, which line a finding points at, and a
sibling target that leaves its skill."""

from __future__ import annotations

import pytest

from dokimi.external import read_skill_manifest, review_skills
from tests.test_catalog_path_missing import _path_findings, _review
from tests.test_catalog_validate import _skill


@pytest.mark.parametrize("body", [
    "The runner never generates `resources/plan.json`; the bundle must provide it.\n",
    "Do not write `resources/plan.json`; it is a required checked-in input.\n",
    "The tool doesn't emit `resources/plan.json`, so ship it.\n",
    "It no longer writes `resources/plan.json`; keep the bundled copy.\n",
    "## What the runner emits\n`resources/plan.json` is a required input for the next step.\n",
    "The runner never\ngenerates `resources/plan.json`; the bundle must provide it.\n",
    "The runner never  generates `resources/plan.json`; the bundle must provide it.\n",
    "The runner cannot write `resources/plan.json`; ship it.\n",
], ids=["never", "do-not", "doesnt", "no-longer", "heading", "wrapped-never", "two-spaces", "cannot"])
def test_a_negated_or_heading_cue_does_not_skip_the_path(tmp_path, body):
    """A negated output verb declares no output, and a heading is a block of its own: the path is still an input."""
    review, _ = _review(tmp_path, body)
    [finding] = _path_findings(review)
    assert "'resources/plan.json'" in finding.message


def test_the_finding_points_at_the_checked_mention_not_a_link_label(tmp_path):
    """The label of ``[`templates/ledger.md`](../templates/ledger.md)`` describes the link; the line to fix is the
    later instruction that needs the file."""
    review, _ = _review(tmp_path, "[`templates/ledger.md`](../templates/ledger.md)\n\nRead `templates/ledger.md` locally.\n")
    [finding] = _path_findings(review)
    assert finding.line == 7


@pytest.mark.parametrize(("body", "line"), [
    ("[`templates/ledger.md`][shared]\n\n[shared]: https://example.com/ledger\n\nRead `templates/ledger.md` locally.\n", 9),
    ("[`templates/ledger.md`](\nhttps://example.com/ledger)\n\nRead `templates/ledger.md` locally.\n", 8),
    ("[remote\n`templates/ledger.md`](https://example.com/ledger)\n\nRead `templates/ledger.md` locally.\n", 8),
], ids=["reference", "wrapped-destination", "wrapped-label"])
def test_the_finding_line_reads_labels_as_the_whole_body_does(tmp_path, body, line):
    """A URL label is known only from the definition below it or the destination on the next line: the line is
    still the later instruction."""
    review, _ = _review(tmp_path, body)
    [finding] = _path_findings(review)
    assert finding.line == line and "'templates/ledger.md'" in finding.message


def test_a_sibling_target_that_leaves_the_sibling_is_missing_even_with_a_local_copy(tmp_path):
    """The named sibling is verified, so its target is checked there; a symlink out of it is not followed."""
    root = tmp_path / "skills"
    here = _skill(root, "router", name="router", body="Use the `engine` skill's `references/types.md`.\n")
    (here / "references").mkdir()
    (here / "references/types.md").write_text("## Local\n", encoding="utf-8")
    other = _skill(root, "engine", name="engine")
    (other / "references").mkdir()
    (tmp_path / "types.md").write_text("## Outside\n", encoding="utf-8")
    (other / "references/types.md").symlink_to(tmp_path / "types.md")
    entries = read_skill_manifest(tmp_path)
    review = next(r for e, r in zip(entries, review_skills(entries), strict=True) if e.name == "router")
    [finding] = _path_findings(review)
    assert "referenced sibling skill 'engine'" in finding.message and finding.line == 5


def test_an_unclosed_html_comment_does_not_stop_the_check(tmp_path):
    """An HTML comment that never closes runs to the end of the body; the path above it is still reported."""
    review, _ = _review(tmp_path, "Run `scripts/missing.py`.\n\n<!-- see [`scripts/b.py`](https://x.org/b.py)\n")
    [finding] = _path_findings(review)
    assert finding.line == 5 and "'scripts/missing.py'" in finding.message
