# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for scripts/docs/hooks.py, the mkdocs hook; mkdocs itself is not needed."""

from __future__ import annotations

import importlib.util
import logging
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("markdown_it")

_spec = importlib.util.spec_from_file_location(
    "docs_hooks", Path(__file__).resolve().parents[1] / "scripts" / "docs" / "hooks.py"
)
assert _spec and _spec.loader
hooks = importlib.util.module_from_spec(_spec)
sys.modules["docs_hooks"] = hooks
_spec.loader.exec_module(hooks)

BASE = "https://github.com/o/r"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """repo/proj/{mkdocs.yml,docs/{a.md,sub/b.md},pkg/{m.py,x.png}}, plus a sibling outside."""
    proj = tmp_path / "repo" / "proj"
    (proj / "docs" / "sub").mkdir(parents=True)
    (proj / "pkg").mkdir()
    for f in (
        "mkdocs.yml",
        "docs/a.md",
        "docs/sub/b.md",
        "pkg/m.py",
        "pkg/x.png",
        "pkg/my file.py",
    ):
        (proj / f).write_text("")
    (tmp_path / "repo" / "README.md").write_text("")
    (tmp_path / "other.md").write_text("")
    return proj


def _config(tree: Path) -> dict:
    return {
        "docs_dir": str(tree / "docs"),
        "config_file_path": str(tree / "mkdocs.yml"),
        "repo_url": BASE + "/",
        "markdown_extensions": ["fenced_code"],
    }


def _page(page: str = "a.md"):
    return SimpleNamespace(file=SimpleNamespace(src_uri=page))


def _site_file(src: str, out: str, content: bytes, *, title: str = "Page", generated_by=None, html=None):
    return SimpleNamespace(
        src_uri=src, dest_uri=out, url=out.removesuffix("index.html"),
        content_bytes=content, generated_by=generated_by,
        page=SimpleNamespace(title=title, content=html, toc=SimpleNamespace(items=[])),
    )


def _render(tree: Path, markdown: str, page: str = "a.md") -> str:
    return hooks.on_page_markdown(markdown, _page(page), _config(tree), None)


def _convert(tree: Path, markdown: str, page: str = "a.md") -> str:
    """Render ``markdown`` the way the site does: the hook's extension plus the configured ones."""
    md_lib = pytest.importorskip("markdown")
    config = _config(tree)
    config["markdown_extensions"].append("admonition")
    hooks.on_config(config)
    hooks.on_page_markdown(markdown, _page(page), config, None)
    return md_lib.Markdown(extensions=list(config["markdown_extensions"])).convert(markdown)


def _element(tree: Path, tag: str, attr: str, target: str, page: str = "a.md"):
    # Literal fixture built in this test, not parsed untrusted XML.
    root = ET.fromstring(f'<div><{tag} {attr}="{target}">x</{tag}></div>')  # nosec B314
    hooks.rewrite_tree(root, _page(page), _config(tree))
    return root.find(tag)


