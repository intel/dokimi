# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Source-checkout helper contract in docs/features/skills.md#check-a-product-skill-before-paid-evaluation."""

import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from cli_inprocess import run_main

from dokimi.commands import skill_readiness
from scripts import check_skill_readiness as readiness

PROJECT = Path(__file__).resolve().parents[1]
SKILL = Path("skills/widget-export/SKILL.md")
SKILL_TEXT = """---
name: widget-export
description: Export widget IDs as CSV when producing a weekly report.
---

Use the Export menu and check the widget_id header. Check the version first.
"""
NEED_ROWS = (
    "| N1 high | Export the widget IDs. | S1 / Export | eval 1 | dev | CSV selected. | Pilot pending |\n",
    "| N1 high | Handle a version without CSV. | S1 / Limits | eval 2 | dev / boundary | Stops on an "
    "unsupported version. | Pilot pending |\n",
    "| N2 medium | Import a CSV in another product. | S1 / Scope | eval 3 | dev / negative control | "
    "Avoids export steps. | Pilot pending |\n",
)
BRIEF = """## Scope and confirmation

- Product and owner: Widget Desk, reporting team.
- Intended users and recurring task: Analysts export IDs weekly.
- Observable success and current failure: Keep the widget_id header. The agent selects JSON.
- Supported versions, environments, and prerequisites: Desktop 2.4 with read access.
- Out-of-scope work and stop conditions: Stop on versions without CSV. Import is outside scope.
- Tool, workspace, publishing, and model-provider permissions: Synthetic IDs approved.
- Owner-confirmed scope and date: Reporting lead approved this scope on 2026-12-10.

## Source register

| Source ID | Owner or authority | Link or path and section | Version, commit, or date | Supported claim | Allowed use or unresolved conflict |
|---|---|---|---|---|---|
| S1 | Documentation team | exports.md § Limits | 2.4 | Widgets can be exported as CSV. | Approved for paraphrase. |

## Needs and evaluation

| Need ID and priority | Task and observable outcome | Source IDs and skill section | Scenario and eval ID | Dev or holdout, plus control if applicable | Independent success checks | Gap or result |
|---|---|---|---|---|---|---|
""" + "".join(NEED_ROWS)


def _write(path, text):
    path.write_text(text, encoding="utf-8", errors="strict")


def _evals(root, rows, name="widget-export"):
    _write(root / "evals.json", json.dumps({"skill_name": name, "evals": rows}))


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "skill workspace"
    (root / SKILL).parent.mkdir(parents=True)
    _write(root / SKILL, SKILL_TEXT)
    _write(root / "brief.md", BRIEF)
    cases = (
        ("How do I export CSV?", "Gives export instructions.", "Chooses CSV from the Export menu."),
        ("There is no CSV option. What now?", "Describes the version limit.", "Stops on an unsupported version."),
        ("How do I import CSV in Calc?", "Explains the import steps.", "Avoids Widget Desk export instructions."),
    )
    rows = [
        {"id": i, "prompt": prompt, "expected_output": expected, "expectations": [check], "files": []}
        for i, (prompt, expected, check) in enumerate(cases, 1)
    ]
    _evals(root, rows)
    return root, rows


def _run(root, capsys):
    result = readiness.main([str(root), "widget-export"])
    return result, capsys.readouterr()


