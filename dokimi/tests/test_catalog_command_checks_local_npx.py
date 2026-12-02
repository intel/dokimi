# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The catalog command audit's exemption for a skill's own npx commands."""

from functools import partial

import pytest

from dokimi.external.command_checks import _findings_in, command_findings
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.test_catalog_command_checks import _fenced, _found, _review


def test_npx_runs_a_bin_of_the_skills_own_package_without_an_install(tmp_path):
    # the package.json beside SKILL.md declares the bin: npx runs it from the skill, it is no registry install
    own = '{"name": "mytool", "bin": {"mytool": "./cli.js"}}'
    assert _found(_review(tmp_path / "own", _fenced("npx mytool init"), {"package.json": own}), "install-unpinned") == []
    scoped = '{"name": "@acme/tool", "bin": "./cli.js"}'
    assert _found(_review(tmp_path / "scoped", _fenced("npx @acme/tool init"), {"package.json": scoped}),
                  "install-unpinned") == []
    assert _found(_review(tmp_path / "unscoped", _fenced("npx tool init"), {"package.json": scoped}),
                  "install-unpinned") == []


def test_npx_can_run_a_bin_with_a_name_distinct_from_its_scoped_package(tmp_path):
    files = {"package.json": '{"name": "@acme/tool", "bin": {"acme-cli": "./cli.js"}}'}
    assert not _found(_review(tmp_path, _fenced("npx acme-cli init"), files), "install-unpinned")


def test_npx_reports_an_undeclared_unscoped_name(tmp_path):
    files = {"package.json": '{"name": "@acme/tool", "bin": {"acme-cli": "./cli.js"}}'}
    [finding] = _found(_review(tmp_path, _fenced("npx tool init"), files), "install-unpinned")
    assert "npx tool" in finding.message


@pytest.mark.parametrize("option", ["--package otherbin", "-p otherbin", "--package=otherbin"])
def test_npx_reports_an_explicit_package_named_like_a_local_bin(tmp_path, option):
    files = {"package.json": '{"name": "mytool", "bin": {"otherbin": "./cli.js"}}'}
    [finding] = _found(_review(tmp_path, _fenced(f"npx {option} otherbin"), files), "install-unpinned")
    assert "npx otherbin" in finding.message


@pytest.mark.parametrize("commands", [
    ('cd "$PROJECT_DIR" && npx mytool init',),
    ('pushd "$PROJECT_DIR"; npx mytool init',),
    ('cd "$PROJECT_DIR"', "npx mytool init"),
    ('if cd "$PROJECT_DIR"; then npx mytool init; fi',),
    ('{ cd "$PROJECT_DIR"; npx mytool init; }',),
    ('command -- cd "$PROJECT_DIR" && npx mytool init',),
    ("popd; npx mytool init",),
])
def test_npx_reports_a_local_bin_name_after_a_directory_change(tmp_path, commands):
    files = {"package.json": '{"name": "mytool", "bin": {"mytool": "./cli.js"}}'}
    [finding] = _found(_review(tmp_path, _fenced(*commands), files), "install-unpinned")
    assert "npx mytool" in finding.message


@pytest.mark.parametrize("assignment", ["CDPATH=/tmp", 'CDPATH="/tmp path"', "CDPATH='/tmp path'"])
def test_npx_reports_a_local_bin_after_an_assignment_prefixed_cd(tmp_path, assignment):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    command = f'{assignment} cd "$PROJECT_DIR" && npx mytool init'
    [finding] = _found(_review(tmp_path, _fenced(command), files), "install-unpinned")
    assert "npx mytool" in finding.message


@pytest.mark.parametrize("command", [
    "bash -c 'npx mytool init'",
    "sh -c 'cd /tmp/other-project && npx mytool init'",
    'bash -lc "cd /tmp/other-project && npx mytool init"',
    "/bin/bash -x -c 'npx mytool init'",
    "bash --login -o pipefail -O extglob -c 'cd /tmp/other-project && npx mytool init'",
    "sh -c -- 'cd /tmp/other-project && npx mytool init'",
    """bash --rcfile "/some path/bashrc" -c 'npx mytool init'""",
    "sh -c 'cd /tmp/other-project\nnpx mytool init'",
    'bash -c "cd /tmp/other-project\nnpx mytool init"',
    "sh -c 'npx otherbin'; npx mytool",
])
def test_npx_inside_a_quoted_shell_script_is_checked(tmp_path, command):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    [finding] = _found(_review(tmp_path, _fenced(command), files), "install-unpinned")
    assert "1 install" in finding.message
    assert f"npx {'otherbin' if 'otherbin' in command else 'mytool'}" in finding.message