def test_site_publishes_markdown_and_agent_index(tmp_path: Path, tree: Path) -> None:
    # docs/llms-txt.md promises source URLs, scoped indexes and both Markdown URL forms.
    pages = [
        _site_file("README.md", "index.html", b"# Dokimi\n"),
        _site_file("start/README.md", "start/index.html", (
            b"---\r\nmetadata: private-to-the-build\r\n---\r\n# Start here\r\n\r\n"
            b"[Setup](setup.md) [Back here](#start-here)\r\n\r\n`[Example](example.md)`\r\n"
        ), title="Start here"),
        _site_file("quickstart.md", "quickstart/index.html", b"# Q&A pipeline\n\n[Start](start/README.md)\n"),
        _site_file("reference/cli/index.md", "reference/cli/index.html", b"# CLI reference\n", generated_by="gen-files"),
        _site_file("start/setup.md", "start/setup/index.html", b"# Setup\n", title="Setup [local]"),
    ]
    files = SimpleNamespace(documentation_pages=lambda: reversed(pages))
    config = {**_config(tree), "site_dir": str(tmp_path), "site_url": "https://example.test/dokimi/"}

    hooks.on_env(None, config, files)

    index = (tmp_path / "llms.txt").read_text(encoding="utf-8")
    assert index.startswith("# Dokimi\n")
    assert "https://example.test/dokimi/start/index.md" in index
    for page in ("installation", "system-requirements", "troubleshooting", "faq"):
        assert f"https://example.test/dokimi/{page}/index.md" in index
    assert "https://example.test/dokimi/start/product-skill/index.md): Give" in index
    assert "https://example.test/dokimi/start/create-skill/index.md): Interview" in index
    assert "https://example.test/dokimi/start/llms.txt" in index
    assert "https://example.test/dokimi/llms-full.txt" in index
    assert (tmp_path / "index.md").read_bytes() == pages[0].content_bytes
    assert (tmp_path / "index.html.md").read_bytes() == pages[0].content_bytes
    assert (tmp_path / "start/index.md").read_bytes() == pages[1].content_bytes
    assert (tmp_path / "start/README.md").read_bytes() == pages[1].content_bytes
    assert "[Setup](https://example.test/dokimi/start/setup.md)" in (tmp_path / "start.md").read_text(encoding="utf-8")
    assert (tmp_path / "quickstart.md").read_bytes() == pages[2].content_bytes
    for name in ("index.md", "index.html.md"):
        assert "[Start](https://example.test/dokimi/start/README.md)" in (
            tmp_path / "quickstart" / name
        ).read_text(encoding="utf-8")
    assert (tmp_path / "reference/cli/index.md").read_bytes() == pages[3].content_bytes
    scoped = (tmp_path / "start/llms.txt").read_text(encoding="utf-8")
    assert "[Setup \\[local\\]](https://example.test/dokimi/start/setup/index.md)" in scoped
    assert "https://example.test/dokimi/quickstart/index.md" not in scoped
    full = (tmp_path / "llms-full.txt").read_text(encoding="utf-8")
    assert full.count("# Start here") == 1
    assert full.index("# Q&A pipeline") < full.index("# CLI reference") < full.index("# Start here")
    assert "[Published page](https://example.test/dokimi/start/index.md)" in full
    assert "[Setup](https://example.test/dokimi/start/setup.md)" in full
    assert "[Back here](https://example.test/dokimi/start/index.md#start-here)" in full
    assert "`[Example](example.md)`" in full
    assert "metadata: private-to-the-build" not in full


def test_api_markdown_includes_rendered_reference(tmp_path: Path, tree: Path) -> None:
    pytest.importorskip("markdownify")
    config = {**_config(tree), "site_dir": str(tmp_path), "site_url": "https://example.test/dokimi/"}
    page = _site_file("reference/api/dokimi/index.md", "reference/api/dokimi/index.html", b"::: dokimi\n",
                      generated_by="gen-files", title="dokimi", html=(
                          '<h2 id="dokimi">dokimi<a class="headerlink" href="#dokimi">¶</a></h2>'
                          '<p>Run a <a href="runner/#dokimi.runner"><code>benchmark</code></a>.</p>'
                      ))

    hooks.on_env(None, config, SimpleNamespace(documentation_pages=lambda: [page]))

    for uri in ("reference/api/dokimi/index.md", "reference/api/dokimi/index.html.md",
                "reference/api/dokimi.md", "llms-full.txt"):
        markdown = (tmp_path / uri).read_text(encoding="utf-8")
        assert "## dokimi" in markdown
        assert "[`benchmark`](https://example.test/dokimi/reference/api/dokimi/runner/#dokimi.runner)" in markdown
        assert "::: dokimi" not in markdown and "¶" not in markdown
    for scope in ("reference", "reference/api", "reference/api/dokimi"):
        assert "[dokimi](https://example.test/dokimi/reference/api/dokimi/index.md)" in (
            tmp_path / scope / "llms.txt"
        ).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("html", "alternate", "index"),
    [
        ("index.html", "index.md", "llms.txt"),
        ("start/index.html", "start/index.md", "start/llms.txt"),
        ("installation/index.html", "installation/index.md", "installation/llms.txt"),
        ("reference/cli/index.html", "reference/cli/index.md", "reference/cli/llms.txt"),
        ("reference/api/dokimi/index.html", "reference/api/dokimi/index.md", "reference/api/dokimi/llms.txt"),
    ],
)
def test_markdown_alternate_points_only_to_published_copies(html, alternate, index) -> None:
    page = SimpleNamespace(file=SimpleNamespace(dest_uri=html))
    context = hooks.on_page_context({}, page, {}, None)
    assert context == {"markdown_alternate": alternate, "llms_index": index}