def test_documented_command_checks_working_workspace_without_writing(tmp_path):
    doc = (PROJECT / "docs/features/skills.md").read_text(encoding="utf-8")
    example = doc.split("## Check a product skill before paid evaluation", 1)[1]
    skill, brief = [block.split("```", 1)[0] for block in example.split("```markdown\n")[1:3]]
    evals = example.split("```json\n", 1)[1].split("```", 1)[0]
    root = tmp_path / "skill workspace"
    (root / SKILL).parent.mkdir(parents=True)
    _write(root / SKILL, skill)
    _write(root / "brief.md", brief)
    _write(root / "evals.json", evals)
    before = {path: path.read_bytes() for path in (root / SKILL, root / "brief.md", root / "evals.json")}
    result = subprocess.run(
        [sys.executable, "scripts/check_skill_readiness.py", str(root), "widget-export"],
        cwd=PROJECT, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0
    assert result.stderr == ""
    assert "No local blockers found" in result.stdout
    assert "Review source claims, permissions, case coverage, checks, and leakage" in result.stdout
    assert {path: path.read_bytes() for path in before} == before
    assert sorted(path.name for path in root.iterdir()) == ["brief.md", "evals.json", "skills"]


@pytest.mark.parametrize("missing_brief", [False, True])
def test_installed_readiness_matches_source_entry_point(workspace, missing_brief, capsys):
    """Exercise the command and exit status described in docs/faq.md."""
    root, _ = workspace
    if missing_brief:
        (root / "brief.md").unlink()
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    expected_code, expected = _run(root, capsys)
    result = run_main(["skill", "status", "widget-export", "--root", str(root), "--readiness"], cwd=root.parent)
    assert result.returncode == expected_code == int(missing_brief)
    assert (result.stdout, result.stderr) == (expected.out, expected.err)
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == before


def test_readiness_uses_the_target_outside_saved_examples(workspace):
    root, _ = workspace
    brief = BRIEF.replace("- Product and owner:", "- Improvement target: skill\n- Product and owner:")
    examples = "\n```markdown\n- Improvement target: docs\n```\n\n<!--\n- Improvement target: cli\n-->\n"
    _write(root / "brief.md", brief + examples)

    result = run_main(["skill", "status", "widget-export", "--root", str(root), "--readiness"], cwd=root.parent)
    assert result.returncode == 0, result.stderr


def test_unicode_separator_in_scope_value_does_not_create_a_target_field(workspace):
    root, _ = workspace
    brief = BRIEF.replace("- Product and owner:",
                          "- Improvement target: skill\n- Product and owner: Name\u2028- Improvement target: cli, ")
    _write(root / "brief.md", brief)

    status = run_main(["skill", "status", "widget-export", "--root", str(root), "--json"], cwd=root.parent)
    assert status.returncode == 0 and "invalid_target" not in status.stdout
    readiness = run_main(["skill", "status", "widget-export", "--root", str(root), "--readiness"], cwd=root.parent)
    assert readiness.returncode == 0, readiness.stderr


def test_missing_workspace_reports_all_required_paths(tmp_path, capsys):
    exit_code, output = _run(tmp_path / "missing", capsys)
    assert exit_code == 1
    assert "cannot read SKILL.md" in output.err
    assert "cannot read evals.json" in output.err
    assert "cannot read brief.md" in output.err
    assert "Traceback" not in output.err


@pytest.mark.parametrize("name", ["../other", "Widget Export", "two--hyphens"])
def test_skill_argument_is_a_skill_directory_name(tmp_path, capsys, name):
    with pytest.raises(SystemExit) as exc:
        readiness.main([str(tmp_path), name])
    assert exc.value.code == 2
    assert "lowercase kebab-case" in capsys.readouterr().err


@pytest.mark.parametrize(("text", "message"), [
    ("---\nname: [widget\n---\n", "fix frontmatter YAML at line"),
    (SKILL_TEXT.replace("name: widget-export", "name: other"), "set the frontmatter name"),
    (SKILL_TEXT.replace("Export widget IDs as CSV when producing a weekly report.", "DRAFT. Fill this in."), "provide a finished"),
    (SKILL_TEXT.replace("Use the Export menu and check the widget_id header. Check the version first.", "{{skill_name}}"),
     "replace the draft text"),
    (SKILL_TEXT.partition("\n\n")[0] + "\n\n# Export\n\n<!-- Write instructions. -->", "write the product guidance"),
    (SKILL_TEXT + "\n- TBD: explain recovery.", "replace the draft text"),
    (SKILL_TEXT + "\n<Write the verified steps here>", "replace the draft text"),
    (SKILL_TEXT + "\n<recovery steps>", "replace the draft text"),
    (SKILL_TEXT + "\n<recovery-steps>", "replace the draft text"),
    (SKILL_TEXT + "\n<source path>", "replace the draft text"),
    (SKILL_TEXT + "\n<!-- TBD: document recovery steps. -->", "replace the draft text"),
    (SKILL_TEXT + "\n<!--\nTBD: document recovery steps.\n-->", "replace the draft text"),
    (SKILL_TEXT + "\n- _Pending_", "replace the draft text"),
    (SKILL_TEXT + "\n[fill in]", "replace the draft text"),
    (SKILL_TEXT + "\n" + "x" * (skill_readiness.SKILL_CONTEXT_MAX_CHARS + 1), "so the skill arm can inject it in full"),
])
def test_skill_blockers_name_the_file_and_fix(workspace, capsys, text, message):
    root, _ = workspace
    _write(root / SKILL, text)
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert any(line.startswith(f"{SKILL}:") and message in line for line in output.err.splitlines())


@pytest.mark.parametrize("guidance", [
    "Status labels\n---\n\nUse the status to decide when to retry.",
    "<details open>\n<summary>Export format</summary>\n\nUse CSV.\n\n</details>",
    "<!-- maintainers: keep in sync -->",
    "<!--\nKeep this example in sync with the source.\n-->",
    "<span hidden>\n</span>\n\n<widget-status open>\n</widget-status>",
    '<source src="reference.csv">',
    "Recognized status label:\n\nUnknown",
])
def test_skill_body_accepts_markdown_and_literal_labels(workspace, capsys, guidance):
    root, _ = workspace
    _write(root / SKILL, SKILL_TEXT + "\n" + guidance + "\n")
    exit_code, output = _run(root, capsys)
    assert exit_code == 0, output.err
    assert output.err == ""


# str.splitlines ends a line at each of these and markdown-it-py does not; the last three end one for both (#2289).
INLINE_BREAKS = ["\x0c", "\x0b", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
LINE_ENDS = ["\r\n", "\r", "\n"]
FRONT = "---\nname: widget-export\ndescription: Export widget IDs.\n---\n"
GUIDE = FRONT + "# Export\n\nUse the Export menu.\n\n"


def _draft_numbers(workspace, capsys, text):
    root, _ = workspace
    (root / SKILL).write_bytes(text.encode("utf-8", errors="strict"))
    _, output = _run(root, capsys)
    return [int(number) for number in re.findall(r"SKILL\.md: line (\d+): replace the draft", output.err)]


@pytest.mark.parametrize(("char", "extra"), [(char, 0) for char in INLINE_BREAKS] + [(end, 1) for end in LINE_ENDS])
def test_draft_line_number_counts_the_lines_markdown_counts(workspace, capsys, char, extra):
    # ``extra`` is 1 for a character that ends a line, which moves every later line down by one.
    assert _draft_numbers(workspace, capsys, GUIDE + f"a{char}b\n\nTODO\n") == [11 + extra]
    fenced = GUIDE + f"a{char}b\n\n```\nTODO\n```\n\nTODO\n"
    assert _draft_numbers(workspace, capsys, fenced) == [15 + extra]
    # With no front matter the whole file is the body, and a shifted fence range hid or showed the wrong lines.
    assert _draft_numbers(workspace, capsys, f"a{char}b\n\nTODO\n```\nx\n```\n") == [3 + extra]


@pytest.mark.parametrize("char", INLINE_BREAKS + LINE_ENDS)
def test_fenced_draft_text_without_front_matter_stays_code(workspace, capsys, char):
    assert _draft_numbers(workspace, capsys, f"a{char}b{char}c\n\n```\nTODO\n```\n") == []


@pytest.mark.parametrize(("text", "number"), [
    (GUIDE + "TODO\n\na\x0cb\n", 9),
    (GUIDE + "TODO\n\n", 9),
    (GUIDE.replace("description:", "# one\x0c# two\ndescription:") + "TODO\n", 10),
    (FRONT + "\n\n\nTODO\n", 8),
    (FRONT + "{{skill_name}}\n\nUse.\n\n", 5),  # the first body line of a file that ends in a blank line
    ("{{skill_name}}\x0cmore", 1),  # no front matter and no final line end
])
def test_draft_line_number_is_the_line_of_the_file(workspace, capsys, text, number):
    assert _draft_numbers(workspace, capsys, text) == [number]


@pytest.mark.parametrize("closing", ["    ---\n", "\t---\n", "    ---", "    ---\n\n\n"])
def test_an_indented_closing_delimiter_is_not_read_as_guidance(workspace, capsys, closing):
    root, _ = workspace
    (root / SKILL).write_text("---\nname: widget-export\ndescription: Export widget IDs.\n" + closing, encoding="utf-8")
    code, output = _run(root, capsys)
    assert code == 1
    assert "SKILL.md: write the product guidance in the skill body" in output.err


@pytest.mark.parametrize("marker", [
    "<placeholder>",
    "Write the verified steps and the decisions an agent needs to make.",
    "[fill in]",
    "pending",
    "TODO",
])
def test_draft_marker_after_a_form_feed_is_part_of_its_line(workspace, capsys, marker):
    assert _draft_numbers(workspace, capsys, GUIDE + f"text\x0c{marker}\n") == []


def test_skill_name_marker_is_found_anywhere_in_a_line(workspace, capsys):
    assert _draft_numbers(workspace, capsys, GUIDE + "text\x0c{{skill_name}}\n") == [9]


@pytest.mark.parametrize(("text", "message"), [
    ("", "cannot read evals.json"),
    ("null", "nonempty evals list"),
    ('{"skill_name": "widget-export", "evals": []}', "nonempty evals list"),
    ('{"evals": [1], "evals": []}', "duplicate JSON key 'evals'"),
    ('{"evals": [NaN]}', "NaN is not valid JSON"),
])
def test_malformed_and_empty_evals_report_a_blocker(workspace, capsys, text, message):
    root, _ = workspace
    _write(root / "evals.json", text)
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert "evals.json:" in output.err
    assert message in output.err
    assert "Traceback" not in output.err


def test_deep_evals_report_a_blocker(workspace, capsys):
    root, _ = workspace
    _write(root / "evals.json", "[" * 10000 + "]" * 10000)
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert any(
        line == "evals.json: provide a JSON object with a nonempty evals list"
        or line.startswith("evals.json: cannot read evals.json: maximum recursion depth exceeded")
        for line in output.err.splitlines()
    )
    assert "Traceback" not in output.err


def test_evals_decoder_recursion_error_reports_a_blocker(workspace, capsys, monkeypatch):
    root, _ = workspace

    def reject_nested_input(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(skill_readiness, "json", SimpleNamespace(loads=reject_nested_input))
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert "evals.json: cannot read evals.json: maximum recursion depth exceeded" in output.err.splitlines()
    assert "Traceback" not in output.err


@pytest.mark.parametrize(("change", "message"), [
    ({"id": True}, "explicit integer id"),
    ({"id": 1.0}, "explicit integer id"),
    ({"id": "1"}, "explicit integer id"),
    ({"id": None}, "explicit integer id"),
    ({"id": 2}, "duplicate id 2"),
    ({"prompt": "  "}, "prompt: provide nonempty text"),
    ({"prompt": {"text": "User input"}}, "prompt: provide nonempty text"),
    ({"expected_output": None}, "expected_output: provide nonempty text"),
    ({"expected_output": "<Write the expected answer>"}, "expected_output: provide nonempty text"),
    ({"expectations": ["**TBD**"]}, "expectations item 1: provide nonempty text"),
    ({"expectations": ["_TBD_"]}, "expectations item 1: provide nonempty text"),
    ({"expectations": []}, "expectations: provide a nonempty list"),
    ({"expectations": "Choose CSV."}, "expectations: provide a nonempty list"),
    ({"expectations": [True, "TODO"]}, "expectations item 2: provide nonempty text"),
    ({"assertions": ["Extra check."]}, "move assertions into the expectations list"),
    ({"files": None}, "files: provide a list"),
    ({"files": [r"C:\docs\ids.csv"]}, "files item 1: use a workspace-relative file path"),
    ({"files": ["missing.csv"]}, "files item 1 ('missing.csv')"),
])
def test_invalid_eval_fields_report_row_and_problem(workspace, capsys, change, message):
    root, rows = workspace
    rows[2].update(change)
    _evals(root, rows)
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert any(line.startswith("evals.json: evals row 3:") and message in line for line in output.err.splitlines())


def test_non_object_rows_and_skill_name_mismatch_are_visible(workspace, capsys):
    root, rows = workspace
    _evals(root, [*rows, None], name="other")
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert "evals.json: evals row 4: use a JSON object" in output.err
    assert "evals.json: set skill_name to 'widget-export'" in output.err


def test_existing_attachment_prints_answer_only_limit(workspace, capsys):
    root, rows = workspace
    _write(root / "_TBD_", "widget_id\n100\n")
    rows[0]["files"] = ["_TBD_"]
    _evals(root, rows)
    exit_code, output = _run(root, capsys)
    assert exit_code == 0
    assert "imports files as metadata" in output.out


@pytest.mark.parametrize(("old", "new", "message"), [
    ("Reporting lead approved this scope on 2026-12-10.", "pending", "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "TBD by Friday", "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "Owner **TBD**", "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "Confirmation is **TBD**.", "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "Reporting lead, TBD by Friday", "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "Owner to confirm (TBD)", "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "Reporting team, **pending owner approval**",
     "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "Reporting lead, `TBD` by Friday",
     "fill in 'Owner-confirmed scope and date'"),
    ("Reporting lead approved this scope on 2026-12-10.", "N/A", "fill in 'Owner-confirmed scope and date'"),
    ("Approved for paraphrase.", "_TBD_", "source record is incomplete"),
    ("Documentation team", "Owner TBD by Friday", "source record is incomplete. Fill in Owner or authority"),
    ("Documentation team", "Owner: **TBD** (see Slack)", "source record is incomplete. Fill in Owner or authority"),
    ("Documentation team", "Owner: `TBD` (see Slack)", "source record is incomplete. Fill in Owner or authority"),
    ("Documentation team", "Pending owner approval", "source record is incomplete. Fill in Owner or authority"),
    ("Documentation team", "Documentation team (pending owner approval)",
     "source record is incomplete. Fill in Owner or authority"),
    ("Approved for paraphrase.", "", "source record is incomplete"),
    ("Approved for paraphrase. |\n", "Approved for paraphrase. |\n"
     "| S1 | Docs | exports.md | 2.3 | Describes an older version. | Public. |\n",
     "source ID 'S1' appears more than once"),
    ("Owner-confirmed scope and date: Reporting lead approved this scope on 2026-12-10.",
     "**Owner-confirmed scope and date:**", "fill in 'Owner-confirmed scope and date'"),
    ("eval 2", "eval 99, eval 2", "put an eval id"),
    ("eval 2", "eval\t99, eval 2", "put an eval id"),
    ("eval 2", "99, 2", "put an eval id"),
    ("eval 2", "99, eval 2", "put an eval id"),
    ("S1 / Export", "S99 / Export the S1 settings", "link the need to an ID"),
    ("S1 / Export", "S10 / Export", "link the need to an ID in the Source register"),
    ("eval 2", "eval 43", "dev eval id 43 is missing from evals.json"),
    ("eval 2", "2.4", "put an eval id"),
    ("S1 / Export", "S1, MISSING / Export", "unregistered source ID 'MISSING'"),
    ("CSV selected.", "**TBD**", "need record is incomplete"),
    ("CSV selected.", "TBD", "need record is incomplete"),
    ("CSV selected.", "Success check _TBA_ next week", "need record is incomplete. Fill in Independent success checks"),
    ("dev / boundary", "holdout", "holdout eval id 2 is in evals.json"),
    ("dev / boundary", "maybe", "use dev, dev / boundary, dev / negative control, or holdout"),
    ("dev / negative control", "dev", "map a dev case for negative control coverage"),
    (NEED_ROWS[1], "", "eval id 2 is missing from Needs and evaluation"),
    (NEED_ROWS[1], NEED_ROWS[1] + NEED_ROWS[0].replace("| dev |", "| dev / boundary |"), "conflicting case labels"),
])
def test_brief_gives_actionable_missing_evidence_and_coverage_findings(workspace, capsys, old, new, message):
    root, _ = workspace
    _write(root / "brief.md", BRIEF.replace(old, new))
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert "brief.md:" in output.err
    assert message in output.err


@pytest.mark.parametrize("reference", ["Export CSV, eval 10", "Compare versions 2, 3, and 4, eval 10", "Reserved by reviewer"])
def test_reviewer_heldout_coverage_can_appear_without_local_eval(workspace, capsys, reference):
    root, _ = workspace
    held = NEED_ROWS[0].replace("eval 1", reference).replace("| dev |", "| holdout |")
    _write(root / "brief.md", BRIEF + held)
    exit_code, output = _run(root, capsys)
    assert exit_code == 0
    assert output.err == ""


@pytest.mark.parametrize(("change", "message"), [
    ("skip", "eval id 3: Dokimi eval import produced 0 rows"),
    ("duplicate", "eval id 1: Dokimi eval import produced 2 rows"),
    ("extra", "Dokimi eval import added unexpected id '4'"),
    ("criterion", "changed or dropped expectations"),
    ("prompt", "changed the prompt or skill name"),
])
def test_readiness_detects_import_loss(workspace, capsys, monkeypatch, change, message):
    root, rows = workspace
    questions = [
        {"id": str(row["id"]), "question": row["prompt"], "expected_skill": "widget-export",
         "grading": {"checks": [{"criterion": row["expectations"][0]}]}}
        for row in rows
    ]
    if change == "skip":
        questions.pop()
    elif change == "duplicate":
        questions.append(questions[0])
    elif change == "extra":
        questions.append({**questions[0], "id": "4"})
    elif change == "criterion":
        questions[0]["grading"]["checks"] = []
    else:
        questions[0]["question"] = "Changed question"
    monkeypatch.setattr(skill_readiness, "import_path", lambda *args, **kwargs: SimpleNamespace(questions=questions))
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert message in output.err


@pytest.mark.parametrize("text", ["null", '{"evals": [],}', '{"evals": [null]}'])
def test_bad_evals_skip_only_cross_file_checks(workspace, capsys, text):
    root, _ = workspace
    _write(root / "evals.json", text)
    _write(root / "brief.md", BRIEF.replace("S1 / Export", "S99 / Export"))
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert "evals.json:" in output.err
    assert "link the need to an ID" in output.err
    assert "is missing from evals.json" not in output.err
    assert "map a dev case" not in output.err
    assert output.err.count("skipped brief.md coverage checks") == 1


def test_readiness_accepts_multiple_sources_and_literal_examples(workspace, capsys):
    root, rows = workspace
    second_source = "| S2 | Docs | limits.md | 2.4 | Export uses a menu. | Public. |\n"
    brief = BRIEF.replace("\n## Needs and evaluation", second_source + "\n## Needs and evaluation")
    _write(root / "brief.md", brief.replace("S1 / Export", "`S1`, `S2` / Export"))
    _write(root / SKILL, SKILL_TEXT + "\n---\n\n```xml\n<sample>\nPending\n```\n")
    rows[0]["expectations"] = ["Keeps the `TODO` column and displays the status as `TBD`."]
    _evals(root, rows)
    exit_code, output = _run(root, capsys)
    assert exit_code == 0, output.err
    assert output.err == ""


@pytest.mark.parametrize("mapping", ["S1", "S1 /", "S1 / **TBD**", "S1 / `TODO`"])
def test_readiness_requires_a_skill_section_in_need_source_mappings(workspace, capsys, mapping):
    # docs/features/skills.md requires each need row to name a skill section after the slash.
    root, _ = workspace
    _write(root / "brief.md", BRIEF.replace("S1 / Export", mapping))
    exit_code, output = _run(root, capsys)
    assert exit_code == 1
    assert "add a skill section after the slash" in output.err


@pytest.mark.parametrize("check", [
    "Records the status as `TBD`.",
    "Does not return widget IDs for requests pending owner approval.",
])
def test_required_brief_cells_accept_literal_product_data_and_a_source_path(workspace, capsys, check):
    root, _ = workspace
    text = BRIEF.replace("CSV selected.", check)
    text = text.replace("exports.md § Limits", "references/tba-protocol.md § Limits")
    _write(root / "brief.md", text)
    exit_code, output = _run(root, capsys)
    assert exit_code == 0, output.err


def test_readiness_matches_visible_source_ids_in_markdown(workspace, capsys):
    root, _ = workspace
    text = BRIEF.replace("| S1 | Documentation", "| _S1_ | Documentation")
    _write(root / "brief.md", text.replace("S1 / Export", "**S1** / *Export*"))
    exit_code, output = _run(root, capsys)
    assert exit_code == 0, output.err
