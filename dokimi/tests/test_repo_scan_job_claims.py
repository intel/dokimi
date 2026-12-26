# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2089 (#2091): a workflow job the guidance names is a ``job`` claim, so renaming the job fails the scan.

Contract: repo-evaluation-contract.md, section 8, "A workflow job a line names is a `job` claim".
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from dokimi.repos.l0.markdown import split
from dokimi.repos.l0.next_to import placed
from tests import deep_yaml
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.scan_toml_helpers import scan, write_tree

CI = ".github/workflows/ci.yml"
OTHER = ".github/workflows/other.yml"
GUIDANCE = ("name: CI\non: [pull_request]\njobs:\n  guidance:\n    name: Agent guidance\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - run: echo ok\n")
RENAMED = GUIDANCE.replace("Agent guidance", "Guidance")
FULL_LINE = "The `Agent guidance` job of `.github/workflows/ci.yml` is the check branch protection requires.\n"
SHORT_LINE = "The workflow's `Agent guidance` job is required.\n"


def _jobs(capsys, root: Path, *flags: str) -> tuple[int, list[tuple[str, str, str]]]:
    """The exit code of a gated scan, and ``(claim, status, why)`` of each job claim."""
    code, doc = scan(capsys, root, None, "--fail-on", "fail", *flags)
    return code, [(c["claim"], c["status"], c["why"]) for c in doc["data"]["claims"] if c["kind"] == "job"]


def _one(capsys, tmp_path: Path, text: str, files: dict[str, str] | None = None) -> list[tuple[str, str, str]]:
    return _jobs(capsys, write_tree(tmp_path / "r", {"AGENTS.md": text, **(files or {CI: GUIDANCE})}))[1]


def _named(*jobs: str) -> str:
    """A workflow with one job per ``id: name``, the first name on line 3."""
    return "jobs:\n" + "".join(f"  {j.split(': ')[0]}:\n    name: {j.split(': ', 1)[1]}\n" for j in jobs)