def test_unquoted_shell_script_flags_are_scanned_in_linear_time():
    from dokimi.external.command_checks import _unpinned_in_readings

    def scan(size):
        return partial(_unpinned_in_readings, "sh -" + "c" * size + " x; npx mytool",
                       False, own=frozenset({"mytool"}))

    ratio, findings = growth(scan, 400, reps=3)
    assert findings == []
    assert ratio < GROWTH_LIMIT


def test_npx_directory_change_is_detected_after_a_heredoc_with_a_quote(tmp_path):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    body = _fenced("cat > notes.txt <<'EOF'", "Don't edit by hand", "EOF",
                   "cd /tmp/other-project", "npx mytool init --name 'demo'")
    [finding] = _found(_review(tmp_path, body, files), "install-unpinned")
    assert "npx mytool" in finding.message


@pytest.mark.parametrize("option", ['--prefix "$PROJECT_DIR"', "--prefix=other", "-w tools", "--workspace tools"])
def test_npx_checks_an_executable_selected_from_another_project(tmp_path, option):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    [finding] = _found(_review(tmp_path, _fenced(f"npx {option} mytool init"), files), "install-unpinned")
    assert "npx mytool" in finding.message


def test_npx_directory_change_carries_across_inline_code_spans_in_one_sentence(tmp_path):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    body = 'Run `cd "$PROJECT_DIR"` and then `npx mytool init`.\n'
    [finding] = _found(_review(tmp_path, body, files), "install-unpinned")
    assert "npx mytool" in finding.message


@pytest.mark.parametrize("substitution", [
    'result="$(cd /tmp/other-project && npx mytool init)"',
    'result="$(printf \'%s\' "$(cd /tmp/other-project && npx mytool init)")"',
    'result="`cd /tmp/other-project && npx mytool init`"',
    "result=$(cd /tmp/other-project && npx mytool init)",
])
def test_npx_checks_its_subshell_directory_without_changing_the_parent(tmp_path, substitution):
    files = {"package.json": '{"name": "mytool", "bin": {"mytool": "./cli.js", "second": "./cli.js"}}'}
    body = _fenced(substitution, "npx second")
    [finding] = _found(_review(tmp_path, body, files), "install-unpinned")
    assert "1 install" in finding.message
    assert "npx mytool" in finding.message


def test_unclosed_substitution_in_a_bundled_script_keeps_other_findings(tmp_path):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}',
             "setup.sh": "npx otherbin\nresult=$(cd /tmp \\"}
    [finding] = _found(_review(tmp_path, _fenced("npx mytool"), files), "install-unpinned")
    assert "npx otherbin" in finding.message


@pytest.mark.parametrize("producer", ["echo", "printf '%s\\n'"])
def test_npx_checks_text_piped_to_a_shell_without_changing_the_parent(tmp_path, producer):
    files = {"package.json": '{"name": "mytool", "bin": {"mytool": "./cli.js", "second": "./cli.js"}}'}
    body = _fenced(f"{producer} 'cd /tmp/other-project; npx mytool' | sh", "npx second")
    [finding] = _found(_review(tmp_path, body, files), "install-unpinned")
    assert "1 install" in finding.message
    assert "npx mytool" in finding.message


def test_npx_exempts_only_the_declared_executable_spelling(tmp_path):
    files = {"package.json": '{"name": "skill-kit", "bin": {"LocalCLI": "./cli.js"}}'}
    assert not _found(_review(tmp_path / "exact", _fenced("npx LocalCLI"), files), "install-unpinned")
    [finding] = _found(_review(tmp_path / "different", _fenced("npx localcli"), files), "install-unpinned")
    assert "npx localcli" in finding.message


@pytest.mark.parametrize("option", [
    "--workspaces", "--workspaces=true", "-ws", "--ws",
    "--no-workspaces=false", "--no-workspaces false", "--workspaces=false --workspaces",
])
def test_npx_checks_an_executable_selected_across_workspaces(tmp_path, option):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    [finding] = _found(_review(tmp_path, _fenced(f"npx {option} mytool init"), files), "install-unpinned")
    assert "npx mytool" in finding.message


@pytest.mark.parametrize("option", [
    "--workspaces=false", "--no-workspaces", "--no-workspaces=true", "--no-workspaces true", "",
    "--workspaces --workspaces=false", "--workspaces --no-workspaces",
])
def test_npx_keeps_the_local_exemption_without_workspace_selection(tmp_path, option):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    assert not _found(_review(tmp_path, _fenced(f"npx {option} mytool init"), files), "install-unpinned")


