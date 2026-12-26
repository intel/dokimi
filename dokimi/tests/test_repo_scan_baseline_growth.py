# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The work #2201 adds to ``repo scan --baseline`` grows linearly with the claims, and keeps what it pairs."""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

import pytest

from dokimi.repos.l0.claim import Claim
from dokimi.repos.l0.config import apply_baseline
from dokimi.repos.l0.declined import KEY, hand_over
from dokimi.repos.l0.lost_claims import _paired, _shift
from tests.growth_timing import GROWTH_LIMIT, growth


def _claim(line: int, file: str = "AGENTS.md", status: str = "ok", kind: str = "script_path", **extra) -> dict:
    return {"file": file, "line": line, "kind": kind, "claim": "tool", "status": status, "source": "framework", "why": "w", **extra}


def _note(line: int, file: str = "AGENTS.md") -> dict:
    return {**_claim(line, file, "unresolved"), "before": 0}


def _report(claims: list[dict], files: list[str]) -> dict:
    """A report of ``claims`` with counts of its own, so that a call may change it."""
    def table(rows: list[dict]) -> dict:
        found = Counter(c["status"].split("_")[0] for c in rows)
        return {"ok": found["ok"], "unresolved": found["unresolved"], "fail": found["fail"], "total": len(rows)}

    groups = {}
    for name, field in (("by_kind", "kind"), ("by_file", "file")):
        rows: dict[str, list[dict]] = {}
        for c in claims:
            rows.setdefault(c[field], []).append(c)
        groups[name] = {group: table(held) for group, held in sorted(rows.items())}
    return {"files": files, "claims": [dict(c) for c in claims], "counts": table(claims), "by_source": {"framework": table(claims)}, **groups}


def _unchanged(n: int):
    """``n`` mentions of one claim that resolves, before and now."""
    old = [_claim(i, match="tool.py") for i in range(1, n + 1)]
    return old, old, []


def _moved_mention(n: int):
    """``n`` mentions of one deleted module, the last moved down: no shift of the baseline's lines fits the head's."""
    return [_claim(i, match="tool.py") for i in range(1, n + 1)], [], [_note(i) for i in [*range(1, n), n + 4]]


def _many_files(n: int):
    """One deleted module named once in each of ``n`` guidance files."""
    files = [f"d{i:06}/AGENTS.md" for i in range(n)]
    return [_claim(1, f, match="tool.py") for f in files], [], [_note(1, f) for f in files]


@pytest.mark.parametrize(("shape", "new"), [(_unchanged, 0), (_moved_mention, 1), (_many_files, 1)])
def test_the_baseline_pairing_is_linear_in_the_claims(shape, new):
    def timed(n: int):
        old, claims, notes = shape(n)
        files = sorted({c["file"] for c in old})
        tree = [*files, *(["tool.py"] if claims else [])]
        return lambda: apply_baseline(_report(claims, files), {"claims": old}, "b", files=tree, declined=notes)["new"]

    ratio, found = growth(timed, 500)
    # every mention put back is new (`_unchanged` puts none back)
    assert ratio < GROWTH_LIMIT and found == new * 8000


def test_pairing_many_mentions_of_one_key_copies_none_of_the_baseline_list():
    def timed(n: int):
        claims, baseline = [{"n": i} for i in range(n)], {"claims": [{"old": i} for i in range(n)]}
        return lambda: list(_paired(claims, baseline, lambda _c: ("f", "tool", "path")))

    ratio, pairs = growth(timed, 2000)
    assert ratio < GROWTH_LIMIT and pairs == [({"n": i}, {"old": i}) for i in range(32000)]


