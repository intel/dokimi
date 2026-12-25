# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""One short report for the eight gardening checks, written for someone who has never seen them.

Each check (``scripts/check_tree_walks.py`` and the others that use ``scripts/ratchet_common.py``) writes
``<check>.json`` into the directory named by ``RATCHET_RESULTS`` and still fails its own step on a new problem.
This reads those files and writes:

  * the step summary (stdout, or ``--markdown``): one bold sentence, then one collapsed ``<details>`` per check
    that found something (why it matters, the fix, file:line) and one collapsed line for the checks that passed;
  * ``--comment-json``: the same result as plain data, which ``ci.yml`` uploads and ``cli-interface-comment.yml``
    turns into one sticky PR comment. That workflow holds its own copy of ``CHECKS`` below (the base repository's,
    never the PR's), and ``tests/test_gardening_ratchets.py`` fails when the two differ.

The exit status is always 0: the gate is the checks' own steps.

    python scripts/ratchet_report.py --results DIR [--markdown out.md] [--comment-json out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# id: (title, what the top line says, why it matters, how to fix it); the words ratchet, baseline and the like are
# only in the folded part, and explained there
CHECKS = {
    "tree_walks": (
        "Second copy of the unreadable-folder helper",
        "a function copies dokimi's unreadable-folder helper",
        "A folder scan that must report a folder it cannot open passes a one-line helper that raises the error; "
        "each private copy of it is one more place to keep in step.",
        "Delete the copy and pass `onerror=dokimi.files.raise_unlistable`. If the copy must stay, end its `def` "
        "line with `# walk-ok: <reason>`."),
    "deep_parse": (
        "File read can crash on deeply nested JSON, YAML or TOML",
        "a file read can crash on a deeply nested file",
        "A JSON, YAML or TOML file nested very deeply makes the parser fail with a `RecursionError` (Python's "
        "\"too deeply nested\" error), which reaches the user as a crash instead of a clear message.",
        "Read a JSON file with `dokimi.files.read_json_input(path)`; otherwise catch `RecursionError` next to the "
        "parse and turn it into a clear refusal. If it is safe, end the line with `# deep-ok: <reason>`."),
    "digit_limit": (
        "File read can crash on a number of thousands of digits",
        "a file read can crash on a number of thousands of digits",
        "A JSON, YAML or TOML file holding an integer of more than 4300 digits makes the parser fail with a plain "
        "`ValueError` (Python's \"Exceeds the limit for integer string conversion\"), not with the parser's own error, "
        "so a handler that names only the parser's error lets it reach the user as a crash.",
        "Add `ValueError` next to the parser's own error and keep that handler (`JSONDecodeError` and `TOMLDecodeError` are "
        "subclasses of `ValueError`, `YAMLError` and `YamlRefused` are not), and turn it into a clear "
        "refusal. If the file is not untrusted, end the line with `# digits-ok: <reason>`."),
    "test_only_code": (
        "Function that only tests use",
        "a function is used only by tests",
        "Code that only tests call is dead weight in the product that still has to be maintained.",
        "Delete it and the tests that only exercise it, call it from product code, or list it in the module's "
        "`__all__` if it is a public API."),
    "test_cross_imports": (
        "Test imports from another test",
        "a test imports from another test",
        "When one test file borrows from another, renaming or editing either one can break the other.",
        "Move the shared helper to a module in `tests/` whose name does not start with `test_` (like "
        "`tests/cli_inprocess.py`), or the fixture to `tests/conftest.py`, and import it from there."),
    "suppression_reasons": (
        "Warning switched off with no reason",
        "a code warning is switched off without a reason",
        "A `noqa`, `type: ignore` or `nosec` comment tells the linter, type checker or security scanner to stay "
        "quiet on that line; with no reason written, nobody can tell later whether it is still needed.",
        "Write the reason after it, for example `# noqa: E731 - <why the rule does not apply here>`."),
    "count_reads": (
        "Count read from a result with int()",
        "a count read from a harness result is converted with int()",
        "A harness result parsed from JSON can hold `NaN`, an infinity, `true` or a negative number; `int()` raises on "
        "the first two and takes the others as a count.",
        "Read the count with `harnesses/claude_json._count`, which returns `None` for a value that is not a finite "
        "number of 0 or more. If the value is not read from a document, end the line with `# count-ok: <reason>`."),
    "line_splits": (
        "Lines counted differently from the Markdown parser",
        "a module that reads Markdown line numbers splits lines with str.splitlines()",
        "`str.splitlines()` also ends a line at a form feed, U+2028 and a few other characters where Markdown does not, "
        "so a line number taken from it points at the wrong line after one of those.",
        "Split with `dokimi.markdown_blocks.lines`. If the line numbers never meet Markdown's, end the line with "
        "`# lines-ok: <reason>`."),
}
# a problem with the baseline file itself, by its kind (ratchet_common.BASELINE_KINDS)
_LIST = "The list of known old problems (the \"baseline\", `scripts/<check>_baseline.json`)"
BASELINE_ROWS = {
    "raised": f"{_LIST} was edited to allow a new one. It may only shrink: fix the new site instead.",
    "stale": f"{_LIST} still allows more than the check now finds, so a fixed problem could come back. Run the "
             "check with `--update` and commit the list.",
    "deleted": f"{_LIST} exists on the base branch and this change deletes it. Keep the file, even when it is empty.",
    "invalid": f"{_LIST} is not a regular file of whole-number counts. Restore the copy the check last wrote.",
}
BASELINE_NOTE = ("Old cases are already on record (the \"baseline\", a file in `scripts/`), so only new ones fail; "
                 "fixing old ones lowers the count.")
ROWS_PER_CHECK = 20  # in the step summary; the PR comment shows fewer and links here
MAX_ROWS = 50  # in the comment data


def _one(n: int, single: str, many: str) -> str:
    return single if n == 1 else many


def _list_rows(new: list[dict]) -> list[dict]:
    """The rows about a baseline file itself (stale, raised, ...), which are not new problems in the code."""
    return [n for n in new if n.get("baseline")]


def list_phrase(n: int, all_stale: bool) -> str:
    """What the headline says about ``n`` rows that are problems with the lists of known old problems."""
    need = "--update" if all_stale else "fixing"
    return f"{n} {_one(n, 'entry', 'entries')} of the lists of known old problems {_one(n, 'needs', 'need')} {need}"


def headline(new_by_check: dict[str, int], missing: list[str], listed: int = 0, all_stale: bool = True) -> str:
    """``new_by_check`` counts new problems in the code only; ``listed`` counts the rows about a baseline file."""
    total = sum(new_by_check.values())
    if total:
        phrases = [CHECKS[c][1] for c in CHECKS if new_by_check.get(c)]
        said = phrases[0] if len(phrases) == 1 else ", ".join(phrases[:-1]) + ", and " + phrases[-1]
        text = f"{total} new {_one(total, 'problem', 'problems')}: {said}"
        text += f"; {list_phrase(listed, all_stale)}." if listed else "."
    elif listed:
        text = f"No new problems, but {list_phrase(listed, all_stale)}."
    elif missing:
        text = f"No new problems found, but {len(missing)} of the {len(CHECKS)} gardening checks did not report."
    else:
        text = f"No new problems; the {len(CHECKS)} gardening checks passed."
    return f"**{text}**"


def load(results: Path) -> tuple[dict[str, dict], list[str]]:
    data: dict[str, dict] = {}
    for check in CHECKS:
        f = results / f"{check}.json"
        if f.is_file():
            data[check] = json.loads(f.read_text(encoding="utf-8"))
    return data, [CHECKS[c][0] for c in CHECKS if c not in data]


def comment_result(data: dict[str, dict], missing: list[str]) -> dict:
    rows = [{"check": c, "path": n["path"], "line": n["line"], "baseline": n.get("baseline") or ""}
            for c in CHECKS for n in data.get(c, {}).get("new", [])]
    counts = {c: len(data[c]["new"]) for c in CHECKS if c in data}
    listed = {c: _list_rows(data[c]["new"]) for c in CHECKS if c in data}
    return {"total": len(rows), "counts": counts, "rows": rows[:MAX_ROWS],
            "missing": [c for c in CHECKS if c not in data], "listed": {c: len(v) for c, v in listed.items()},
            "listed_all_stale": all(n["baseline"] == "stale" for v in listed.values() for n in v)}


def markdown(data: dict[str, dict], missing: list[str]) -> str:
    listed = [n for d in data.values() for n in _list_rows(d["new"])]
    new_by_check = {c: len(d["new"]) - len(_list_rows(d["new"])) for c, d in data.items()}
    parts = [headline(new_by_check, missing, len(listed), all(n["baseline"] == "stale" for n in listed)), ""]
    for check, (title, _, why, fix) in CHECKS.items():
        new = data.get(check, {}).get("new", [])
        if not new:
            continue
        parts += [f"<details><summary>{title} ({len(new)})</summary>", "",
                  f"**Why it matters:** {why}", "", f"**Fix:** {fix}", "", BASELINE_NOTE, ""]
        for n in new[:ROWS_PER_CHECK]:
            where = f"{n['path']}:{n['line']}" if n["line"] else n["path"]
            kind = n.get("baseline")
            parts.append(f"- `{where}`: " + (BASELINE_ROWS.get(kind, n["what"]) if kind else n["what"]))
        if len(new) > ROWS_PER_CHECK:
            parts.append(f"- and {len(new) - ROWS_PER_CHECK} more: see this check's step log.")
        parts += ["", "</details>", ""]
    passed = [CHECKS[c][0] for c in CHECKS if c in data and not data[c]["new"]]
    if passed:
        parts += [f"<details><summary>Passed ({len(passed)})</summary>", "", *[f"- {t}" for t in passed], "",
                  "</details>", ""]
    if missing:
        parts += [f"Did not report: {', '.join(missing)}. See their step logs.", ""]
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--markdown", type=Path)
    ap.add_argument("--comment-json", type=Path)
    args = ap.parse_args(argv)
    data, missing = load(args.results) if args.results.is_dir() else ({}, [CHECKS[c][0] for c in CHECKS])
    text = markdown(data, missing)
    if args.markdown:
        args.markdown.write_text(text, encoding="utf-8")
    if args.comment_json:
        args.comment_json.write_text(json.dumps(comment_result(data, missing)), encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