# ---------- the reproduction of #2091, end to end ----------
def test_a_renamed_job_fails_the_gate_and_is_known_to_the_next_baseline(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": FULL_LINE + SHORT_LINE.replace("workflow's", "other"), CI: GUIDANCE})
    root = write_tree(root, {"CLAUDE.md": SHORT_LINE})
    base, after = str(tmp_path / "base.json"), str(tmp_path / "after.json")
    ok = ("Agent guidance", "ok", f"job name in {CI}:5")
    assert _jobs(capsys, root, "--out", base) == (0, [ok, ok, ok])

    write_tree(root, {CI: RENAMED})
    gone = f"{CI} has no job named Agent guidance"
    nowhere = f"resolved at the baseline (job name in {CI}:5), resolves nowhere now; no workflow has a job named Agent guidance"
    assert _jobs(capsys, root) == (1, [("Agent guidance", "fail", gone)])  # a line that names no workflow gives no claim
    code, claims = _jobs(capsys, root, "--baseline", base, "--out", after)
    assert (code, claims) == (1, [("Agent guidance", "fail", gone), ("Agent guidance", "fail_regressed", nowhere),
                                  ("Agent guidance", "fail_regressed", nowhere)])
    code, doc = scan(capsys, root, None, "--fail-on", "fail", "--baseline", after)
    assert (code, doc["data"]["baseline"]["known"], doc["data"]["baseline"]["new"]) == (0, 3, 0)

    write_tree(root, {CI: GUIDANCE})
    assert _jobs(capsys, root, "--baseline", after) == (0, [ok, ok, ok])


def test_a_deleted_workflow_takes_its_job_with_it(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": SHORT_LINE, CI: GUIDANCE})
    base = str(tmp_path / "base.json")
    _jobs(capsys, root, "--out", base)
    (root / CI).unlink()
    code, claims = _jobs(capsys, root, "--baseline", base)
    assert (code, [s for _, s, _ in claims]) == (1, ["fail_regressed"])


def test_a_table_row_with_no_word_job_fails_only_against_the_baseline(tmp_path, capsys):
    flow = ".github/workflows/zizmor.yml"
    row = "| zizmor (`Scan GitHub Actions workflows`) | `zizmor.yml` | yes |\n"
    root = write_tree(tmp_path / "r", {"AGENTS.md": "| Check | Workflow | Required |\n|---|---|---|\n" + row,
                                       flow: _named("scan: Scan GitHub Actions workflows")})
    base = str(tmp_path / "base.json")
    assert _jobs(capsys, root, "--out", base) == (0, [("Scan GitHub Actions workflows", "ok", f"job name in {flow}:3")])
    write_tree(root, {flow: _named("scan: Scan workflows")})
    assert _jobs(capsys, root) == (0, [])
    code, claims = _jobs(capsys, root, "--baseline", base)
    assert (code, [s for _, s, _ in claims]) == (1, ["fail_regressed"])
    assert claims[0][2].endswith(f"; {flow} has no job named Scan GitHub Actions workflows")


def test_text_that_stops_calling_a_name_a_job_does_not_regress(tmp_path, capsys):
    """The job `guidance` is still there: one word with no word job next to it, on a line about no workflow, is no claim."""
    root = write_tree(tmp_path / "r", {"AGENTS.md": "The `guidance` job runs first.\n", CI: GUIDANCE})
    base = str(tmp_path / "base.json")
    assert _jobs(capsys, root, "--out", base)[1] == [("guidance", "ok", f"job id in {CI}:4")]
    write_tree(root, {"AGENTS.md": "Read the `guidance` first.\n"})
    assert _jobs(capsys, root, "--baseline", base) == (0, [])


@pytest.mark.parametrize("ignore", [None, '[[ignore]]\npattern = "Agent *"\nkind = "job"\nreason = "of the merge queue"\n'],
                         ids=["failed", "ignored"])
def test_a_job_the_baseline_failed_or_ignored_stays_a_claim_on_a_line_without_the_word(tmp_path, capsys, ignore):
    """The contract: "a name that resolved, failed or was ignored at the baseline ... is `unresolved`"."""
    root = write_tree(tmp_path / "r", {"AGENTS.md": FULL_LINE, CI: RENAMED})
    base = str(tmp_path / "base.json")
    scan(capsys, root, ignore, "--out", base)
    write_tree(root, {"AGENTS.md": FULL_LINE.replace(" job of", " of")})
    assert _jobs(capsys, root) == (0, [])
    code, doc = scan(capsys, root, ignore, "--fail-on", "fail", "--baseline", base)
    status = "unresolved_ignored" if ignore else "unresolved"
    assert (code, [c["status"] for c in doc["data"]["claims"] if c["kind"] == "job"]) == (0, [status])


def test_an_ignore_entry_settles_a_failing_job(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": FULL_LINE, CI: RENAMED})
    toml = '[[ignore]]\npattern = "Agent *"\nkind = "job"\nreason = "a job of the merge queue"\n'
    code, doc = scan(capsys, root, toml, "--fail-on", "fail")
    assert (code, [c["status"] for c in doc["data"]["claims"] if c["kind"] == "job"]) == (0, ["unresolved_ignored"])


# ---------- a line that names a workflow ----------
@pytest.mark.parametrize(("text", "files", "expected"), [
    ("`guidance` runs in `ci.yml`", None, [("guidance", "ok", f"job id in {CI}:4")]),
    ("the `guidance` job of [CI](.github/workflows/ci.yml)", None, [("guidance", "ok", f"job id in {CI}:4")]),
    # the first of the named workflows that has it, in tree order
    ("the `both` job of `other.yml` and `ci.yml`", {OTHER: _named("both: B"), CI: _named("both: B")}, [("both", "ok", f"job id in {CI}:2")]),
    ("the `gone` job of `other.yml` and `ci.yml`", {OTHER: _named("b: B"), CI: _named("b: B")},
     [("gone", "fail", f"{CI}, {OTHER} have no job named gone")]),
    # a job of another workflow has the name
    ("the `deploy` job of `ci.yml`", {CI: _named("b: B"), OTHER: _named("deploy: D")},
     [("deploy", "unresolved", f"{CI} has no job named deploy; another workflow has it: job id in {OTHER}:2")]),
    # workflows whose jobs are not all known
    ("the `gone` job of `ci.yml`", {CI: _named("t: 'Test ${{ matrix.name }}'")},
     [("gone", "unresolved", f"{CI} has no job named gone; {CI}:3 builds a job name from an expression (Test ${{{{ matrix.name }}}})")]),
    ("the `gone` job of `ci.yml`", {CI: "jobs: [\n"}, [("gone", "unresolved", f"{CI} has no job named gone; {CI} is not valid YAML")]),
    ("the `gone` job of `ci.yml`", {CI: "jobs: " + deep_yaml.OPEN}, [("gone", "unresolved", f"{CI} has no job named gone; {CI} is not valid YAML")]),
    # jobs of the wrong shape declare what they declare
    ("the `gone` job of `ci.yml`", {CI: "jobs: [build]\n"}, [("gone", "fail", f"{CI} has no job named gone")]),
    ("the `gone` job of `ci.yml`", {CI: ""}, [("gone", "fail", f"{CI} has no job named gone")]),
    ("the `build` and `7` jobs of `ci.yml`", {CI: "jobs:\n  build: [a]\n  t: {name: 7}\n  ? [x]\n  : {name: L}\n  n: {name: [a]}\n"},
     [("build", "ok", f"job id in {CI}:2"), ("7", "ok", f"job name in {CI}:3")]),
    ("the `~` job, the `t` job of `ci.yml`", {CI: "jobs:\n  t:\n    name: ~\n"}, [("t", "ok", f"job id in {CI}:2")]),
    ("the `call` job of `ci.yml`", {CI: "jobs:\n  call:\n    uses: ./.github/workflows/other.yml\n", OTHER: _named("b: B")},
     [("call", "ok", f"job id in {CI}:2")]),
    # one place of the span is next to the word: each is judged alone
    ("the `gone` job of `ci.yml` writes `gone`", None, [("gone", "fail", f"{CI} has no job named gone")]),
])
def test_a_line_that_names_a_workflow(tmp_path, capsys, text, files, expected):
    assert _one(capsys, tmp_path, text + "\n", files) == expected


def test_a_workflow_that_was_not_read_fails_no_job(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": "the `gone` job of `ci.yml`\n", CI: GUIDANCE + "# \0\n"})
    code, claims = _jobs(capsys, root)
    assert (code, [s for _, s, _ in claims]) == (0, ["unresolved"])
    assert f"; {CI} was not read (" in claims[0][2]


@pytest.mark.parametrize("text", [
    # the lines that refute "a span the workflow lacks fails": a group, a branch, a runner and a step name are no jobs
    "`ci.yml` and `other.yml` install their pip packages; list each one in the `build` group of `dependabot.yml`",
    "`ci.yml` runs on `push` to `main` on `ubuntu-latest`, step `Run workflow`",
    "the `Test Linux Python 3.11` job of `ci.yml`",  # a dot: no job-name shape
    "the `--all` job of `ci.yml`",
    "every job of `ci.yml` sets `timeout-minutes`",
])
def test_a_span_not_called_a_job_is_no_claim(tmp_path, capsys, text):
    assert _one(capsys, tmp_path, text + "\n", {CI: GUIDANCE, OTHER: _named("x: X")}) == []


# ---------- a line that names no workflow ----------
@pytest.mark.parametrize(("text", "expected"), [
    ("`Agent guidance` is required", [("Agent guidance", "ok", f"job name in {CI}:3")]),
    ("the `variants` job", [("variants", "ok", f"job id in {CI}:4")]),
    ("the `pre-commit` job", [("pre-commit", "ok", f"job name in {CI}:5")]),
    ("use `pre-commit`, then `variants`", []),  # the tool, not the job of its name
    ("the `gone` job and the `agent guidance` job", []),  # maybe of another CI system; a name matches exactly
])
def test_a_line_that_names_no_workflow(tmp_path, capsys, text, expected):
    files = {CI: _named("guidance: Agent guidance", "variants: pre-commit"), OTHER: _named("guidance: Agent guidance")}
    assert _one(capsys, tmp_path, text + "\n", files) == expected


@pytest.mark.parametrize("line", [
    "The **`Agent guidance`** job is required.",
    "The __`Agent guidance`__ job is required.",
    "***`Agent guidance`*** is required.",
    "- **`Agent guidance`:** required",
    "- __`Agent guidance`.__ Required.",
    "The **`Agent guidance`** job of `ci.yml` is required.",
    "The _**`Agent guidance`**_ job is required.",  # bold inside emphasis
    "The *__`Agent guidance`__* job is required.",
    r"The \***`Agent guidance`** job is required.",  # a literal `*`, then bold
    r"The \\**`Agent guidance`** job is required.",  # a literal backslash, then bold
    "> The **`Agent guidance`**\n> job is required.",
    "`a` `b`\n**`Agent guidance`** is required.",
])
def test_a_bold_name_is_no_job_claim_before_or_after_a_rename(tmp_path, capsys, line):
    """The contract: "A bold name ... gives no `job` claim, on any line and with `--baseline` too"."""
    root = write_tree(tmp_path / "r", {"AGENTS.md": line + "\n", CI: GUIDANCE})
    base = str(tmp_path / "base.json")
    assert _jobs(capsys, root, "--out", base) == (0, [])
    write_tree(root, {CI: RENAMED})
    assert _jobs(capsys, root, "--baseline", base) == (0, [])


def test_a_name_put_in_bold_is_not_kept_from_the_baseline(tmp_path, capsys):
    root = write_tree(tmp_path / "r", {"AGENTS.md": SHORT_LINE, CI: GUIDANCE})
    base = str(tmp_path / "base.json")
    assert len(_jobs(capsys, root, "--out", base)[1]) == 1
    write_tree(root, {"AGENTS.md": SHORT_LINE.replace("`Agent guidance`", "**`Agent guidance`**"), CI: RENAMED})
    assert _jobs(capsys, root, "--baseline", base) == (0, [])


@pytest.mark.parametrize("line", [
    "**The `Agent guidance` job** is required.",
    "See**`Agent guidance`** now.",  # CommonMark opens no bold after a letter here
    "See **`Agent guidance`**now.",  # nor closes one before a letter
    "*`Agent guidance`* is required.",
    "The **`not a job`** label and `Agent guidance`.",
    r"The \**`Agent guidance`** job is required.",  # an escaped `*` leaves single emphasis
    r"The \__`Agent guidance`__ job is required.",
    r"The **`Agent guidance`\** job is required.",
    "The **_`Agent guidance`_** job is required.",
    "**`Agent guidance` job** is required.",
])
def test_a_span_that_is_not_alone_in_bold_stays_a_claim(tmp_path, capsys, line):
    assert _one(capsys, tmp_path, line + "\n") == [("Agent guidance", "ok", f"job name in {CI}:5")]


def test_an_escaped_bold_mark_keeps_a_renamed_job_failing_the_baseline(tmp_path, capsys):
    """The contract: a name that resolved at the baseline and matches no job now "is `unresolved` and so `fail_regressed`"."""
    root = write_tree(tmp_path / "r", {"AGENTS.md": "The `Agent guidance` job is required.\n", CI: GUIDANCE})
    base = str(tmp_path / "base.json")
    assert len(_jobs(capsys, root, "--out", base)[1]) == 1
    write_tree(root, {"AGENTS.md": "The \\**`Agent guidance`** job is required.\n", CI: RENAMED})
    code, claims = _jobs(capsys, root, "--baseline", base)
    assert (code, [s for _, s, _ in claims]) == (1, ["fail_regressed"])


def test_a_workflow_in_a_subdirectory_declares_no_job(tmp_path, capsys):
    """GitHub runs none there, so neither a line that names it nor any other finds its jobs."""
    files = {".github/workflows/old/ci.yml": GUIDANCE}
    assert _one(capsys, tmp_path, "the `guidance` job of `.github/workflows/old/ci.yml`\n\n`Agent guidance`\n", files) == []


# ---------- next to the word ----------
@pytest.mark.parametrize(("text", "near"), [
    ("the `X` job", "X"), ("job `X`", "X"), ("job: `X`", "X"), ("Jobs `X`", "X"), ("the `X` JOB's log", "X"),
    ("the `X` and `Y` jobs", "XY"), ("jobs `X`, `Y` and `Z` run", "XYZ"), ("`X`, `Y`, or `Z` jobs", "XYZ"), ("`X` & `Y`/`Z` jobs", "XYZ"),
    ("the `X`\njob", "X"), ("the `X` and\n`Y` jobs", "XY"), ("- the `X`\n  job", "X"), ("> the `X`\n> job", "X"),
    ("the `X` job runs `X`", "X"), ("the `X` job `Y`", "XY"),
    ("each job, and builds `X`", ""), ("every job sets `X`", ""), ("the job in `X`", ""), ("`X` build job", ""),
    ("`X` and the `Y` job", "Y"), ("`X`: job", ""), ("the **`X`** job", ""),
    ("`X` job-level", ""), ("cron-job `X`", ""), ("`X` jobless", ""), ("nojob `X`", ""),
    ("`job` `X`", ""), ("`X` `job`", ""), ("`X` `` job `` job", ""),
    ("the `X`\n\njob", ""), ("# The `X`\njob", ""), ("- the `X`\n- job", ""), ("- job\n- `X`", ""), ("the `X`\n> job", ""),
    ("the `X`\n```\njob\n```\n", ""), ("| `X` | job |", ""),
    ("a | b\n---|---\nx | `X`\njob | y", ""),  # rows with no outer border: a line end is one
    ("h |\n:-\n`X`\njob", ""), ("the `X`\njob\n:", "X"),  # the row under a header needs no `|`, but does need a `-`
    ("the `X`\njob\n    ---", "X"), ("> the `X`\n> job\n--", "X"),  # dashes alone inside a paragraph are no such row
    ("note: re-run the `X`\njob", "X"),  # nor is a line that has other text
])
def test_which_spans_are_next_to_the_word(text, near):
    assert "".join(p.text for p in placed(split(text)) if "job" in p.words) == near


@pytest.mark.parametrize("shape", [
    lambda k: "`x`, " * k + "end", lambda k: "`x`" + " " * k + "end", lambda k: "`x` ," + " " * k + "end", lambda k: "job" + " " * k + "end",
    lambda k: "job " * k + "end",
], ids=["list", "blanks-after-a-span", "blanks-after-a-comma", "blanks-after-the-word", "words"])
def test_finding_the_word_is_linear(shape):
    ratio, _ = growth(lambda k: partial(placed, split(shape(k) + " z")), 500)
    assert ratio < GROWTH_LIMIT
