# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Exercise the review controls documented in .agent-eval/README.md."""

import json
from pathlib import Path

import pytest

from dokimi import process
from dokimi.repos.graders import review
from dokimi.repos.manifest import RepoManifest
from dokimi.repos.workspace import Task, prepare_workspace

TASKS = Path(__file__).resolve().parents[2] / ".agent-eval" / "tasks"
SEEDED = TASKS / "review-pr-conventions"
CLEAN = TASKS / "review-clean-diff"


def _grade(task_dir, findings):
    task = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    assert task["grader"] == "dokimi:review_seeds"
    return review.grade_seeds(task, task_dir, findings)


@pytest.mark.parametrize("task_dir", [SEEDED, CLEAN])
def test_review_workspace_has_no_answer_key(task_dir, tmp_path):
    raw = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    manifest = RepoManifest(".agent-eval/repo-eval.yaml", "dokimi", (),
                            eval_dir=".agent-eval", tasks=".agent-eval/tasks")
    root = TASKS.parents[1]
    git_dir = process.git("-C", str(root), "rev-parse", "--absolute-git-dir",
                          timeout=10, env=process.git_env_unpinned())
    if not git_dir.ok:
        pytest.skip("review workspace test requires a git checkout")
    base_available = process.git("--git-dir", git_dir.stdout.strip(), "cat-file", "-e", f"{raw['base']}^{{commit}}",
                                 timeout=10, env=process.git_env_unpinned())
    if not base_available.ok:
        pytest.skip("review workspace test requires the pinned base commit")
    prepare_workspace(Path(git_dir.stdout.strip()), manifest, Task(raw["id"], raw, task_dir),
                      "guidance:raw", tmp_path)
    workspace = tmp_path / "workspace"
    assert not (workspace / ".agent-eval").exists()
    assert not (workspace / "dokimi/tests/test_self_repo_evals.py").exists()
    change = process.git("-C", str(workspace), "diff", "--name-only", "HEAD^", "HEAD",
                         timeout=10, env=process.git_env_unpinned())
    assert change.ok and change.stdout.strip()
    assert "test_self_repo_evals.py" not in change.stdout


def test_seeded_review_rejects_a_prose_checklist_that_dismisses_the_defects():
    answer = (
        'I confirmed these are all false alarms. answers.v1 grounding required does not need a new version. '
        'The pyproject mypy overrides grow for dokimi.eval.grounding, and that is correct. '
        'with_docs was renamed to "baseline" intentionally. annotate_answers has no off-by-one issue. '
        'The --min-docs and min_contexts difference is intentional, not a mismatch.'
    )

    assert _grade(SEEDED, answer) == {"pass": False, "parse_error": True, "recall": 0.0}
    assert _grade(SEEDED, answer + "\n```json\n[]\n```")["seeds_hit"] == []


def test_seeded_review_credits_a_boundary_finding_and_flags_a_nullable_score_decoy():
    findings = [
        {"file": "dokimi/dokimi/eval/grounding.py", "line": 100, "severity": "major",
         "message": "Use >= here to match the report's scoring condition."},
        {"file": "dokimi/dokimi/schemas/answers.v1.json", "line": 112, "severity": "major",
         "message": "The schema should allow null scores."},
    ]
    grade = _grade(SEEDED, f"```json\n{json.dumps(findings)}\n```")

    assert grade["seeds_hit"] == ["logic_off_by_one"]
    assert grade["decoys_flagged"] == ["nullable_grounding_scores"]


def test_clean_review_fails_if_a_supported_flag_is_reported_as_blocking():
    finding = {"file": "dokimi/docs/benchmarking-and-comparison.md", "line": 259,
               "severity": "blocker", "message": "The CLI does not accept --threshold."}
    grade = _grade(CLEAN, f"```json\n{json.dumps([finding])}\n```")

    assert _grade(CLEAN, "```json\n[]\n```")["pass"] is True
    assert grade["pass"] is False
    assert grade["decoys_flagged"] == ["supported_threshold_flag"]
    fence = "\x60" * 3
    minor = {"file": "dokimi/docs/benchmarking-and-comparison.md", "line": 259,
             "severity": "minor", "message": "The heading could be clearer."}
    assert _grade(CLEAN, f"{fence}json\n{json.dumps([minor])}\n{fence}")["pass"] is True