@pytest.mark.parametrize("per_line", [1, None], ids=["a-claim-on-each-line", "every-claim-on-one-line"])
def test_the_notes_are_handed_over_in_linear_time(per_line):
    def timed(n: int):
        claims = [Claim("AGENTS.md", i // (per_line or n), "path", f"f{i}", "ok", "w") for i in range(n)]
        notes = [(i + 1, Claim("AGENTS.md", i // (per_line or n), "script_path", "tool", "unresolved", "w"), ()) for i in range(n)]
        scan = SimpleNamespace(claims=claims, cached=lambda key, *_: notes if key == KEY else None)

        def call() -> list[int]:
            wanted: list[dict] = []
            hand_over(scan, wanted, lambda _c: False)
            return [w["before"] for w in wanted]

        return call

    ratio, before = growth(timed, 500)
    assert ratio < GROWTH_LIMIT and before == ([1] * 8000 if per_line else list(range(1, 8001)))


def test_a_note_counts_the_claims_before_it_on_its_line_that_the_report_keeps():
    claims = [Claim(file, line, "path", name, "ok", "w") for file, line, name in
              [("A.md", 1, "kept"), ("B.md", 1, "kept"), ("A.md", 1, "replaced"), ("A.md", 2, "kept"), ("A.md", 1, "kept"), ("A.md", 1, "kept")]]
    note = Claim("A.md", 1, "script_path", "tool", "unresolved", "w")
    scan = SimpleNamespace(claims=claims, cached=lambda key, *_: [(0, note, ()), (5, note, ()), (6, note, ())])
    wanted: list[dict] = []
    hand_over(scan, wanted, lambda c: c["claim"] == "replaced")
    assert [w["before"] for w in wanted] == [0, 2, 3]


@pytest.mark.parametrize(("old", "here", "shift"), [
    ({5: 1}, {5: 1, 9: 1}, 0),
    ({5: 1}, {3: 1, 9: 1}, -2),
    ({5: 1}, {3: 1, 7: 1}, -2),
    ({5: 1}, {4: 1, 7: 1}, -1),
    ({5: 1}, {1: 1, 8: 1}, 3),
    ({1: 1, 3: 1}, {4: 1, 6: 1, 7: 1}, 3),
    ({1: 2}, {3: 1, 9: 2}, 8),
    ({1: 1, 2: 1}, {4: 1, 6: 1}, None),
    ({1: 1, 9: 1}, {4: 1}, None),
    ({10**12: 1}, {3: 1}, 3 - 10**12),  # a baseline is a file: its line numbers size nothing here
    ({1: 1, 10**12: 1}, {3: 1}, None),
])
def test_the_shift_is_the_nearest_one_that_holds_every_baseline_line(old, here, shift):
    assert _shift(Counter(old), Counter(here)) == shift


@pytest.mark.parametrize("line", [1, 1.0, 1e300, 1.5, float("inf"), "1", None, [1]], ids=repr)
def test_a_baseline_line_of_any_shape_pairs_without_a_traceback(line):
    payload = _report([], ["AGENTS.md"])
    block = apply_baseline(payload, {"claims": [{**_claim(1, match="tool.py"), "line": line}]}, "b", files=["AGENTS.md"], declined=[_note(1)])
    assert block["new"] == 1 and [c["status"] for c in payload["claims"]] == ["fail_regressed"]


def test_a_whole_float_line_of_the_baseline_reads_as_its_number():
    old = [{**_claim(5, match="tool.py"), "line": 5.0}]
    notes = [_note(1), _note(5)]  # the first is a mention the baseline does not have: it takes no place
    payload = _report([], ["AGENTS.md"])
    apply_baseline(payload, {"claims": old}, "b", files=["AGENTS.md"], declined=notes)
    assert [c["line"] for c in payload["claims"]] == [5]


def test_a_baseline_with_no_claim_list_puts_nothing_back():
    payload = _report([], ["AGENTS.md"])
    assert apply_baseline(payload, {"claims": None}, "b", files=["AGENTS.md"], declined=[_note(1)])["new"] == 0 and payload["claims"] == []


def test_a_line_counts_each_mention_once_when_the_shift_of_a_key_is_sought():
    old = [_claim(1, match="tool.py"), _claim(1, match="tool.py")]
    payload = _report([], ["AGENTS.md"])
    apply_baseline(payload, {"claims": old}, "b", files=["AGENTS.md"], declined=[_note(1), _note(3), _note(3)])
    assert [c["line"] for c in payload["claims"]] == [3, 3]  # only line 3 holds both claims of line 1


def test_a_claim_of_the_head_takes_one_place_of_its_line():
    kept = _claim(1, match="sub/tool.py")
    payload = _report([kept], ["AGENTS.md"])
    apply_baseline(payload, {"claims": [kept, _claim(1, match="tool.py")]}, "b", files=["AGENTS.md", "sub/tool.py"], declined=[{**_note(1), "before": 1}])
    assert [c["match"] for c in payload["claims"]] == ["sub/tool.py", "tool.py"]


def test_a_mention_that_tried_a_file_takes_one_place_of_its_line():
    old = [_claim(1, match="tool.py"), _claim(1, match="sub/tool.py")]
    payload = _report([], ["AGENTS.md"])
    apply_baseline(payload, {"claims": old}, "b", files=["AGENTS.md"], declined=[{**_note(1), "paths": ("tool.py",)}, _note(1)])
    assert [c["match"] for c in payload["claims"]] == ["tool.py", "sub/tool.py"]


def test_the_groups_of_the_claims_put_back_are_in_their_sorted_places():
    old = [_claim(1, f, match="tool.py") for f in ("a/AGENTS.md", "c/AGENTS.md")]
    kept = _claim(1, "b/AGENTS.md", kind="path", claim="keep.txt")
    files = ["a/AGENTS.md", "b/AGENTS.md", "c/AGENTS.md"]
    payload = _report([kept], files)
    apply_baseline(payload, {"claims": [*old, kept]}, "b", files=[*files, "keep.txt"], declined=[_note(1, "a/AGENTS.md"), _note(1, "c/AGENTS.md")])
    assert list(payload["by_file"]) == files and list(payload["by_kind"]) == ["path", "script_path"]
