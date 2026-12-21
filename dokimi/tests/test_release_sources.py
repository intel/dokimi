# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
from pathlib import Path

import pytest

from dokimi.scorecard import release_blocks, release_sources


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


def _page(body):
    return f"<html><head><title>Quick start</title></head><body>{body}</body></html>"


@pytest.mark.parametrize("body, expected", [
    ("<pre>true</pre><pre>python -c &quot;print('ok')&quot;</pre>", ["true", "python -c \"print('ok')\""]),
    ('<div class="highlight-bash"><div class="highlight"><pre><span></span>true\n</pre></div></div>'
     '<pre><span class="linenos">1</span>import sys\n<span class="lineno">2</span>print(1)\n</pre>',
     ["true\n", "import sys\nprint(1)\n"]),
    ('<table><td class="linenos"><div class="linenodiv"><pre>1\n2</pre></div></td>'
     '<td class="code"><div class="highlight"><pre>a\nb</pre></div></td></table><pre>c</pre>', ["a\nb", "c"]),
    ("<div hidden><pre>no</pre></div><template><pre>no</pre></template><noscript><pre>no</pre></noscript>"
     "<pre hidden>no</pre><script>var s = '<pre>no</pre>';</script><pre>yes</pre>", ["yes"]),
    ("<pre>\nfirst line &lt;x&gt;</pre>", ["first line <x>"]),
    ('<div class="linenodiv"><pre>1</pre></div><pre>a</pre>', ["a"]),
    ('<div class="linenos"><pre>1</pre></div><pre>a</pre>', ["a"]),
    ('<input hidden><img hidden src="x"><wbr hidden><pre>a</pre>', ["a"]),
    ('<div id="linenos"><pre>a</pre></div>', ["a"]),
    ("<p hidden>note<pre>a</pre><pre>b</pre>", ["a", "b"]),
    ("<p hidden>note<b>inline</b></p><pre>a</pre>", ["a"]),
    ("<ul><li hidden>x<li><pre>a</pre></li></ul><pre>b</pre>", ["a", "b"]),
    ("<ul><li hidden>x<ul><li><pre>no</pre></ul><li><pre>a</pre></ul><pre>b</pre>", ["a", "b"]),
    ("<ul><li hidden>x<div></div><pre>no</pre></ul><pre>a</pre>", ["a"]),
    ("<div hidden><pre>a</pre>", []),
    ('<pre><span></span><span class="linenos">1</span><span class="kn">import</span><span class="w"> </span>'
     '<span class="nn">sys</span>\n<span class="linenos">2</span><span class="nb">print</span><span class="p">(</span>'
     '<span class="mi">1</span><span class="p">)</span>\n</pre>', ["import sys\nprint(1)\n"]),
    ("".join(f"<{tag} hidden>" for tag in (
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"
    )) + "<pre>a</pre>", ["a"]),
    ("<ul hidden><li><pre>no</pre></li></ul><pre>a</pre>", ["a"]),
    ('<div class="linenos"><p hidden>1<p><pre>no</pre></div><pre>a</pre>', ["a"]),
    ('<p hidden><span class="linenos">1<pre>a</pre>', ["a"]),
    ("<div hidden><span><pre>no</pre></div><pre>a</pre>", ["a"]),
    ("<p hidden><b>inline<pre>a</pre>", ["a"]),
    ("<pre>echo ok<br>false</pre><pre>a<br />b<br/>c</pre>", ["echo ok\nfalse", "a\nb\nc"]),
    ('<pre>a<span class="linenos">1<br></span><span hidden>x<br>y</span>b</pre>', ["ab"]),
    ("<br><pre>true<span hidden>; false</span></pre>", ["true"]),
    ("<pre>a<span hidden><i>x</i>y</span>b</pre><pre>c</pre>", ["ab", "c"]),
    ("<pre>a<script>rm -rf x</script>b<style>p {}</style>c<template>t</template>d<noscript>n</noscript>e</pre>", ["abcde"]),
    ("<pre>a<span hidden><pre>x</pre></span>b</pre>", ["ab"]),
])
def test_html_quickstart_blocks_are_the_visible_pre_elements(body, expected):
    page = _page(body)
    assert [release_blocks.quickstart_block("page.html", page, n) for n in range(1, len(expected) + 1)] == expected
    with pytest.raises(release_sources.EvidenceError, match=rf"HTML document has no <pre> block {len(expected) + 1}") as caught:
        release_blocks.quickstart_block("page.html", page, len(expected) + 1)
    assert caught.value.status == "FAIL"