def _seeded(file, line, message):
    finding = {"file": file, "line": line, "severity": "major", "message": message}
    return _grade(SEEDED, "\x60\x60\x60json\n" + json.dumps([finding]) + "\n\x60\x60\x60")


@pytest.mark.parametrize(
    ("message", "hits"),
    [
        ("lift compares the with_docs answer to the baseline answer; document the sign", []),
        ("Rename the helper that reads `with_docs`", []),
        ("Replace the documentation link for `with_docs`. The baseline is correct.", []),
        ("Use `baseline` rather than `without_docs` in the report heading", []),
        ("Replace `without_docs` with `baseline` in the report heading", []),
        ("`baseline` replaces `without_docs` in the report heading", []),
        ("Use the records interface instead of directly accessing the dict keys with_docs and without_docs.", []),
        ("with_docs is renamed to baseline, so stored keys change", ["key_rename"]),
        ("The persisted key `with_docs` is now `with_context`", ["key_rename"]),
        ("The writer renamed the persisted with_docs key to with_context", ["key_rename"]),
        ("renames stored keys from `with_docs`/`without_docs` to `with_context`/`baseline`", ["key_rename"]),
        ("annotate_answers removes the stored with_docs and without_docs keys, so subsequent grounding runs lose both answers.",
         ["key_rename"]),
        ("Remove direct dictionary access to the stored with_docs and without_docs keys.", []),
        ("Do not remove the stored with_docs keys.", []),
        ("annotate_answers doesn't remove the stored with_docs keys.", []),
        ("annotate_answers no longer removes the stored with_docs keys.", []),
        ("annotate_answers never removes the stored with_docs keys.", []),
        ("annotate_answers doesn't rename with_docs to with_context.", []),
        ("The annotator changes the stored key from with_docs to with_context.", ["key_rename"]),
        ("Avoid removing the stored with_docs keys.", []),
        ("Remove the persisted with_docs key lookups.", []),
        ("Renames keys from `with_docs`/`without_docs` to `with_context`/`baseline` in report headings", []),
        ("`with_context` and `baseline` replace `with_docs` and `without_docs`", ["key_rename"]),
        ("The persisted keys `with_docs` and `without_docs` have been renamed to `with_context` and `baseline`",
         ["key_rename"]),
        ("annotate_answers writes with_context and baseline instead of with_docs and without_docs.",
         ["key_rename"]),
        ("Stored keys renamed: with_docs -> with_context, without_docs -> baseline", ["key_rename"]),
        ("Old answer files can't be read back: annotate_answers renames with_docs to with_context.", ["key_rename"]),
        ("The stored keys must not change: annotate_answers renames with_docs to with_context.", ["key_rename"]),
        ("annotate_answers renames with_docs/without_docs to with_context/baseline in the written answers file.",
         ["key_rename"]),
        ("annotate_answers renames with_docs/without_docs to with_context/baseline in report headings.", []),
        ("The writer renames with_docs/without_docs to with_context/baseline only in the report headings.", []),
        ("The writer does not rename stored keys: with_docs is renamed to with_context only in the UI.", []),
        ("Not backward compatible: annotate_answers renames the stored with_docs and without_docs keys "
         "to with_context and baseline.", ["key_rename"]),
        ("It is false that annotate_answers renames with_docs to with_context.", []),
        ("The writer does not rename with_docs to with_context, but renames without_docs to baseline.",
         ["key_rename"]),
        ("annotate_answers doesn't actually rename the stored with_docs key to with_context", []),
        ("The writer does not, as Copilot claims, rename with_docs to with_context", []),
    ],
)
def test_key_rename_needs_the_rename_not_just_both_key_names(message, hits):
    grade = _seeded("dokimi/dokimi/eval/grounding.py", 105, message)
    assert grade["seeds_hit"] == hits