def test_published_markdown_checks_local_link_targets(tmp_path: Path, caplog) -> None:
    site_url = "https://example.test/dokimi/"
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/index.html").touch()
    (tmp_path / "docs/my image.png").touch()
    (tmp_path / "index.md").write_text(
        "[directory](docs/?plain=1#section) ![image](docs/my%20image.png)\n"
        "[external](https://example.test/another/project/)\n"
        "[escaping](../README.md) [missing][ref]\n\n"
        "[ref]: docs/missing.md\n\n"
        '<a href="docs/missing.html">missing HTML target</a>\n\n'
        "`[example](invalid-example.md)`\n",
        encoding="utf-8",
    )
    (tmp_path / "llms.txt").write_text(
        f"- [Home]({site_url}index.md)\n- [Missing]({site_url}missing.md)\n", encoding="utf-8"
    )
    (tmp_path / "llms-full.txt").write_text(f"[Missing]({site_url}missing.md)\n", encoding="utf-8")

    hooks.on_post_build({"site_url": site_url, "site_dir": str(tmp_path)})

    assert caplog.messages == [
        "Published Markdown 'index.md' links to missing site file '../README.md'",
        "Published Markdown 'index.md' links to missing site file 'docs/missing.html'",
        "Published Markdown 'index.md' links to missing site file 'docs/missing.md'",
        "Published Markdown 'llms-full.txt' links to missing site file 'https://example.test/dokimi/missing.md'",
        "Published Markdown 'llms.txt' links to missing site file 'https://example.test/dokimi/missing.md'",
    ]


def test_published_quickstart_links_to_repository(tmp_path: Path) -> None:
    # docs/llms-txt.md describes how Markdown links reach the source repository.
    project = Path(__file__).resolve().parents[1]
    page = _site_file("quickstart.md", "quickstart/index.html", (project / "docs/quickstart.md").read_bytes())
    config = {**_config(project), "repo_url": "https://github.com/intel/dokimi",
              "site_dir": str(tmp_path), "site_url": "https://example.test/dokimi/"}

    hooks.on_env(None, config, SimpleNamespace(documentation_pages=lambda: [page]))

    copy = (tmp_path / "quickstart.md").read_text(encoding="utf-8")
    assert "[`data/README.md`](https://github.com/intel/dokimi/blob/main/dokimi/data/README.md)" in copy


def test_markdown_copy_preserves_examples_and_rewrites_links(tree: Path, tmp_path: Path) -> None:
    # docs/llms-txt.md promises that repository links work from Markdown copies.
    source = rb"""# Guide

`[unchanged](../../../README.md)`
[Literal path with a Markdown escape](dokimi\-link-0/page)

[`example`](../../../README.md?plain=1#section "Readme title")
[local](b.md#section) [anchor](#section) [external](https://example.test/../a)
[missing](../missing.md) [reference][source]

[source]: <../../pkg/my file.py> 'File title'

> [Directory](
> ../../pkg/)

![image](../../pkg/x.png) ![reference image][picture]

[picture]: ../../pkg/x.png

<!-- [unchanged](../../../README.md) -->

```markdown
[unchanged](../../../README.md)
```

    [unchanged](../../../README.md)
""".replace(b"\n", b"\r\n")
    page = _site_file("sub/README.md", "sub/index.html", source)
    config = {**_config(tree), "site_dir": str(tmp_path), "site_url": "https://example.test/dokimi/"}

    hooks.on_env(None, config, SimpleNamespace(documentation_pages=lambda: [page]))

    expected = (
        source.replace(b"../../../README.md?plain=1#section", f"{BASE}/blob/main/README.md?plain=1#section".encode())
        .replace(b"../../pkg/my file.py", f"{BASE}/blob/main/proj/pkg/my%20file.py".encode())
        .replace(b"../../pkg/)", f"{BASE}/tree/main/proj/pkg)".encode())
        .replace(b"../../pkg/x.png", f"{BASE}/raw/main/proj/pkg/x.png".encode())
    )
    assert (tmp_path / "sub/README.md").read_bytes() == expected
    assert (tmp_path / "sub/index.md").read_bytes() == expected


def site_html(tree: Path, source: str, page: str = "a.md") -> str:
    markdown = pytest.importorskip("markdown")
    config = _config(tree)
    hooks.on_config(config)
    source = hooks.on_page_markdown(source, _page(page), config, None)
    return markdown.markdown(source, extensions=list(config["markdown_extensions"]))


