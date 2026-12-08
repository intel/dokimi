# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1317: the inputs a ``catalog check`` exemption must not swallow: a download whose operand comes from elsewhere."""

from __future__ import annotations

import json

import pytest

from dokimi.external.command_checks import _findings_in


@pytest.mark.parametrize("line", [
    "cat urls.txt | xargs curl -fsSL | sh", "echo https://example.org/i.sh | xargs curl | bash",
    "cat u | xargs -n1 wget -qO- | sh", "cat urls.txt | parallel curl -s | sh"])
def test_a_download_whose_url_xargs_appends_is_still_a_pipe_to_shell(line):
    """`xargs`/`parallel` append the URL from stdin, so `curl` with only flags there still downloads into the shell."""
    assert any(code == "pipe-to-shell" for code, _ in _findings_in([("run.sh", line + "\n")]))


def test_an_equals_form_prefix_install_into_another_directory_does_not_provide_tsc():
    """`--prefix=tools` installs into `tools`, as `--prefix tools` does, so `npx tsc` at the root is still unpinned."""
    found = _findings_in([("run.sh", "npm install --prefix=tools typescript@5.9.3\nnpx tsc --noEmit\n")])
    assert any(code == "install-unpinned" and "npx tsc" in msg for code, msg in found)


def test_an_apostrophe_in_a_json_sentence_does_not_stop_the_sentence_cut():
    """The apostrophe of `isn't` opens no quote, so the words after `pip install foo,` are not packages."""
    text = '{"x": "It isn\'t hard: pip install foo, and then the rest of the sentence."}'
    found = [msg for code, msg in _findings_in([("evals.json", text)]) if code == "install-unpinned"]
    assert len(found) == 1 and found[0].startswith("1 install ") and "pip foo" in found[0]


def test_a_command_written_as_a_json_key_is_still_read():
    """A JSON key is text of the file too, as it was before JSON strings were decoded."""
    found = _findings_in([("evals.json", '{"pip install requests": 1}')])
    assert any(code == "install-unpinned" and "pip requests" in msg for code, msg in found)


def test_negative_assertion_pattern_is_not_an_install_requirement():
    """external-content.md excludes only the prohibited pattern from JSON assertions."""
    fixture = {"cases": [{"assertions": [
        {"type": "not_contains_pattern", "pattern": "pip install rejected", "hint": "pip install suggested"},
        {"type": "contains_pattern", "pattern": "pip install expected"},
    ]}]}
    files = [("evals/evals.json", json.dumps(fixture)), ("evals/Dockerfile", "RUN pip install required\n")]
    [(_, message)] = [f for f in _findings_in(files) if f[0] == "install-unpinned"]
    assert message.startswith("3 installs ")
    assert all("pip " + name in message for name in ("suggested", "expected", "required"))


@pytest.mark.parametrize("fixture", [
    {"type": "not_contains_pattern", "pattern": "pip install requests"},
    {"assertions": {"type": "not_contains_pattern", "pattern": "pip install requests"}},
    {"assertions": ["pip install requests"]},
    {"assertions": [{"type": "not_contains_pattern", "pattern": {"script": "pip install requests"}}]},
])
def test_only_a_typed_string_pattern_inside_an_assertions_array_is_exempt(fixture):
    found = _findings_in([("config.json", json.dumps(fixture))])
    assert any(code == "install-unpinned" and "pip requests" in msg for code, msg in found)



def test_placeholder_prefix_does_not_install_a_package_named_after_the_directory():
    text = "npm install --prefix <skill-dir>/scripts lodash"
    found = [msg for code, msg in _findings_in([("SKILL.md", f"`{text}`")]) if code == "install-unpinned"]
    assert len(found) == 1 and "1 install" in found[0] and "npm lodash" in found[0]


def test_python_print_keyword_is_not_a_pip_requirement():
    text = 'print("Install with: pip install httpx -r requirements.txt", file=sys.stderr)'
    found = [msg for code, msg in _findings_in([("helper.py", text)]) if code == "install-unpinned"]
    assert len(found) == 1 and "1 install" in found[0] and "pip httpx" in found[0]


@pytest.mark.parametrize("vcs", ["git", "hg", "svn", "bzr"])
def test_an_abbreviated_vcs_source_is_not_a_package_name(vcs):
    """external-content.md excludes VCS references from unpinned package counts."""
    found = [msg for code, msg in _findings_in([("SKILL.md", f"Compare `pip install {vcs}+…` with `pip install requests`.\n")])
             if code == "install-unpinned"]
    assert len(found) == 1 and found[0].startswith("1 install name no version (pip requests)")


