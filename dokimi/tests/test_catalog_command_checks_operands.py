# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1317: the inputs a ``catalog check`` exemption must not swallow: a download whose operand comes from elsewhere."""

from __future__ import annotations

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