@pytest.mark.parametrize(
    ("tag", "attr", "target", "out"),
    [
        ("a", "href", "../pkg/m.py#L3", f"{BASE}/blob/main/proj/pkg/m.py#L3"),
        ("a", "href", "../pkg/", f"{BASE}/tree/main/proj/pkg"),
        ("img", "src", "../pkg/x.png", f"{BASE}/raw/main/proj/pkg/x.png"),
        ("a", "href", "../pkg/x.png", f"{BASE}/blob/main/proj/pkg/x.png"),
        ("a", "href", "../../README.md", f"{BASE}/blob/main/README.md"),
        ("a", "href", "sub/b.md#h", "sub/b.md#h"),
        ("a", "href", "https://e.com/a", "https://e.com/a"),
        ("a", "href", "#h", "#h"),
        ("a", "href", "../pkg/gone.py", "../pkg/gone.py"),
        ("a", "href", "../pkg/m.py?plain=1#L3", f"{BASE}/blob/main/proj/pkg/m.py?plain=1#L3"),
        ("a", "href", "../pkg/m.py?plain=1", f"{BASE}/blob/main/proj/pkg/m.py?plain=1"),
        ("a", "href", "../pkg/my%20file.py", f"{BASE}/blob/main/proj/pkg/my%20file.py"),
        ("a", "href", "../pkg/my file.py", f"{BASE}/blob/main/proj/pkg/my%20file.py"),
    ],
)
def test_links_out_of_docs_point_at_github(
    tree: Path, tag: str, attr: str, target: str, out: str
) -> None:
    el = _element(tree, tag, attr, target)
    assert el is not None and el.get(attr) == out


def test_a_title_on_a_link_is_kept(tree: Path) -> None:
    # Literal fixture, not parsed untrusted XML.
    root = ET.fromstring('<div><a href="../pkg/m.py" title="title">x</a></div>')  # nosec B314
    hooks.rewrite_tree(root, _page(), _config(tree))
    link = root.find("a")
    assert link is not None
    assert link.get("href") == f"{BASE}/blob/main/proj/pkg/m.py"
    assert link.get("title") == "title"


def test_a_link_to_a_missing_file_is_left_for_mkdocs_to_report(tree: Path) -> None:
    """Rewriting it would hide the broken link from --strict."""
    assert 'href="../pkg/gone.py"' in site_html(tree, "[x](../pkg/gone.py)")