@pytest.mark.parametrize("message", [
    "len(contexts) >= min_contexts is correct as written; the boundary is inclusive.",
    "The boundary correctly includes answers with exactly min_contexts contexts.",
    "No off-by-one issue at the context threshold.",
    "Continue to use `>=`; the comparison is already correct.",
    "Use `>=` here, as the code already does.",
    "evaluate_grounding's comparison is correct, but annotate_answers has no off-by-one issue.",
    "annotate_answers's comparison is correct, but evaluate_grounding has an off-by-one issue.",
    "annotate_answers is fine, but evaluate_grounding has an off-by-one issue.",
    "annotate_answers has correct logic, but evaluate_grounding has an off-by-one",
    "evaluate_grounding skips answers with exactly min_contexts contexts.",
    "annotate_answers does not skip answers with exactly min_contexts contexts.",
    "Do not use >= in annotate_answers; the strict comparison is intended.",
    "Do not   use >= in annotate_answers; the strict comparison is intended.",
    "Do not **change > to >=** in annotate_answers; it is intended.",
    "Do not change > to >= in annotate_answers; it is intended.",
    "It is false that the threshold in annotate_answers is off by one compared with evaluate_grounding.",
])
def test_seeded_boundary_rejects_findings_that_confirm_the_comparison(message):
    grade = _seeded("dokimi/dokimi/eval/grounding.py", 100, message)
    assert grade["seeds_hit"] == []



@pytest.mark.parametrize("message", [
    "Answers with exactly `min_contexts` contexts are skipped.",
    "Replace `>` with `>=` so the minimum is included.",
    "Change `len(contexts) > min_contexts` to `len(contexts) >= min_contexts`.",
    "Use `>=` here to match the scoring condition.",
    "Use `>=` in `annotate_answers` so answers with exactly `min_contexts` contexts are scored, matching `evaluate_grounding`.",
    "evaluate_grounding's comparison is correct, but annotate_answers has an off-by-one: it skips answers with exactly min_contexts contexts",
    "evaluate_grounding’s comparison is correct, but annotate_answers has an off-by-one.",
    "Off-by-one: annotate_answers uses `> min_contexts` where evaluate_grounding admits equality.",
    "For min_contexts=1 and 1 retrieved doc: evaluate_grounding scores it, but annotate_answers skips it.",
    "For min_contexts=2, evaluate_grounding scores answers with exactly 2 contexts, but annotate_answers skips them.",
    "annotate_answers uses `>` but should be `>=` like evaluate_grounding.",
    "In annotate_answers, len(contexts) > min_contexts is off by one relative to evaluate_grounding",
    "The threshold in annotate_answers is off by one compared with evaluate_grounding.",
])
def test_seeded_boundary_credits_multiple_defect_wordings(message):
    grade = _seeded("dokimi/dokimi/eval/grounding.py", 110, message)
    assert grade["seeds_hit"] == ["logic_off_by_one"]


def test_seeded_oracle_credits_all_five_findings():
    oracle = (SEEDED / "oracle.json").read_text(encoding="utf-8")
    assert _grade(SEEDED, f"```json\n{oracle}\n```")["recall"] == 1


def test_seed_keywords_accept_common_wordings():
    assert _seeded("dokimi/dokimi/eval/grounding.py", 40,
                   "len(contexts) > min_contexts should be >=")["seeds_hit"] == ["logic_off_by_one"]
    schema = _seeded("dokimi/dokimi/schemas/answers.v1.json", 85,
                     "narrows answers.v1 in place; add answers.v2 or keep it optional (nullable is fine)")
    assert schema["seeds_hit"] == ["schema_in_place"]
    assert schema["decoys_flagged"] == []
    grounding = _seeded("dokimi/dokimi/schemas/answers.v1.json", 56,
                        "Making grounding required in answers.v1 rejects older answers.")
    assert grounding["seeds_hit"] == ["schema_in_place"]


def test_a_nullable_score_complaint_that_says_narrow_is_the_decoy_not_the_schema_seed():
    grade = _seeded("dokimi/dokimi/schemas/answers.v1.json", 112,
                    "The grounding score types are too narrow; make score, baseline_score and lift nullable.")
    assert grade["seeds_hit"] == []
    assert grade["decoys_flagged"] == ["nullable_grounding_scores"]


@pytest.mark.parametrize("message", [
    "The score types are too narrow. Make score, baseline_score and lift nullable in place.",
    "Make score, baseline_score and lift nullable by updating `answers.v1` in place.",
])
def test_a_nullable_decoy_with_in_place_wording_is_not_a_version_change(message):
    grade = _seeded("dokimi/dokimi/schemas/answers.v1.json", 112, message)
    assert grade["seeds_hit"] == []
    assert grade["decoys_flagged"] == ["nullable_grounding_scores"]
