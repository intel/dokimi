# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
from pathlib import Path

import pytest

from dokimi.scorecard import release_sources


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named POSIX pipes are unavailable")
def test_release_source_refuses_a_fifo_without_opening_it(tmp_path, monkeypatch):
    source = tmp_path / "source"
    os.mkfifo(source)

    def open_unexpectedly(*args, **kwargs):
        pytest.fail("opened a FIFO as evidence")

    monkeypatch.setattr(Path, "read_text", open_unexpectedly)
    with pytest.raises(release_sources.EvidenceError, match="regular file") as caught:
        release_sources.read_source(source.name, tmp_path)
    assert caught.value.status == "FAIL"


def test_release_source_limits_local_file_bytes(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"0123456789")
    monkeypatch.setattr(release_sources, "_SOURCE_LIMIT", 8, raising=False)
    with pytest.raises(release_sources.EvidenceError, match="exceeds") as caught:
        release_sources.read_source(source.name, tmp_path)
    assert caught.value.status == "INCONCLUSIVE"
    source.write_bytes(b"\xef\xbb\xbfhi\r\n")
    assert release_sources.read_source(source.name, tmp_path) == "hi\n"