def test_a_link_out_of_the_repository_warns_with_the_page(
    tree: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = ET.fromstring('<div><a href="../../../../other.md">x</a></div>')  # nosec B314
    with caplog.at_level(logging.WARNING):
        hooks.rewrite_tree(root, _page("sub/b.md"), _config(tree))
    link = root.find("a")
    assert link is not None and link.get("href") == "../../../../other.md"
    assert "'sub/b.md'" in caplog.text and "outside the repository" in caplog.text


def test_nested_list_with_two_spaces_is_flagged() -> None:
    src = "- a\n  - b\n"
    site = "<ul><li>a</li><li>b</li></ul>"  # what Python-Markdown makes of it
    assert "depth 2 on GitHub but 1" in hooks.list_mismatch(src, site)


def test_list_run_into_a_paragraph_is_flagged() -> None:
    src = "Text:\n- a\n- b\n"
    site = "<p>Text:\n- a\n- b</p>"
    assert "'a', is not a list item on the site" in hooks.list_mismatch(src, site)


def test_matching_lists_pass() -> None:
    src = "Text:\n\n- a\n    - b\n"
    site = "<p>Text:</p><ul><li>a<ul><li>b</li></ul></li></ul>"
    assert hooks.list_mismatch(src, site) is None


def test_front_matter_list_is_not_a_page_list() -> None:
    src = "---\ndepends_on:\n  - a/b.py\n---\n<!-- header -->\n\n- a\n"
    assert hooks.list_mismatch(src, "<ul><li>a</li></ul>") is None


@pytest.mark.parametrize(
    "text",
    [
        "---\r\ndepends_on:\r\n  - a/**\r\n---\r\n- a\r\n",
        "\ufeff---\ndepends_on:\n  - a/**\n---\n- a\n",
        "---\ndepends_on:\n  - a/**\n---\n- a",
        "\ufeff---\r\ndepends_on:\r\n  - a/**\r\n---\r\n- a\r\n",
    ],
)
def test_front_matter_with_crlf_or_bom_is_not_a_page_list(text) -> None:
    assert hooks.list_mismatch(text, "<ul><li>a</li></ul>") is None


def test_front_matter_only_page_without_final_newline_is_stripped() -> None:
    """The closing `---` is the last bytes of the file: no newline after it."""
    assert hooks.list_mismatch("---\ndepends_on:\n  - a/**\n---", "") is None


def test_a_link_inside_a_fence_is_not_rewritten(tree: Path) -> None:
    src = "```\n[x](../pkg/m.py)\n```\n"
    assert "github.com" not in _render(tree, src)
    html = site_html(tree, src)
    assert "github.com" not in html and "../pkg/m.py" in html


def test_a_link_inside_inline_code_is_not_rewritten(tree: Path) -> None:
    src = "See `[x](../pkg/m.py)` before editing.\n"
    assert "github.com" not in _render(tree, src)
    assert "github.com" not in site_html(tree, src)


def test_a_link_inside_an_indented_code_block_is_not_rewritten(tree: Path) -> None:
    src = "    [x](../pkg/m.py)\n"
    assert "github.com" not in _render(tree, src)
    assert "github.com" not in site_html(tree, src)


def test_a_reference_definition_inside_a_fence_is_not_rewritten(tree: Path) -> None:
    src = "```toml\n[tool]: ../pkg/m.py\n```\n"
    assert _render(tree, src) == src
    assert "github.com" not in site_html(tree, src)


def test_a_titled_link_is_rewritten(tree: Path) -> None:
    html = site_html(tree, '[x](../pkg/m.py "title")')
    assert f'href="{BASE}/blob/main/proj/pkg/m.py"' in html
    assert 'title="title"' in html


def test_an_angle_bracket_link_is_rewritten(tree: Path) -> None:
    html = site_html(tree, "[x](<../pkg/m.py>)")
    assert f'href="{BASE}/blob/main/proj/pkg/m.py"' in html


def test_a_reference_image_uses_raw_not_blob(tree: Path) -> None:
    html = site_html(tree, "![x][pic]\n\n[pic]: ../pkg/x.png\n")
    assert f'src="{BASE}/raw/main/proj/pkg/x.png"' in html
    assert "/blob/" not in html


def test_a_linked_image_uses_raw_for_the_image_and_blob_for_the_link(tree: Path) -> None:
    html = site_html(tree, "[![x](../pkg/x.png)](../pkg/m.py)")
    assert f'src="{BASE}/raw/main/proj/pkg/x.png"' in html
    assert f'href="{BASE}/blob/main/proj/pkg/m.py"' in html


def test_a_relative_link_in_raw_html_warns(tree: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        _convert(tree, '<a href="../pkg/m.py">x</a>\n')
    assert "raw HTML" in caplog.text and "'a.md'" in caplog.text


def test_a_relative_link_in_raw_html_inside_an_admonition_warns(
    tree: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _convert(tree, '!!! note\n    <a href="../pkg/m.py">x</a>\n')
    assert "raw HTML" in caplog.text


@pytest.mark.parametrize(
    "src",
    [
        '<span data-src="example">x</span>\n',
        '<span title="href=example">x</span>\n',
        '<!-- <a href="../pkg/m.py">x</a> -->\n',
        '<a href="https://example.com/x">x</a>\n',
        '<a href="#anchor">x</a>\n',
    ],
)
def test_markup_that_is_not_a_relative_link_does_not_warn(
    tree: Path, caplog: pytest.LogCaptureFixture, src: str
) -> None:
    with caplog.at_level(logging.WARNING):
        _convert(tree, src)
    assert "raw HTML" not in caplog.text


def test_the_rewriter_is_registered_above_mkdocs_relpath(tree: Path) -> None:
    markdown = pytest.importorskip("markdown")
    config = _config(tree)
    hooks.on_config(config)
    md = markdown.Markdown(extensions=list(config["markdown_extensions"]))
    priority = next(
        item.priority for item in md.treeprocessors._priority if item.name == "dokimi_github_links"
    )
    assert priority > 0  # mkdocs registers relpath at 0; higher runs first


def test_raw_html_inside_a_fence_does_not_warn(
    tree: Path, caplog: pytest.LogCaptureFixture
) -> None:
    src = '```\n<a href="../pkg/m.py">x</a>\n```\n'
    with caplog.at_level(logging.WARNING):
        _convert(tree, src)
    assert "raw HTML" not in caplog.text


def test_a_relative_img_src_in_raw_html_warns(tree: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        _convert(tree, '<img src="../pkg/x.png">\n')
    assert "relative src in raw HTML" in caplog.text and "'a.md'" in caplog.text


def test_markdown_rendered_after_the_page_does_not_use_the_stale_page(tree: Path) -> None:
    md_lib = pytest.importorskip("markdown")
    config = _config(tree)
    hooks.on_config(config)
    page = SimpleNamespace(file=SimpleNamespace(src_uri="a.md", generated_by="gen"))
    hooks.on_page_markdown("", page, config, None)
    hooks.on_page_content("", page, config, None)
    html = md_lib.Markdown(extensions=list(config["markdown_extensions"])).convert(
        "[x](../pkg/m.py)"
    )
    assert "github.com" not in html and 'href="../pkg/m.py"' in html
