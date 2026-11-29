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
