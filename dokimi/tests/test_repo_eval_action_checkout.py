# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo-eval.yml: the setup action is checked out from its own repository, at dokimi-ref.

Every job that uses the setup action checks it out first, into `.dokimi-action`. The checkout
takes its repository from `dokimi-action-repository` (default intel/dokimi), not from the
`dokimi-repository` that selects the package, and its ref from `dokimi-ref`, the commit the
caller pins in `uses:`. All three inputs default to empty, which means the called workflow's own commit and repository
(`job.workflow_sha`, `job.workflow_repository`), resolved once in `validate`. The self-check in repo-eval-self.yml passes its own repository, so a fork
still checks out the commit it runs.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github/workflows/ci.yml"
REPO_EVAL = ROOT / ".github/workflows/repo-eval.yml"
REPO_EVAL_SELF = ROOT / ".github/workflows/repo-eval-self.yml"
CHECKOUT_PATH = ".dokimi-action"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _as_list(needs: str | list) -> list:
    return [needs] if isinstance(needs, str) else needs


def _action_checkouts(workflow: dict) -> list[tuple[str, dict]]:
    found = []
    for job_id, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout@") and step.get("with", {}).get("path") == CHECKOUT_PATH:
                found.append((job_id, step["with"]))
    return found


def test_the_workflow_declares_the_action_repository_input_with_its_default() -> None:
    inputs = _load(REPO_EVAL)[True]["workflow_call"]["inputs"]
    assert "dokimi-action-repository" in inputs
    assert inputs["dokimi-action-repository"]["default"] == ""


def test_every_action_checkout_takes_its_repository_from_the_resolved_output() -> None:
    checkouts = _action_checkouts(_load(REPO_EVAL))
    assert len(checkouts) == 3, checkouts
    expected = {"validate": "${{ steps.action-ref.outputs.action-repository }}",
                "scan": "${{ needs.validate.outputs.action-repository }}",
                "tasks-check": "${{ needs.validate.outputs.action-repository }}"}
    assert {job_id: with_["repository"] for job_id, with_ in checkouts} == expected


def test_validate_checks_the_action_out_at_dokimi_ref_and_records_its_commit() -> None:
    workflow = _load(REPO_EVAL)
    checkouts = dict(_action_checkouts(workflow))
    assert checkouts["validate"]["ref"] == "${{ steps.action-ref.outputs.sha }}"
    assert workflow["jobs"]["validate"]["outputs"]["action-sha"] == "${{ steps.action.outputs.sha }}"
    recorder = [s for s in workflow["jobs"]["validate"]["steps"] if s.get("id") == "action"]
    assert recorder and recorder[0]["run"] == 'echo "sha=$(git -C .dokimi-action rev-parse HEAD)" >> "$GITHUB_OUTPUT"'


def test_downstream_jobs_check_the_action_out_at_the_commit_validate_recorded() -> None:
    # A tag in dokimi-ref may move while validate runs; the package SHA does not name the action.
    checkouts = dict(_action_checkouts(_load(REPO_EVAL)))
    for job_id in ("scan", "tasks-check"):
        assert checkouts[job_id]["ref"] == "${{ needs.validate.outputs.action-sha }}", job_id


def test_the_called_workflows_own_commit_and_repository_are_the_fallback() -> None:
    """The issue's Proposal: `dokimi-ref`, `dokimi-repository` and `dokimi-action-repository` are optional
    with an empty default, and the step's env resolves them once: `inputs.dokimi-ref || job.workflow_sha`
    and `job.workflow_repository` for an empty repository input (a `workflow_call` default cannot read `job`).
    This checks the workflow text, not the values GitHub gives the context."""
    workflow = _load(REPO_EVAL)
    inputs = workflow[True]["workflow_call"]["inputs"]
    for name in ("dokimi-ref", "dokimi-repository", "dokimi-action-repository"):
        assert inputs[name]["default"] == "", name
        assert inputs[name]["required"] is False, name
    resolve = next(s for s in _validate_steps() if s.get("id") == "action-ref")
    assert resolve["env"] == {
        "REF": "${{ inputs.dokimi-ref || job.workflow_sha }}",
        "ACTION_REPO": "${{ inputs.dokimi-action-repository || job.workflow_repository || 'intel/dokimi' }}",
        "PACKAGE_REPO": "${{ inputs.dokimi-repository || job.workflow_repository || 'intel/dokimi' }}"}
    outputs = workflow["jobs"]["validate"]["outputs"]
    assert outputs["action-repository"] == "${{ steps.action-ref.outputs.action-repository }}"
    assert outputs["package-repository"] == "${{ steps.action-ref.outputs.package-repository }}"
    text = REPO_EVAL.read_text(encoding="utf-8")
    assert "inputs.dokimi-repository" not in text.replace(resolve["env"]["PACKAGE_REPO"], "")
    assert "inputs.dokimi-action-repository" not in text.replace(resolve["env"]["ACTION_REPO"], "")


