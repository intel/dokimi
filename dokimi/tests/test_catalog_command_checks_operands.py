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
