# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check a product skill and its local eval inputs before a paid run.

See docs/features/skills.md#check-a-product-skill-before-paid-evaluation.
"""

from __future__ import annotations

import json
import re
import stat
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import yaml
from markdown_it import MarkdownIt
from markdown_it.common.html_blocks import block_names
from markdown_it.token import Token

from dokimi.commands.skill_create import improvement_target
from dokimi.external.validate import DESCRIPTION_MAX
from dokimi.frontmatter import describe_yaml_error, parse_frontmatter_strict
from dokimi.markdown_blocks import lines
from dokimi.runs.bundle import safe_path
from dokimi.skills.loader import SKILL_CONTEXT_MAX_CHARS
from dokimi.task_formats.imports import import_path
from dokimi.task_formats.imports.skill_creator import FORMAT

_MARKDOWN = MarkdownIt().enable("table")
_DRAFT = re.compile(
    r"\{\{\s*skill_name\s*\}\}"
    r"|^(?:DRAFT|TODO|TBD|TBA|FIXME)(?:\s*[:.]|$)"
    r"|^(?:TBD|TBA)\b|^[\w-]+\s+(?:TBD|TBA)[.!?]?$",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(
    r"(?:<[^<>\n]+>|\[fill in\]|YOUR[_ -][A-Z_ -]+|pending|unconfirmed|unknown|n/a|[-–—]+)",
    re.IGNORECASE,
)
# Keep marker words in path segments and filenames as evidence locators.
_PROVISIONAL_EVIDENCE = re.compile(r"(?<![\w./\\-])(?:TBD|TBA)(?![\w/\\-]|\.\w)", re.IGNORECASE)
_PENDING_APPROVAL = re.compile(r"\bpending\s+(?:owner\s+)?(?:approval|confirmation)\b", re.IGNORECASE)
_BODY_PLACEHOLDER = re.compile(r"\[fill in\]|YOUR[_ -][A-Z_ -]+|pending|unconfirmed", re.IGNORECASE)
_ANGLE_TEXT = re.compile(r"<([^\W\d_][\w-]*)(?:\s([^<>]*?))?(/?)>")
_CLOSING_TAG = re.compile(r"</([a-zA-Z][\w-]*)\s*>")
# CommonMark's block list omits phrasing elements and tags with separate block rules.
_HTML_TAGS = frozenset(block_names) | frozenset(
    "a abbr area audio b bdi bdo br button canvas cite code data datalist del dfn em embed i img input ins kbd label "
    "map mark math meter noscript object output picture pre progress q rp rt ruby s samp script select slot small "
    "source span strong style sub sup svg template textarea time u var video wbr".split()
)
_BARE_HTML_ATTRIBUTES = frozenset(
    "allowfullscreen async autofocus autoplay capture checked controls crossorigin default defer disabled download "
    "formnovalidate hidden inert ismap itemscope loop multiple muted nomodule novalidate open playsinline popover "
    "readonly required reversed selected".split()
)
_DRAFT_SKILL_LINES = {
    "Replace the draft description and every instruction below with owner-confirmed, source-backed guidance",
    "Describe the applicable tasks, supported versions, prerequisites, and conditions that require clarification.",
    "Write the verified steps and the decisions an agent needs to make.",
    "Explain what evidence to inspect, what recovery steps are supported, and when to stop or ask for help.",
    "Add only approved source links or bundled references that support the instructions.",
}
_SCOPE_FIELDS = (
    "Product and owner",
    "Intended users and recurring task",
    "Observable success and current failure",
    "Supported versions, environments, and prerequisites",
    "Out-of-scope work and stop conditions",
    "Tool, workspace, publishing, and model-provider permissions",
    "Owner-confirmed scope and date",
)
_SOURCE_COLUMNS = (
    "Source ID", "Owner or authority", "Link or path and section", "Version, commit, or date",
    "Supported claim", "Allowed use or unresolved conflict",
)
_NEED_COLUMNS = (
    "Need ID and priority", "Task and observable outcome", "Source IDs and skill section", "Scenario and eval ID",
    "Dev or holdout, plus control if applicable", "Independent success checks", "Gap or result",
)
_DEV_TYPES = {"common", "boundary", "negative control"}
_EVAL_ID = re.compile(r"(?:eval\s+(?:id\s+)?#?)?(-?[0-9]+)", re.IGNORECASE)


def _regular(path: Path, root: Path) -> None:
    """Readiness requires the inputs in docs/features/skills.md to be local files."""
    if not path.resolve(strict=True).is_relative_to(root) or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("use a regular file inside the workspace")


def _read(path: Path, root: Path) -> str:
    _regular(path, root)
    return path.read_text(encoding="utf-8")


def _plain(text: str, *, omit_code: bool = False) -> str:
    inline = _MARKDOWN.parseInline(text)[0]
    spaces = {"softbreak", "hardbreak", "code_inline"} if omit_code else {"softbreak", "hardbreak"}
    return "".join(" " if token.type in spaces else token.content for token in inline.children or []).strip()


def _filled(value: object) -> bool:
    if not isinstance(value, str):
        return False
    text = _plain(value)
    return bool(text) and _DRAFT.search(text) is None and _PLACEHOLDER.fullmatch(text) is None


def _evidence_filled(text: str, *, confirmation: bool = False) -> bool:
    """Check that a required brief cell gives evidence, with stricter confirmation fields."""
    prose = _plain(text, omit_code=not confirmation)
    pending = _PENDING_APPROVAL.search(prose) if confirmation else _PENDING_APPROVAL.match(prose)
    return _filled(text) and _PROVISIONAL_EVIDENCE.search(prose) is None and pending is None


def _has_guidance(tokens: list[Token]) -> bool:
    previous = ""
    for token in tokens:
        if token.type in {"inline", "fence", "code_block"} and previous != "heading_open" and token.content.strip():
            return True
        previous = token.type
    return False


def _draft_line(line: str, closing_tags: set[str]) -> bool:
    content = re.sub(r"^(?:[-+*]|[0-9]+[.)])\s+", "", line.strip())
    plain = _plain(content.removeprefix("<!--").removesuffix("-->"))
    angle = _ANGLE_TEXT.fullmatch(plain)
    if angle:
        tag = angle[1].casefold()
        attributes = (angle[2] or "").casefold()
        html_attributes = "=" in attributes or all(
            name in _BARE_HTML_ATTRIBUTES or name.startswith("data-") for name in attributes.split()
        )
        if tag in _HTML_TAGS:
            return not html_attributes
        return not ("-" in tag and (angle[3] or tag in closing_tags))
    return bool(_DRAFT.search(plain) or _BODY_PLACEHOLDER.fullmatch(plain)
                or any(plain.startswith(draft) for draft in _DRAFT_SKILL_LINES))


def _draft_body_lines(body: str, tokens: list[Token]) -> Iterator[int]:
    closing_tags = {tag.casefold() for tag in _CLOSING_TAG.findall(body)}
    literal_lines = {
        index
        for token in tokens if token.type in {"fence", "code_block", "hr"} and token.map is not None
        for index in range(*token.map)
    }
    for index, line in enumerate(lines(body)):
        if index not in literal_lines and _draft_line(line, closing_tags):
            yield index


def _file_body(text: str, body: str) -> tuple[int, str]:
    """The number of lines before ``body`` in the file, and the body with the file's own line ends.
    ``parse_frontmatter_strict`` rejoins the ``str.splitlines`` pieces after front matter with ``\n``."""
    if body == text.lstrip("\ufeff"):  # no front matter was cut
        return 0, body
    if not body:  # nothing follows the closing delimiter, which no slice by the body's pieces would leave out
        return 0, ""
    pieces = text.splitlines(keepends=True)  # lines-ok: finds the parser's cut; the lines are counted by lines()
    head = "".join(pieces[:-len(body.split("\n"))])
    return len(lines(head)) - 1, text[len(head):]


def _skill_issues(text: str, name: str) -> Iterator[str]:
    try:
        meta, body = parse_frontmatter_strict(text)
    except yaml.YAMLError as exc:
        yield f"fix frontmatter YAML at {describe_yaml_error(exc)}"
        return
    if meta.get("name") != name:
        yield f"set the frontmatter name to {name!r} to match the skill directory"
    description = meta.get("description")
    if not isinstance(description, str) or not _filled(description) or len(description.strip()) > DESCRIPTION_MAX:
        yield f"provide a finished, nonempty description of at most {DESCRIPTION_MAX} characters"
    offset, source = _file_body(text, body)
    tokens = _MARKDOWN.parse(source)
    if not _has_guidance(tokens):
        yield "write the product guidance in the skill body"
    for index in _draft_body_lines(source, tokens):
        yield f"line {offset + index + 1}: replace the draft text with product guidance"
    if len(body.strip()) > SKILL_CONTEXT_MAX_CHARS:
        yield f"trim the body to {SKILL_CONTEXT_MAX_CHARS} characters so the skill arm can inject it in full"


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Keep every field visible for the eval preservation check in docs/features/skills.md."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}; keep each field only once")
        result[key] = value
    return result


def _non_json_constant(value: str) -> None:
    """Reject nonstandard JSON numbers in the documented eval format."""
    raise ValueError(f"{value} is not valid JSON")


def _file_issues(root: Path, values: list[object]) -> Iterator[str]:
    for index, value in enumerate(values, 1):
        where = f"files item {index}"
        if not isinstance(value, str) or not safe_path(value):
            yield f"{where}: use a workspace-relative file path with '/' separators"
            continue
        try:
            _regular(root / value, root)
        except (OSError, RuntimeError, ValueError) as exc:
            yield f"{where} ({value!r}): {exc}"


def _row_issues(row: dict, root: Path) -> Iterator[str]:
    for key in ("prompt", "expected_output"):
        if not _filled(row.get(key)):
            yield f"{key}: provide nonempty text and replace any draft placeholder"
    expectations = row.get("expectations")
    if not isinstance(expectations, list) or not expectations:
        yield "expectations: provide a nonempty list of independently checkable statements"
    else:
        for index, value in enumerate(expectations, 1):
            if not _filled(value):
                yield f"expectations item {index}: provide nonempty text and replace any draft placeholder"
    if "assertions" in row:
        yield "move assertions into the expectations list so all criteria are explicit in one field"
    files = row.get("files", [])
    if not isinstance(files, list):
        yield "files: provide a list of workspace-relative paths or []"
    else:
        yield from _file_issues(root, files)


def _eval_rows(data: object, root: Path, name: str, issues: list[str]) -> dict[int, dict]:
    if not isinstance(data, dict) or not isinstance(data.get("evals"), list) or not data["evals"]:
        issues.append("provide a JSON object with a nonempty evals list")
        return {}
    if data.get("skill_name") != name:
        issues.append(f"set skill_name to {name!r} to match the skill directory")
    rows: dict[int, dict] = {}
    for index, row in enumerate(data["evals"], 1):
        if not isinstance(row, dict):
            issues.append(f"evals row {index}: use a JSON object")
            continue
        row_id = row.get("id")
        where = f"evals row {index}"
        if type(row_id) is not int:
            issues.append(f"{where}: add an explicit integer id")
        elif row_id in rows:
            issues.append(f"{where}: duplicate id {row_id}; use unique ids")
        else:
            rows[row_id] = row
        issues.extend(f"{where}: {issue}" for issue in _row_issues(row, root))
    return rows


def _eval_import_issues(path: Path, rows: dict[int, dict], name: str) -> Iterator[str]:
    try:
        imported = import_path(path, fmt=FORMAT)
    except ValueError as exc:
        yield f"Dokimi eval import failed: {exc}"
        return
    questions = {item["id"]: item for item in imported.questions}
    counts = Counter(item["id"] for item in imported.questions)
    for extra in sorted(counts.keys() - {str(key) for key in rows}):
        yield f"Dokimi eval import added unexpected id {extra!r}"
    for row_id, row in rows.items():
        key = str(row_id)
        if counts[key] != 1:
            yield f"eval id {row_id}: Dokimi eval import produced {counts[key]} rows; expected one"
            continue
        question = questions[key]
        criteria = [check.get("criterion") for check in question["grading"]["checks"]]
        if criteria != [item.strip() for item in row["expectations"]]:
            yield f"eval id {row_id}: Dokimi eval import changed or dropped expectations"
        if question["question"] != row["prompt"] or question.get("expected_skill") != name:
            yield f"eval id {row_id}: Dokimi eval import changed the prompt or skill name"


def _check_evals(path: Path, root: Path, name: str) -> tuple[dict[int, dict], list[str]]:
    try:
        data = json.loads(_read(path, root), object_pairs_hook=_unique_object, parse_constant=_non_json_constant)
    except (OSError, RuntimeError, ValueError) as exc:  # deep-ok: RuntimeError includes RecursionError.
        return {}, [f"cannot read evals.json: {exc}"]
    issues: list[str] = []
    rows = _eval_rows(data, root, name, issues)
    if not issues:
        issues.extend(_eval_import_issues(path, rows, name))
    return rows, issues


def _sections(text: str) -> dict[str, list[Token]]:
    sections: dict[str, list[Token]] = {}
    heading: str | None = ""
    for token in _MARKDOWN.parse(text):
        if token.type == "heading_open" and token.level == 0:
            heading = None
        elif heading is None:
            heading = token.content.casefold()
        else:
            sections.setdefault(heading, []).append(token)
    return sections


def _scope_issues(tokens: list[Token]) -> Iterator[str]:
    fields = {}
    for token in tokens:
        if token.type == "inline":
            label, _, value = _plain(token.content).partition(":")
            fields[label.strip().casefold()] = value
    for field in _SCOPE_FIELDS:
        value = fields.get(field.casefold(), "")
        filled = _evidence_filled(value, confirmation=True) if field == "Owner-confirmed scope and date" else _filled(value)
        if not filled:
            yield f"Scope and confirmation: fill in '{field}'"


def _table_rows(tokens: list[Token], columns: tuple[str, ...]) -> Iterator[tuple[int, list[str]]]:
    matches = False
    row: list[str] = []
    stream = iter(tokens)
    for token in stream:
        if token.type == "table_open":
            matches = False
        if token.type == "tr_open":
            row = []
        if token.type == "inline":
            row.append(token.content.strip().strip("`"))
        if token.type == "thead_close":
            matches = [cell.casefold() for cell in row] == [column.casefold() for column in columns]
        if token.type == "tbody_open" and matches:
            yield from _table_body(stream)


def _table_body(tokens: Iterator[Token]) -> Iterator[tuple[int, list[str]]]:
    line = 0
    row: list[str] = []
    for token in tokens:
        if token.type == "tbody_close":
            break
        if token.type == "tr_open" and token.map is not None:
            line, row = token.map[0] + 1, []
        if token.type == "inline":
            row.append(token.content)
        if token.type == "tr_close" and any(_plain(cell) for cell in row):
            yield line, row


def _source_ids(tokens: list[Token], issues: list[str]) -> set[str]:
    sources: set[str] = set()
    for line, row in _table_rows(tokens, _SOURCE_COLUMNS):
        missing = [
            column for column, cell in zip(_SOURCE_COLUMNS, row, strict=True)
            if not _evidence_filled(cell, confirmation=column == "Owner or authority")
        ]
        if missing:
            issues.append(f"line {line}: source record is incomplete. Fill in {', '.join(missing)}")
            continue
        source = _plain(row[0])
        if source in sources:
            issues.append(f"line {line}: source ID {source!r} appears more than once")
        else:
            sources.add(source)
    if not sources:
        issues.append("Source register: record a complete source row with authority, locator, version, claim and allowed use")
    return sources


def _case_ref(cell: str) -> int | None:
    scenario, separator, reference = cell.rpartition(",")
    if separator:
        if not reference.lstrip().casefold().startswith("eval"):
            return None
        if _EVAL_ID.fullmatch(scenario.strip()) or re.search(r"\beval\s+(?:id\s+)?#?-?[0-9]+", scenario, re.I):
            return None
    match = _EVAL_ID.fullmatch(reference.strip())
    try:
        return int(match[1]) if match else None
    except ValueError:  # Python limits the number of digits converted to an integer.
        return None


def _case_kind(cell: str) -> str | None:
    label, _, kind = cell.casefold().partition("/")
    if label.strip() == "dev":
        kind = kind.strip() or "common"
        return kind if kind in _DEV_TYPES else None
    if label.strip() == "holdout" and not kind.strip():
        return "holdout"
    return None


def _source_reference_issues(line: int, cell: str, sources: set[str]) -> Iterator[str]:
    references, separator, section = cell.partition("/")
    if not separator or not _filled(section):
        yield f"line {line}: add a skill section after the slash in the Source IDs and skill section column"
    references = references.strip().strip("`")
    if references in sources:
        return
    cited = {value.strip().strip("`") for value in references.split(",")} - {""}
    if not cited:
        yield f"line {line}: link the need to an ID in the Source register"
    for source in sorted(cited - sources):
        yield f"line {line}: unregistered source ID {source!r}; link the need to an ID in the Source register"


def _need_row(
    line: int, row: list[str], sources: set[str], issues: list[str],
) -> tuple[int | None, str | None]:
    missing = [column for column, cell in zip(_NEED_COLUMNS[:-1], row[:-1], strict=True) if not _evidence_filled(cell)]
    if missing:
        issues.append(f"line {line}: need record is incomplete. Fill in {', '.join(missing)}")
    source_ref, scenario, category = (_plain(cell) for cell in row[2:5])
    issues.extend(_source_reference_issues(line, source_ref, sources))
    kind = _case_kind(category)
    eval_id = _case_ref(scenario)
    if eval_id is None and not (kind == "holdout" and scenario.casefold() == "reserved by reviewer"):
        example = "'eval 1' or 'Reserved by reviewer'" if kind == "holdout" else "'eval 1'"
        issues.append(f"line {line}: put an eval id like {example} in the Scenario and eval ID column")
    if kind is None:
        issues.append(f"line {line}: use dev, dev / boundary, dev / negative control, or holdout")
    return eval_id, kind


def _coverage_issues(cases: dict[int, str], eval_ids: set[int]) -> Iterator[str]:
    dev_ids = {key for key, kind in cases.items() if kind != "holdout"}
    for key in sorted(eval_ids - cases.keys()):
        yield f"eval id {key} is missing from Needs and evaluation"
    for key in sorted(dev_ids - eval_ids):
        yield f"dev eval id {key} is missing from evals.json"
    for key in sorted((cases.keys() & eval_ids) - dev_ids):
        yield f"holdout eval id {key} is in evals.json. Keep holdout prompts and keys with the reviewer"
    for kind in sorted(_DEV_TYPES - {cases[key] for key in dev_ids & eval_ids}):
        yield f"Needs and evaluation: map a dev case for {kind} coverage to an id in evals.json"


def _brief_issues(text: str, eval_ids: set[int] | None) -> list[str]:
    sections = _sections(text)
    issues = list(_scope_issues(sections.get("scope and confirmation", [])))
    sources = _source_ids(sections.get("source register", []), issues)
    cases: dict[int, str] = {}
    for line, row in _table_rows(sections.get("needs and evaluation", []), _NEED_COLUMNS):
        eval_id, kind = _need_row(line, row, sources, issues)
        if eval_id is None or kind is None:
            continue
        if eval_id in cases and cases[eval_id] != kind:
            issues.append(f"line {line}: eval id {eval_id} has conflicting case labels")
        else:
            cases[eval_id] = kind
    if eval_ids is not None:
        issues.extend(_coverage_issues(cases, eval_ids))
    return issues


def _markdown_issues(path: Path, root: Path, check: Callable[[str], Iterable[str]]) -> Iterator[str]:
    try:
        text = _read(path, root)
    except (OSError, RuntimeError, ValueError) as exc:
        yield f"cannot read {path.name}: {exc}"
        return
    yield from check(text)


def _target_issue(brief: str) -> str | None:
    try:
        target = improvement_target(brief.splitlines())
    except ValueError as exc:
        return str(exc)
    if not target:
        return "Choose an Improvement target with the owner before a skill pilot."
    if target != "skill":
        return f"Improvement target is {target}. Follow skill status before planning a skill pilot."
    return None


def run(root: Path, name: str) -> int:
    """Print the local readiness findings and return the readiness exit status."""
    skill_path = root / "skills" / name / "SKILL.md"
    evals_path = root / "evals.json"
    brief_path = root / "brief.md"
    try:
        brief = _read(brief_path, root)
    except (OSError, RuntimeError, ValueError) as exc:
        brief = None
        brief_errors = [f"cannot read {brief_path.name}: {exc}"]
    if brief is not None and (issue := _target_issue(brief)):
        print(f"brief.md: {issue}", file=sys.stderr)
        return 1
    rows, eval_issues = _check_evals(evals_path, root, name)
    eval_ids = None if eval_issues else set(rows)
    checks = {
        skill_path: _markdown_issues(skill_path, root, lambda body: _skill_issues(body, name)),
        evals_path: eval_issues,
        brief_path: brief_errors if brief is None else _brief_issues(brief, eval_ids),
    }
    blocked = False
    for path, issues in checks.items():
        for issue in issues:
            print(f"{path.relative_to(root)}: {issue}", file=sys.stderr)
            blocked = True
    if any(row.get("files") for row in rows.values()):
        print("Review eval inputs. Dokimi imports files as metadata. Put required approved input in the prompt.")
    if eval_issues:
        print("Readiness check skipped brief.md coverage checks until evals.json blockers are fixed.", file=sys.stderr)
    if blocked:
        print("Fix the listed blockers and rerun the check.", file=sys.stderr)
        return 1
    print(f"No local blockers found for {name}.")
    print("Review source claims, permissions, case coverage, checks, and leakage before spending.")
    return 0
