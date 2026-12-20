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


@pytest.mark.parametrize("delayed", [False, True])
def test_release_source_bounds_bytes_and_total_download_time(tmp_path, monkeypatch, delayed):
    import asyncio
    from functools import partial

    import httpx

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            if delayed:
                await asyncio.sleep(10)
            yield b"01234"
            yield b"56789"

    def response(request):
        return httpx.Response(200, stream=Stream())

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(response)))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, text="0123456789"))
    monkeypatch.setattr(release_sources, "_SOURCE_LIMIT", 8)
    monkeypatch.setattr(release_sources, "_SOURCE_TIMEOUT", 0.1, raising=False)
    message = "deadline" if delayed else "exceeds"
    with pytest.raises(release_sources.EvidenceError, match=message) as caught:
        release_sources.read_source("https://example.org/guide", tmp_path)
    assert caught.value.status == "INCONCLUSIVE"


def test_release_source_does_not_read_redirect_body(tmp_path, monkeypatch):
    from functools import partial

    import httpx

    class RedirectBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("read redirect body")
            yield b""

    def response(request):
        if request.url.path == "/guide":
            return httpx.Response(301, headers={"Location": "/current"}, stream=RedirectBody())
        return httpx.Response(200, stream=httpx.ByteStream(b"hello"))

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(response)))
    assert release_sources.read_source("https://example.org/guide", tmp_path) == "hello"


def test_release_sources_and_drift_distinguish_redirected_status(tmp_path, monkeypatch):
    from functools import partial

    import httpx

    def response(request):
        if request.url.path == "/old":
            return httpx.Response(302, headers={"Location": "/removed"})
        return httpx.Response(404)

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(response)))
    target = "https://example.org/old"
    with pytest.raises(release_sources.EvidenceError) as release:
        release_sources.read_source(target, tmp_path)
    assert (release.value.http_status, release.value.location) == (404, target)
    with pytest.raises(release_sources.EvidenceError) as drift:
        release_sources.read_http_source(target)
    assert drift.value.http_status is None


def test_drift_bounds_the_utf8_snapshot_and_retains_direct_status(tmp_path, monkeypatch):
    from functools import partial

    import httpx

    def response(request):
        return httpx.Response(200, headers={"Content-Type": "text/plain; charset=latin-1"},
                              stream=httpx.ByteStream("ééé".encode("latin-1")))

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(response)))
    monkeypatch.setattr(release_sources, "_SOURCE_LIMIT", 4)
    target = "https://example.org/guide"
    assert release_sources.read_source(target, tmp_path) == "ééé"
    with pytest.raises(release_sources.EvidenceError, match="decoded source exceeds") as drift:
        release_sources.read_http_source(target)
    assert drift.value.http_status == 200


@pytest.mark.parametrize("redirected", [False, True])
@pytest.mark.parametrize("failure", ["read-error", "read-timeout", "deadline"])
def test_drift_retains_direct_status_when_body_read_fails(monkeypatch, redirected, failure):
    import asyncio
    from functools import partial

    import httpx

    class FailingBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial evidence"
            if failure == "read-error":
                raise httpx.ReadError("connection closed")
            if failure == "read-timeout":
                raise httpx.ReadTimeout("no data")
            await asyncio.Event().wait()

    def response(request):
        if redirected and request.url.path == "/guide":
            return httpx.Response(302, headers={"Location": "/current"})
        return httpx.Response(200, stream=FailingBody())

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(response)))
    if failure == "deadline":
        monkeypatch.setattr(release_sources, "_SOURCE_TIMEOUT", 0.1)
    message = "deadline" if failure == "deadline" else "could not reach"
    with pytest.raises(release_sources.EvidenceError, match=message) as caught:
        release_sources.read_http_source("https://example.org/guide")

    assert caught.value.status == "INCONCLUSIVE"
    assert caught.value.http_status == (None if redirected else 200)


def test_markdown_lead_omits_the_license_and_hidden_evidence():
    markdown = "<!--\nSPDX-License-Identifier: Apache-2.0\n-->\n# Start here\n<!-- fake banner -->\nVisible intro.\n"
    assert release_sources.page_lead(markdown) == ("Start here", "Visible intro.")


def test_html_lead_uses_document_title_and_normalized_visible_words():
    content = ("<html><head><title>Old\n package</title></head>"
               "<body><main><p><svg><title>GitHub</title></svg>"
               "Install\n<code>example</code> now.</p></main></body></html>")
    assert release_sources.page_lead(content) == ("Old package", "Install example now.")


def test_html_opening_counts_direct_text_in_nested_divs():
    html = (
        '<title>Old package</title><main><div><div class="alert alert-warning">'
        'This package is <strong>deprecated</strong>. Use new-package.</div>'
        '<div hidden><div>Old install command.</div></div>'
        '<p>Installation instructions follow.</p>More visible text.</div></main>'
    )
    assert release_sources.page_lead(html, lines=1) == (
        "Old package", "This package is deprecated. Use new-package.",
    )
    assert release_sources.page_lead(html, lines=3) == (
        "Old package", "This package is deprecated. Use new-package. Installation instructions follow. More visible text.",
    )


@pytest.mark.parametrize("markdown", [
    "  ```sh\n  echo ready\n  ```\n",
    "```sh\necho ready\n````\n",
    "```sh\r\necho ready\r\n```\r\n",
])
def test_release_markdown_fences_keep_published_order_and_contents(markdown):
    markdown += "\n```\necho next\n```\n"
    assert release_sources.fenced_block(markdown, 1) == "echo ready\n"
    assert release_sources.fenced_block(markdown, 2) == "echo next\n"


def test_markdown_with_an_html_example_keeps_its_own_title():
    markdown = "# Published guide\nInstall example.\n\n```html\n<title>Example application</title>\n```\n"
    assert release_sources.page_lead(markdown, lines=1) == ("Published guide", "Install example.")


@pytest.mark.parametrize("markdown", [
    "# Old pkg\n\n<script>\nignored();\nignored();\n</script>\n\nDeprecated: use new.",
    "---\n\n# Old pkg\n\nDeprecated: use new.\n\n---\n\nOther text.",
    "---\n# Old pkg\n\nDeprecated: use new.\n\n---\n\nOther text.",
    "Old pkg\n=======\n\nDeprecated: use new.",
])
def test_markdown_opening_counts_only_visible_text_lines(markdown):
    assert release_sources.page_lead(markdown, lines=1) == ("Old pkg", "Deprecated: use new.")


def test_markdown_opening_reads_frontmatter_before_cr_delimited_text():
    markdown = "---\rauthor: Example\r---\r# Old pkg\rDeprecated: use new."
    assert release_sources.page_lead(markdown, lines=1) == ("Old pkg", "Deprecated: use new.")


def test_markdown_opening_reads_frontmatter_after_a_license_comment():
    markdown = (
        "<!-- License -->\n\n---\nauthor: Example\n---\n"
        "# Old pkg\n\nDeprecated: use new."
    )
    assert release_sources.page_lead(markdown, lines=1) == ("Old pkg", "Deprecated: use new.")


def test_markdown_opening_ignores_markdown_inside_a_hidden_html_container():
    markdown = (
        "# Old pkg\n\n<div hidden>\n\nUse the obsolete version.\n\n</div>\n\nDeprecated: use new."
    )
    assert release_sources.page_lead(markdown, lines=1) == ("Old pkg", "Deprecated: use new.")