@pytest.mark.parametrize(("option", "executable"), [
    ("--workspaces false", "false"), ("-ws=false", "false"), ("--ws=false", "false"),
    ("--workspaces=False", "False"),
])
def test_npx_reports_the_positional_word_used_as_a_workspace_value(tmp_path, option, executable):
    files = {"package.json": '{"name": "mytool", "bin": "./cli.js"}'}
    [finding] = _found(_review(tmp_path, _fenced(f"npx {option} mytool"), files), "install-unpinned")
    assert f"npx {executable}" in finding.message
    assert "npx mytool" not in finding.message


@pytest.mark.parametrize("body", [
    _fenced('echo "example; cd $PROJECT_DIR" && npx mytool init'),
    _fenced('cd "$PROJECT_DIR"') + "\n" + _fenced("npx mytool init"),
    'Use `cd "$PROJECT_DIR"` for setup. Run `npx mytool init` in the skill folder.',
    _fenced('result="$(npx mytool init)"'),
])
def test_npx_keeps_the_exemption_when_its_example_does_not_change_directory(tmp_path, body):
    files = {"package.json": '{"name": "mytool", "bin": {"mytool": "./cli.js"}}'}
    assert not _found(_review(tmp_path, body, files), "install-unpinned")


def test_npx_reports_an_unpinned_name_at_the_scan_root(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "mytool", "bin": "./cli.js"}', encoding="utf-8")
    skill = tmp_path / "SKILL.md"
    skill.write_text(_fenced("npx mytool init"), encoding="utf-8")
    [(code, message)] = command_findings(skill, at_root=True)
    assert code == "install-unpinned"
    assert "npx mytool" in message


def test_npx_of_a_name_the_skills_package_does_not_declare_is_still_an_install(tmp_path):
    own = '{"name": "mytool", "bin": {"mytool": "./cli.js"}}'
    [finding] = _found(_review(tmp_path / "other", _fenced("npx otherbin init"), {"package.json": own}),
                       "install-unpinned")
    assert "npx otherbin" in finding.message
    # a tag asks the registry for a version: the bundle's own package does not answer it
    [latest] = _found(_review(tmp_path / "latest", _fenced("npx mytool@latest"), {"package.json": own}),
                      "install-unpinned")
    assert "npx mytool" in latest.message


def test_a_package_json_too_deep_to_parse_names_nothing_and_keeps_the_findings(tmp_path):
    # json.loads raises RecursionError on a deeply nested file: the skill's other findings must still come out
    skill = tmp_path / "kit"
    skill.mkdir()
    (skill / "SKILL.md").write_text("Run `npx tsc`.\n", encoding="utf-8")
    (skill / "package.json").write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    assert [code for code, _ in command_findings(skill / "SKILL.md", at_root=False)] == ["install-unpinned"]


def test_a_package_json_that_is_not_an_object_names_no_local_bin(tmp_path):
    [finding] = _found(_review(tmp_path, _fenced("npx mytool init"), {"package.json": "[]"}), "install-unpinned")
    assert "npx mytool" in finding.message


def test_an_unclosed_inline_quote_does_not_hide_a_cd_from_installed_npx_tracking():
    prose = "Run `cd tools`, `npm install typescript@5.9.3`, `echo '`, `cd ..`, `npx tsc`, and `echo '`."
    assert any("npx tsc" in message for _, message in _findings_in([("SKILL.md", prose)]))


def test_npx_reports_the_package_name_if_it_declares_no_executable(tmp_path):
    files = {"package.json": '{"name": "mytool"}'}
    [finding] = _found(_review(tmp_path, _fenced("npx mytool"), files), "install-unpinned")
    assert "npx mytool" in finding.message


def test_npx_tsc_is_not_counted_when_typescript_is_installed(tmp_path):
    """#969 scenario 6: `tsc` is the program of the `typescript` the same file installs."""
    body = _fenced("npm install -D typescript", "npx tsc --noEmit")
    [finding] = _found(_review(tmp_path, body), "install-unpinned")
    assert "npx tsc" not in finding.message and "1 install " in finding.message
    pinned = _review(tmp_path / "p", _fenced("npm install -D typescript@5.9.3", "npx tsc --noEmit"))
    assert _found(pinned, "install-unpinned") == []
    other = _review(tmp_path / "o", _fenced("npm install -D tsx", "npx tsc --noEmit"))
    assert "npx tsc" in _found(other, "install-unpinned")[0].message