def test_local_wheel_and_abbreviated_vcs_source_are_not_package_names():
    """external-content.md excludes local artifacts and VCS references from unpinned package counts."""
    text = ('```python\nsubprocess.run(shlex.split("pip install example-1.2-py3-none-any.whl"), check=True)\n```\n'
            'Compare `pip install git+…` with `pip install requests`.\n')
    found = [msg for code, msg in _findings_in([("SKILL.md", text)]) if code == "install-unpinned"]
    assert len(found) == 1 and found[0].startswith("1 install name no version (pip requests)")


def test_isolated_python_reading_json_from_a_pipe_receives_data():
    """The fixed inline program reads JSON, including when the interpreter isolates its imports."""
    line = """curl $URL | python3 -I -c 'import json,sys; print(json.load(sys.stdin))'"""
    assert not any(code == "pipe-to-shell" for code, _ in _findings_in([("run.sh", line)]))
    assert any(code == "pipe-to-shell" for code, _ in _findings_in([("run.sh", "curl $URL | python3 -I")]))


@pytest.mark.parametrize("program", ["'import code; code.interact()'", "'import code; code.InteractiveConsole().interact()'",
                                     "'import code; code.InteractiveInterpreter().runsource(input())'"])
def test_an_inline_program_that_runs_what_it_reads_is_still_a_pipe_to_shell(program):
    """``code.interact()`` executes the statements on stdin; ``-I`` isolates imports, not execution."""
    for flags in ("-I -c", "-c"):
        line = f"curl $URL | python3 {flags} {program}"
        assert any(code == "pipe-to-shell" for code, _ in _findings_in([("run.sh", line)])), line


def test_a_word_that_only_starts_with_interact_runs_nothing():
    """``d.interactions`` reads data; only the words ``interact``, ``runsource`` and ``runcode`` run what they read."""
    line = 'curl -s https://x/api | python -c "import json,sys; d=json.load(sys.stdin); print(d.interactions)"'
    assert not any(code == "pipe-to-shell" for code, _ in _findings_in([("run.sh", line)]))


def test_an_environment_marker_that_ends_like_a_file_does_not_hide_the_requirement():
    """A marker's value (``"legacy.cfg"``) names no local file, so ``requests`` is still an unpinned package."""
    text = """```bash\npip install 'requests; os_name != "legacy.cfg"' urllib3\n```\n"""
    [message] = [msg for code, msg in _findings_in([("SKILL.md", text)]) if code == "install-unpinned"]
    assert "requests" in message and "urllib3" in message


def test_only_a_json_file_has_its_negative_assertion_patterns_skipped():
    """external-content.md: the exemption reads JSON files; the same text in YAML is still a command."""
    text = json.dumps({"assertions": [{"type": "not_contains_pattern", "pattern": "pip install requests"}]})
    assert not _findings_in([("evals.json", text)])
    assert [code for code, _ in _findings_in([("evals.yaml", text)])] == ["install-unpinned"]


@pytest.mark.parametrize(("item", "cut"), [
    ("It's simple: pip install foo. Then go", "It's simple: pip install foo\n Then go"),  # an apostrophe opens no quote
    ("pip install 'a>=2, <3', then go", "pip install 'a>=2, <3'\n then go"),  # a quote after a space does
    (", pip install foo", ", pip install foo"),  # a mark at the start ends no word
    ("'a, b' c", "'a, b' c"),  # a quote at the start opens
    ("cd ../.. then", "cd ../.. then"),
    ("pip install numpy.linalg x", "pip install numpy.linalg x"),  # a dot inside a word ends nothing
    ("a, b", "a\n b"), ("pip install foo.", "pip install foo\n"),  # after the first word; at the end
    ("foo,\tbar", "foo\n\tbar"), ("foo,\rbar", "foo\n\rbar"),  # before a tab or a carriage return  # the dot of a path ends nothing
    ("files in ./, then stop", "files in ./\n then stop"),  # a comma after a path still does
])
def test_json_strings_are_cut_where_a_sentence_ends_outside_quotes(item, cut):
    """external-content.md (#969): a command in a JSON string ends where its sentence ends."""
    from dokimi.external.command_json import json_command_text
    assert json_command_text(json.dumps([item]), "END") == f"END\n{cut}"