def test_the_self_check_passes_its_own_repository_as_the_action_repository() -> None:
    caller = _load(REPO_EVAL_SELF)["jobs"]["self"]["with"]
    assert caller["dokimi-action-repository"] == "${{ github.repository }}"


def _validate_steps() -> list[dict]:
    return _load(REPO_EVAL)["jobs"]["validate"]["steps"]


def test_validate_checks_the_action_out_at_a_commit_resolved_before_the_checkout() -> None:
    # A branch named like a tag would win a bare ref in actions/checkout: the commit is resolved first.
    steps = _validate_steps()
    resolve = next(s for s in steps if s.get("id") == "action-ref")
    checkout = next(s for s in steps if s.get("name") == "Check out the setup action")
    assert steps.index(resolve) < steps.index(checkout)
    assert checkout["with"]["ref"] == "${{ steps.action-ref.outputs.sha }}"
    assert "ls-remote --tags" in resolve["run"] and "^{}" in resolve["run"]


def test_the_setup_action_commit_resolver_takes_a_tag_as_its_peeled_commit(tmp_path: Path) -> None:
    # Runs the step as the runner does, against a fake `git ls-remote` that lists a tag and its peeled commit.
    import os
    import subprocess

    resolve = next(s for s in _validate_steps() if s.get("id") == "action-ref")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_git = bin_dir / "git"
    fake_git.write_text("#!/bin/sh\n"
                        "printf '%s\\n' '1111111111111111111111111111111111111111\trefs/tags/release' "
                        "'2222222222222222222222222222222222222222\trefs/tags/release^{}'\n", encoding="utf-8")
    fake_git.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(resolve["run"], encoding="utf-8")

    def run_step(ref: str, action_repo: str = "intel/dokimi", package_repo: str = "intel/dokimi"):
        out = tmp_path / "output"
        out.write_text("", encoding="utf-8")
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(out),
               "REF": ref, "ACTION_REPO": action_repo, "PACKAGE_REPO": package_repo}
        result = subprocess.run(["bash", "-e", "-o", "pipefail", str(script)], env=env,
                                capture_output=True, text=True)
        return result, out.read_text(encoding="utf-8")

    def resolve_ref(ref: str) -> str:
        result, written = run_step(ref)
        assert result.returncode == 0, result.stderr
        return written

    def outputs(ref: str, **repos: str) -> dict[str, str]:
        result, written = run_step(ref, **repos)
        assert result.returncode == 0, result.stderr
        return dict(line.split("=", 1) for line in written.splitlines())

    assert resolve_ref("release").splitlines()[0] == "sha=2222222222222222222222222222222222222222"
    assert resolve_ref("3" * 40).splitlines()[0] == f"sha={'3' * 40}"
    assert resolve_ref("B" * 40).splitlines()[0] == f"sha={'b' * 40}"
    assert outputs("B" * 40, action_repo="fork/dokimi", package_repo="other/pkg") == {
        "sha": "b" * 40, "ref": "B" * 40, "action-repository": "fork/dokimi", "package-repository": "other/pkg"}

    result, written = run_step("")
    assert result.returncode == 1 and written == ""
    assert "title=dokimi-ref::" in result.stdout and "GitHub Enterprise Server" in result.stdout
    assert "set dokimi-ref" in result.stdout
    # All three empty (Enterprise Server, no inputs): the ref diagnostic comes first, naming the overrides.
    result, written = run_step("", action_repo="", package_repo="")
    assert result.returncode == 1 and written == ""
    assert "title=dokimi-ref::" in result.stdout and "dokimi-action-repository" in result.stdout
    assert "not owner/name" not in result.stdout
    result, written = run_step("3" * 40, package_repo="")
    assert result.returncode == 1 and written == ""
    assert "title=dokimi-repository::dokimi-repository is not owner/name" in result.stdout
    result, written = run_step("3" * 40, action_repo="not a repo")
    assert result.returncode == 1 and written == ""
    assert "title=dokimi-action-repository::" in result.stdout
    result, _ = run_step("-bad ref")
    assert result.returncode == 1
    assert "neither a 40-digit commit SHA nor a tag" in result.stdout


