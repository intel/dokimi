# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Trace graph regressions for shell command classification."""

import pytest

from dokimi.repos.trace_path import command_labels


@pytest.mark.parametrize(("text", "label"), [
    ("make -C test", "build"),
    ("make -Csrc -f Makefile.test check", "test"),
    ("make -j test", "test"),
    ("make -j4 test", "test"),
    ("make --directory test", "build"),
    ("make --directory src test", "test"),
    ("make all test", "test"),
])
def test_make_distinguishes_goals_from_option_values(text, label):
    assert command_labels(text) == [label]


@pytest.mark.parametrize(("text", "labels"), [
    ("touch pytest", ["author"]),
    ("git add pytest.ini", ["other"]),
    ("git commit -m pytest", ["other"]),
    ("python program.py pytest", ["run"]),
    ("copy-data make test", ["other"]),
    ("ls > pytest", ["author"]),
    ("command -v pytest", ["inspect"]),
    (".venv/bin/pytest -q", ["test"]),
    ("uv run pytest -q", ["test"]),
    ("sudo -n python -m pytest", ["test"]),
])
def test_phase_uses_the_executed_command(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize("text", [
    "g++ main.cpp -o app",
    "/usr/bin/g++ main.cpp -o app",
    "clang++ main.cpp -o app",
])
def test_cpp_compilers_are_build_commands(text):
    assert command_labels(text) == ["build"]


@pytest.mark.parametrize(("text", "labels"), [
    ("echo answer > answer.md", ["author"]),
    ("printf '%s' answer > answer.md", ["author"]),
    ("printf '%s' answer >>answer.md", ["author"]),
    ("echo answer >/dev/null", []),
    ("echo answer >| /dev/null", []),
    ("echo answer >'/dev/null'", []),
    ("echo answer >/dev/null.log", ["author"]),
    ("echo '>' answer.md", []),
    ("echo answer 2>&1", []),
])
def test_noise_only_counts_when_it_opens_an_output_file(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("target", "labels"), [
    (">&answer.md", ["author"]),
    (">& answer.md", ["author"]),
    (">&'answer draft.md'", ["author"]),
    (">&/dev/null", []),
    ("2>&1", []),
    (">&'1'", []),
    (">&1-", []),
    (">&-", []),
    ("1>&answer.md", []),
    (">&\"$fd\"", []),
    (">&\"$((1))\"", []),
    (">&\"'$fd'\"", []),
    (r">&'\$draft'", ["author"]),
])
def test_combined_output_distinguishes_files_from_descriptors(target, labels):
    assert command_labels(f"echo answer {target}") == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("echo '<<EOF'\npytest -q", ["test"]),
    ('echo "<<EOF"\npytest -q', ["test"]),
    ("cat <<< EOF\npytest -q", ["test"]),
    ("echo $((1 << 2))\npytest -q", ["test"]),
    ("cat <<-'EOF' >answer.md\n\tpytest -q\n\tEOF", ["author"]),
    ("cat <<'EOF'\npytest -q\nEOF\nmake all", ["build"]),
    ("cat <<EOF\nfoo\n EOF\npytest\nEOF", []),
    ("cat <<EOF\n\tEOF\npytest\nEOF \npytest\nEOF\nmake all", ["build"]),
    ("cat <<-EOF\n EOF\npytest\n\tEOF\nmake all", ["build"]),
    ("cat <<A <<-B > answer.md\n A\npytest\nA\n\tpytest\n\tB\nmake all", ["author", "build"]),
    ("cat <<EOF\n EOF\ncat <<BODY\nEOF\ncat <<END\npytest\nEND\nmake all", ["build"]),
])
def test_only_real_heredocs_hide_lines(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("python -m \\\npytest -q", ["test"]),
    ("py\\\ntest -q", ["test"]),
    ('"py\\\ntest" -q', ["test"]),
    ("echo ready &\\\n& pytest", ["test"]),
    ("bash -c 'py\\\ntest -q'", ["test"]),
    ("echo ready # comment \\\npytest -q", ["test"]),
    ("echo ready \\\\\npytest -q", ["test"]),
    ("'py\\\ntest' -q", ["other"]),
    ("cat <<'EOF'\nE\\\nOF\npytest -q\nEOF\nmake all", ["build"]),
])
def test_shell_continuations_only_join_active_pairs(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("f() {\npytest -q\n}", []),
    ("function f { pytest | tee log; }; make all", ["build"]),
    ("f()\n{\necho $(pytest);\n}\nmake all", ["build"]),
    ("f() (\necho \")\"; pytest\n)\nmake all", ["build"]),
    ("f() {\n{ pytest; };\n} | make all", ["build"]),
    ("f() { g() { pytest; }; g; }; make all", ["build"]),
    ("if true; then f() { pytest; }; fi; make all", ["build"]),
    ("{ f() { pytest; }; }; make all", ["build"]),
    ("(f() { pytest; }); make all", ["build"]),
    ("{ pytest; }; make all", ["test", "build"]),
    ("f() { echo {; }; pytest -q", ["test"]),
    ("f() { echo }; pytest -q; }; make all", ["build"]),
    ("f() { echo done; }>out; pytest -q", ["test"]),
    ("f() (\ncase x in\nx) echo ready ;;\nesac\npytest -q\n)\nmake all", ["build"]),
    ("f()\n(\npytest\n)\nmake all", ["build"]),
])
def test_function_definitions_do_not_run_body_commands(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("bash -lc 'pytest -q' > test.log", ["test"]),
    ("bash -lc 'pytest -q' 2>err.log", ["test"]),
    ("cat input | bash -lc 'pytest -q'", ["test"]),
    ("cat input |& /usr/bin/bash -lc 'pytest -q' | tee test.log", ["test"]),
    ("cat input | bash -lc 'make all && pytest -q'", ["build", "test"]),
    ("bash -lc 'echo answer > answer.md' > log", ["author"]),
    ("bash -lc 'pytest -q' >|log", ["test"]),
    ("pytest | /usr/bin/tee test.log", ["test"]),
    (r"echo \>|pytest", ["test"]),
    (r"echo \||pytest", ["test"]),
    ("cat <(printf x | pytest)", ["test"]),
    ("printf x >(cat | pytest)", ["test"]),
    ('echo "$(pytest -k "unit|integration")" | make all', ["test", "build"]),
    (r"cat <(printf %s \() | pytest -q", ["test"]),
    ("echo $(pytest >log)", ["test"]),
    ("cat <(pytest >log)", ["test"]),
    ("echo answer >$(printf log)", ["author"]),
])
def test_wrapped_shell_scripts_are_labelled_in_each_pipeline_stage(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("sed -e'w out' input", ["author"]),
    ("sed -ne'w out' input", ["author"]),
    ("sed -n -e 'w out' input", ["author"]),
    ("sed -n --expression='w out' input", ["author"]),
    ("sed -e's/in/out/' input", ["other"]),
    ("sed -n -e'p' input", []),
    ("sed -f'script.sed' 'w input'", ["other"]),
])
def test_sed_reads_attached_scripts_as_option_values(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("script", "labels"), [
    ("s/foo/w output/p", []),
    ("s|a|b;w output|p", []),
    ("s/[/]/w output/p", []),
    (r"\|a;w output|p", []),
    ("/a w b/p", []),
    ("# comment;w output\np", []),
    ("# comment\\\n1w output", ["author"]),
    ("s/a/b/p;w output", ["author"]),
    ("s/a/b/gpw output", ["author"]),
    (r"s|a\|b|c|w output", ["author"]),
    ("/x/!w output", ["author"]),
    ("1, /stop/ { p; w output\n}", ["author"]),
])
def test_sed_distinguishes_write_commands_from_literal_script_text(script, labels):
    assert command_labels(f"sed -n '{script}' input") == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("python -I -m pytest", ["test"]),
    ("python3.11 -m pytest", ["test"]),
    ("python3.13 -X dev -m build", ["build"]),
    ("python3.11 script.py -m pytest", ["run"]),
    ("python script.py '--help'", ["run"]),
    ("python --help", ["inspect"]),
    ("python -m pytest --help", ["inspect"]),
    ("bash -c 'echo answer' >answer.md", ["author"]),
    ("bash -c 'echo answer' >/dev/null", []),
    ("bash -c 'pytest -q' runner", ["test"]),
    ("timeout 60 bash -c 'pytest -q' >out", ["test"]),
    ("bash -n -c 'pytest -q'", ["other"]),
])
def test_interpreter_options_preserve_the_executed_body(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("node app.js --help", ["run"]),
    ("node --require setup.js app.js --version", ["run"]),
    ("node -- --help", ["run"]),
    ("node -e 'console.log(1)' -- --help", ["run"]),
    ("node -e 'console.log(1)' --help", ["inspect"]),
    ("node --eval='console.log(1)' app.js --help", ["run"]),
    ("node --trace-warnings --help", ["inspect"]),
    ("node --require setup.js --help", ["inspect"]),
    ("node --conditions development --help", ["inspect"]),
    ("node -C development --help", ["inspect"]),
    ("node -pe '1' --help", ["inspect"]),
    ("node -p --help", ["inspect"]),
    ("node -p -e '1' --help", ["inspect"]),
    ("node -p '1' --help", ["inspect"]),
    ("node --print '1' --help", ["inspect"]),
    ("node --input_type module --help", ["inspect"]),
    ("node --conditions development app.js --help", ["run"]),
    ("ruby app.rb --help", ["run"]),
    ("ruby -I lib --version", ["inspect"]),
    ("ruby -e 'puts 1' --help", ["inspect"]),
    ("ruby -we 'puts 1' --help", ["inspect"]),
    ("perl app.pl --help", ["run"]),
    ("perl -I lib --version", ["inspect"]),
    ("perl -e 'print 1' --help", ["inspect"]),
    ("perl -we 'print 1' --help", ["inspect"]),
    ("java -cp classes Main --help", ["run"]),
    ("java -cp classes --help", ["inspect"]),
    ("java --enable-native-access ALL-UNNAMED --help", ["inspect"]),
    ("java --enable-native-access ALL-UNNAMED Main --help", ["run"]),
    ("java -jar app.jar --version", ["run"]),
])
def test_runtime_help_flags_only_count_before_the_application(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("text", "labels"), [
    ("bash -c 'ls' >inventory.txt", ["author"]),
    ("sh -c 'git status' 2>inventory.txt", ["author"]),
    ("cat input | bash -c 'ls' >inventory.txt", ["author"]),
    ("bash -c 'ls; pwd' >inventory.txt", ["author"]),
    ("bash -c 'ls' >/dev/null", ["inspect"]),
    ("bash -c 'pytest -q' >test.log", ["test"]),
    ("bash -c 'ls; make' >build.log", ["inspect", "build"]),
    ("bash -c 'node app.js' >run.log", ["run"]),
])
def test_wrapped_inspection_keeps_file_output_evidence(text, labels):
    assert command_labels(text) == labels