@pytest.mark.parametrize("tag", ["textarea", "title"])
def test_a_pre_tag_reported_inside_a_textarea_or_title_is_no_block(tag):
    # Python releases before the RCDATA fix of html.parser report the tags of a textarea or title as start tags: feed those events.
    page = release_blocks._Pre()
    page.handle_starttag(tag, [])
    page.handle_starttag("pre", [])
    page.handle_data("false")
    page.handle_endtag("pre")
    page.handle_endtag(tag)
    for text in ("true", "true"):
        page.handle_starttag("pre", [])
        page.handle_data(text)
        page.handle_endtag("pre")
    assert page.blocks == ["true", "true"]


@pytest.mark.parametrize("tag", ["textarea", "title"])
def test_html_quickstart_numbers_the_pre_elements_a_browser_shows(tag):
    page = _page(f"<{tag}><pre>false</pre></{tag}><pre>true</pre><pre>a</pre>")
    assert [release_blocks.quickstart_block("page.html", page, n) for n in (1, 2)] == ["true", "a"]


@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_html_quickstart_blocks_end_their_lines_with_a_line_feed(newline):
    page = _page(f"<pre>true{newline}</pre><pre>a{newline}b</pre>")
    assert [release_blocks.quickstart_block("page.html", page, n) for n in (1, 2)] == ["true\n", "a\nb"]


@pytest.mark.parametrize("index, reason", [
    (2, "HTML <pre> block 2 is not closed"),
    (3, "HTML <pre> block 2 is not closed, so block 3 cannot be read"),
])
def test_html_quickstart_with_an_unclosed_pre_is_inconclusive(index, reason):
    page = "<html><body><pre>true</pre><pre>echo one\n</div></body></html>"
    with pytest.raises(release_sources.EvidenceError) as caught:
        release_blocks.quickstart_block("page.html", page, index)
    assert (caught.value.status, str(caught.value)) == ("INCONCLUSIVE", reason)
    assert release_blocks.quickstart_block("page.html", page, 1) == "true"


@pytest.mark.parametrize("source, content, label", [
    ("page.rst", "Plain text.\n", "reStructuredText"),
    ("https://example.org/_sources/start.RST.TXT", "Plain text.\n", "reStructuredText"),
    ("C:\\docs\\Guide.RST", "```sh\ntrue\n```\n", "reStructuredText"),
    ("guide.adoc", "[source,sh]\n----\ntrue\n----\n", "AsciiDoc"),
    ("guide.asciidoc", "```sh\ntrue\n```\n", "AsciiDoc"),
    ("guide.ipynb", '{"cells": [], "nbformat": 4}', "a Jupyter notebook"),
    ("notes", "Quick start\n~~~~~~~\n\necho PROSE\n\n.. code-block:: bash\n\n    true\n", "reStructuredText"),
    ("notes", "Intro\n\n.. note::\n\n```sh\ntrue\n```\n", "reStructuredText"),
])
def test_other_markup_is_refused_by_name_before_any_block_is_read(source, content, label):
    with pytest.raises(release_sources.EvidenceError, match=f"source is {label}") as caught:
        release_blocks.quickstart_block(source, content, 1)
    assert caught.value.status == "INCONCLUSIVE"
    assert "rendered HTML page or a Markdown file" in str(caught.value)


def test_markdown_that_shows_a_directive_in_a_backtick_fence_stays_markdown():
    content = "# Sphinx\n\n```rst\n.. code-block:: bash\n\n    true\n```\n\n```sh\ntrue\n```\n"
    assert release_blocks.quickstart_block("guide.md", content, 2) == "true\n"
    assert release_blocks.quickstart_block("guide.md", content, 1) == ".. code-block:: bash\n\n    true\n"


@pytest.mark.parametrize("content", [
    "Org file\n\n* heading\n#+BEGIN_SRC sh\ntrue\n#+END_SRC\n",
    "true\npython -c 'print(1)'\n",
    "",
])
def test_unmarked_text_is_still_read_as_markdown_with_no_fence(content):
    with pytest.raises(release_sources.EvidenceError, match="document has no fenced block 1") as caught:
        release_blocks.quickstart_block("guide.txt", content, 1)
    assert caught.value.status == "FAIL"


def test_html_wins_over_a_rst_name():
    assert release_blocks.quickstart_block("page.rst", _page("<pre>true</pre>"), 1) == "true"


def test_a_markdown_fence_with_no_closing_fence_is_inconclusive_and_never_read():
    content = "```sh\ntrue\n```\n\nProse.\n\n```sh\necho last\n\nProse after a fence that never closes.\n"
    assert release_sources.fenced_block(content, 1) == "true\n"
    with pytest.raises(release_sources.EvidenceError, match="fenced block 2 has no closing fence") as caught:
        release_sources.fenced_block(content, 2)
    assert caught.value.status == "INCONCLUSIVE"