def test_validate_installs_the_commit_it_resolved_when_the_repositories_match() -> None:
    # Two ls-remote calls for one tag can name two commits if it moves between them: with one repository
    # the setup step gets the commit resolved above. A different package repository resolves its own ref.
    setup = next(s for s in _validate_steps() if s.get("id") == "dokimi")
    assert setup["uses"] == f"./{CHECKOUT_PATH}/actions/setup"
    assert setup["with"]["dokimi-ref"] == (
        "${{ steps.action-ref.outputs.package-repository == steps.action-ref.outputs.action-repository"
        " && steps.action-ref.outputs.sha || steps.action-ref.outputs.ref }}")
    assert setup["with"]["dokimi-repository"] == "${{ steps.action-ref.outputs.package-repository }}"


def test_scan_and_tasks_check_install_the_package_commit_validate_gated() -> None:
    # The package SHA validate gated is the one the later jobs install: a tag in dokimi-ref may move meanwhile.
    workflow = _load(REPO_EVAL)
    for job_id in ("scan", "tasks-check"):
        setup = [s for s in workflow["jobs"][job_id]["steps"] if s.get("uses") == f"./{CHECKOUT_PATH}/actions/setup"]
        assert len(setup) == 1, job_id
        assert "validate" in _as_list(workflow["jobs"][job_id]["needs"]), job_id
        assert setup[0]["with"]["dokimi-ref"] == "${{ needs.validate.outputs.dokimi-sha }}", job_id
        assert setup[0]["with"]["dokimi-repository"] == "${{ needs.validate.outputs.package-repository }}", job_id
    # The output they read is what validate resolved and gated, not the raw input (a tag would move).
    assert workflow["jobs"]["validate"]["outputs"]["dokimi-sha"] == "${{ steps.dokimi.outputs.sha }}"


@pytest.mark.parametrize(
    ("workflow", "skippable_job"),
    [(REPO_EVAL, "tasks-check"), (CI, "test-seeds")],
    ids=["repo-eval", "ci"],
)
def test_a_matrix_job_name_holds_no_matrix_expression(workflow: Path, skippable_job: str) -> None:
    # A job skipped by its `if:` never expands its matrix, and GitHub then lists the raw expression in its name.
    jobs = _load(workflow)["jobs"]
    skippable = {job_id: job for job_id, job in jobs.items() if "matrix" in job.get("strategy", {}) and "if" in job}
    assert skippable_job in skippable
    for job_id, job in skippable.items():
        # Test-narrowed: an `if:` that only lets the release gate run past a failed need skips exactly when that
        # failed need did before, which also left the name unexpanded; it adds no skip to a passing run.
        if "inputs.release" in str(job["if"]) and "needs." in str(job["if"]):
            continue
        assert "matrix." not in str(job.get("name", "")), job_id


EXCLUDE_LINE = "/.dokimi-action/"


def _exclude_steps(job_id: str) -> list[dict]:
    """The steps of the job between its action checkout and `Set up dokimi` that write the exclude path."""
    steps = _load(REPO_EVAL)["jobs"][job_id]["steps"]
    start = next(i for i, s in enumerate(steps) if s.get("with", {}).get("path") == CHECKOUT_PATH)
    end = next(i for i, s in enumerate(steps) if s.get("uses") == f"./{CHECKOUT_PATH}/actions/setup")
    return [s for s in steps[start + 1:end] if EXCLUDE_LINE in s.get("run", "")]


@pytest.mark.parametrize("job_id", ["validate", "scan", "tasks-check"])
def test_every_action_checkout_is_excluded_locally_before_the_setup_action(job_id: str) -> None:
    """#2067: the untracked `.dokimi-action/` made `repo.dirty` true on every CI scan."""
    assert [job for job, _ in _action_checkouts(_load(REPO_EVAL)) if job == job_id] == [job_id]
    steps = _exclude_steps(job_id)
    assert len(steps) == 1, job_id
    assert steps[0]["shell"] == "bash"
    assert 'git rev-parse --git-path info/exclude' in steps[0]["run"]
    assert steps[0]["run"].rstrip().endswith('>> "$f"')


def test_the_exclude_step_is_the_same_in_every_job() -> None:
    # The behaviour tests run validate's copy: scan, whose repo.dirty and claims #2067 fixes, must run the same text.
    assert len({_exclude_steps(job_id)[0]["run"] for job_id in ("validate", "scan", "tasks-check")}) == 1


def _git(cwd: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout


@pytest.mark.parametrize("linked_worktree", [False, True], ids=["checkout", "worktree"])
def test_the_exclude_step_hides_only_the_action_directory_from_git_status(tmp_path: Path, linked_worktree: bool) -> None:
    """#2067: run the workflow's own step in a clean repository that holds the untracked checkout."""
    import subprocess

    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    (main / "app.py").write_text("print(1)\n", encoding="utf-8")
    _git(main, "add", "-A")
    _git(main, "commit", "-qm", "init")
    repo = main
    if linked_worktree:
        repo = tmp_path / "wt"
        _git(main, "worktree", "add", "-q", "-b", "side", str(repo))
    (repo / CHECKOUT_PATH / "actions/setup").mkdir(parents=True)
    (repo / CHECKOUT_PATH / "actions/setup/action.yml").write_text("name: setup\n", encoding="utf-8")
    status = ("status", "--porcelain", "--untracked-files=normal")
    assert _git(repo, *status).strip() == f"?? {CHECKOUT_PATH}/"

    step = _exclude_steps("validate")[0]
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]], cwd=repo, check=True)
    assert _git(repo, *status) == ""

    (repo / "left-by-a-caller-step.txt").write_text("x\n", encoding="utf-8")
    assert _git(repo, *status).strip() == "?? left-by-a-caller-step.txt"


def test_the_exclude_step_keeps_an_existing_last_rule_that_has_no_newline(tmp_path: Path) -> None:
    """A reused checkout whose `info/exclude` ends in `build/` with no newline keeps that rule and gains the new one."""
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_bytes(b"build/")
    (repo / "build").mkdir()
    (repo / "build" / "out.o").write_text("x\n", encoding="utf-8")
    (repo / CHECKOUT_PATH).mkdir()
    (repo / CHECKOUT_PATH / "action.yml").write_text("name: setup\n", encoding="utf-8")

    step = _exclude_steps("validate")[0]
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]], cwd=repo, check=True)
    rules = [line for line in exclude.read_text(encoding="utf-8").splitlines() if line]
    assert rules == ["build/", EXCLUDE_LINE]
    assert _git(repo, "status", "--porcelain", "--untracked-files=normal") == ""


def test_the_exclude_step_makes_a_missing_info_directory_and_adds_the_rule_once(tmp_path: Path) -> None:
    """`git init --template=` leaves no `.git/info/`; a reused checkout runs the step again on every job."""
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "--template=", "-b", "main")
    assert not (repo / ".git" / "info").exists()
    (repo / CHECKOUT_PATH).mkdir()
    (repo / CHECKOUT_PATH / "action.yml").write_text("name: setup\n", encoding="utf-8")

    step = _exclude_steps("validate")[0]
    for _ in range(2):
        subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]], cwd=repo, check=True)
    exclude = repo / ".git" / "info" / "exclude"
    assert [line for line in exclude.read_text(encoding="utf-8").splitlines() if line] == [EXCLUDE_LINE]
    assert _git(repo, "status", "--porcelain", "--untracked-files=normal") == ""


def test_the_exclude_step_keeps_the_action_files_from_resolving_scan_claims(tmp_path: Path, capsys) -> None:
    """#2067: `repo scan` reads untracked files too, so the checkout's `action.yml` and words resolved the caller's claims."""
    from tests.scan_toml_helpers import by_claim, scan, write_tree

    repo = tmp_path / "repo"
    repo.mkdir()
    write_tree(repo, {"AGENTS.md": "# AGENTS.md\n\n- The setup step is `actions/setup/action.yml`; edit `action.yml` there, and keep its `run_id` output.\n",
                      "app.py": "print(1)\n"})
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    write_tree(repo / CHECKOUT_PATH, {"actions/setup/action.yml": "name: setup\noutputs:\n  run_id:\n    value: x\n"})
    claims = ("actions/setup/action.yml", "action.yml", "run_id")
    flags = ("--fail-on", "fail")
    scan_toml = 'identifiers = "fail"\n'

    code, doc = scan(capsys, repo, scan_toml, *flags)
    assert [by_claim(doc["data"])[c]["status"] for c in claims] == ["ok_suffix", "ok_basename", "ok"]
    assert code == 0

    step = _exclude_steps("validate")[0]
    import subprocess

    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]], cwd=repo, check=True)
    code, doc = scan(capsys, repo, None, *flags)
    assert [by_claim(doc["data"])[c]["status"] for c in claims] == ["unresolved", "unresolved", "fail"]
    assert code == 1


def test_every_checkout_in_repo_eval_keeps_no_credentials() -> None:
    # The checkouts sit in jobs that run the checked-out task code: the token must not stay in .git/config.
    checkouts = [(job_id, step) for job_id, job in _load(REPO_EVAL)["jobs"].items()
                 for step in job.get("steps", []) if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert checkouts
    for job_id, step in checkouts:
        assert step.get("with", {}).get("persist-credentials") is False, job_id
