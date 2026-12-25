# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""MkDocs hooks: point links that leave ``docs/`` at GitHub, and check lists.

The pages link into the source tree with relative paths (``../dokimi/eval/judge.py``,
``../../README.md``), which resolve when the Markdown is read on GitHub. The site
only contains ``docs/``, so those links would 404 there. A treeprocessor rewrites
``a[href]`` and ``img[src]`` to ``<repo_url>/blob/main/<path>`` (``tree`` for
directories, ``raw`` for images) before mkdocs resolves them. Code is never
rewritten, because it is not a link element. Links inside ``docs/``, absolute URLs
and links whose target does not exist are left alone, so mkdocs reports a missing
target and ``--strict`` fails on it. An anchor into a file outside ``docs/`` is
not checked. A relative ``href`` or ``src`` in raw HTML cannot be rewritten here
(the parser stashes it); that page gets a warning instead.

The pages are written to read on GitHub too, and Python-Markdown parses lists
differently from GitHub: a nested item needs 4 spaces of indentation, and a list
right after a paragraph line needs a blank line before it. A page whose list items
nest differently on the site than under CommonMark gets a warning naming the first
item that differs, which fails ``--strict``.

The generated ``reference/*/SUMMARY.md`` nav files are kept out of the built site.
Guides and CLI reference pages are copied as Markdown; the API reference is
converted from rendered page content. Every page has Markdown beside its HTML,
with scoped indexes and a full text bundle.
"""

from __future__ import annotations

import logging
import posixpath
import re
from collections import defaultdict
from functools import partial
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlsplit

from markdown_it import MarkdownIt
from markdown_it.common.utils import unescapeAll

log = logging.getLogger("mkdocs.hooks.dokimi")

_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
# Set in on_page_markdown, read by the treeprocessor during the following convert,
# cleared in on_page_content. MkDocs renders one page at a time, after that hook
# returns; Markdown rendered outside a page body is not rewritten.
_page = None
_config = None


def _rewrite(target: str, *, image: bool, docs_dir: Path, repo_root: Path, base: str,
             page_dir: str, page_uri: str) -> str:
    if target.startswith(("#", "/")) or _SCHEME.match(target):
        return target
    rest, hsep, frag = target.partition("#")
    path, qsep, query = rest.partition("?")
    resolved = (docs_dir / page_dir / unquote(path)).resolve()
    if resolved.is_relative_to(docs_dir) or not resolved.exists():
        return target
    if not resolved.is_relative_to(repo_root):
        log.warning("Doc file '%s' links to '%s', which is outside the repository",
                    page_uri, target)
        return target
    rel = resolved.relative_to(repo_root).as_posix()
    kind = "tree" if resolved.is_dir() else "raw" if image else "blob"
    return f"{base}/{kind}/main/{quote(rel)}{qsep}{query}{hsep}{frag}"


def _page_rewriter(config, page_uri: str):
    docs_dir = Path(config["docs_dir"]).resolve()
    repo_root = Path(config["config_file_path"]).resolve().parents[1]
    base = config["repo_url"].rstrip("/")
    return partial(_rewrite, docs_dir=docs_dir, repo_root=repo_root, base=base,
                   page_dir=posixpath.dirname(page_uri), page_uri=page_uri)


def rewrite_tree(root, page, config) -> None:
    """Rewrite link and image targets on a parsed element tree. Code is not an element."""
    rewrite = _page_rewriter(config, page.file.src_uri)
    for el in root.iter():
        if el.tag == "a" and el.get("href"):
            el.set("href", rewrite(el.get("href"), image=False))
        elif el.tag == "img" and el.get("src"):
            el.set("src", rewrite(el.get("src"), image=True))


class _RawHtmlLinks(HTMLParser):
    """The ``href`` and ``src`` targets in the start tags of an HTML fragment."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ("href", "src") and value:
                self.found.append((name, value))


def _warn_raw_html(fragments, page) -> None:
    for fragment in fragments:
        parser = _RawHtmlLinks()
        parser.feed(fragment)
        for attr, url in parser.found:
            if url.startswith(("#", "/")) or _SCHEME.match(url):
                continue
            log.warning(
                "Doc file '%s' has a relative %s in raw HTML (%r); the site does not rewrite it",
                page.file.src_uri, attr, url,
            )


def on_config(config, **kwargs):
    """Register the link rewriter above mkdocs' ``relpath`` treeprocessor (priority 0)."""
    try:
        from markdown.extensions import Extension
        from markdown.treeprocessors import Treeprocessor
    except ImportError:
        log.warning("Python-Markdown is not installed; links that leave docs/ will 404 on the site")
        return config

    class _GithubLinks(Treeprocessor):
        def run(self, root):
            if _page is not None and _config is not None:
                rewrite_tree(root, _page, _config)
                _warn_raw_html(self.md.htmlStash.rawHtmlBlocks, _page)

    class _GithubLinksExtension(Extension):
        dokimi_github_links = True

        def extendMarkdown(self, md):
            md.treeprocessors.register(_GithubLinks(md), "dokimi_github_links", 15)

    extensions = config.setdefault("markdown_extensions", [])
    if not any(getattr(item, "dokimi_github_links", False) for item in extensions):
        extensions.append(_GithubLinksExtension())
    return config


def on_page_markdown(markdown, page, config, files):
    global _page, _config
    _page, _config = page, config
    return markdown


class _Items(HTMLParser):
    """The list items of an HTML fragment: (nesting depth, start of the item's text)."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.items: list[list] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("ul", "ol"):
            self.depth += 1
        elif tag == "li":
            self.items.append([self.depth, ""])

    def handle_endtag(self, tag):
        if tag in ("ul", "ol"):
            self.depth -= 1

    def handle_data(self, data):
        if self.items and len(self.items[-1][1]) < 60:
            self.items[-1][1] += data


def list_items(html: str) -> list[tuple[int, str]]:
    parser = _Items()
    parser.feed(html)
    return [(d, " ".join(text.split())[:60]) for d, text in parser.items]


_COMMONMARK = MarkdownIt("commonmark").enable("table")
# YAML front matter (a page's `depends_on`): mkdocs drops it and GitHub shows it as
# a table, so its list is neither side's list items. Supports optional UTF-8 BOM,
# flexible line endings (LF/CRLF), and handles pages ending without a final newline.
_FRONT_MATTER = re.compile(r"\A\ufeff?---[ \t]*\r?\n.*?\n---[ \t]*(?:\r?\n|$)", re.DOTALL)
_DESTINATION_START = re.compile(r"\](?:\(|:)[ \t]*(?:\r?\n[> \t]*)*")


def _mark_destinations(source: str, *, rebase_links: bool) -> tuple[str, dict[str, tuple[int, int, str]]]:
    # Inline tokens lack source offsets. Mark candidate destinations so the parser
    # can identify which spans are links while leaving code and other text intact.
    prefix = "dokimi-link-"
    unescaped = unescapeAll(source)
    while prefix in unescaped:
        prefix += "-"
    spans: dict[str, tuple[int, int, str]] = {}
    pieces = []
    previous = 0
    for match in _DESTINATION_START.finditer(source):
        start = match.end()
        dest = _COMMONMARK.helpers.parseLinkDestination(source, start, len(source))
        path = dest.str.partition("#")[0].partition("?")[0]
        if not dest.ok or (not rebase_links and ".." not in unquote(path).split("/")):
            continue
        marker = f"{prefix}{len(spans)}"
        offset = start + source.startswith("<", start)
        spans[marker] = (start, dest.pos, _COMMONMARK.normalizeLink(dest.str))
        pieces.extend((source[previous:offset], marker, "/"))
        previous = offset
    pieces.append(source[previous:])
    return "".join(pieces), spans


def _markdown_links(blocks):
    for block in blocks:
        for token in block.children or ():
            if token.type == "link_open":
                yield token.attrs["href"], False
            elif token.type == "image":
                yield token.attrs["src"], True


def _markdown_targets(source: str) -> tuple[set[str], set[str]]:
    env: dict = {}
    blocks = _COMMONMARK.parse(source, env)
    links = {ref["href"].partition("/")[0] for ref in env.get("references", {}).values()}
    images = set()
    for destination, image in _markdown_links(blocks):
        (images if image else links).add(destination.partition("/")[0])
    return links, images


def _published_destinations(source: str):
    blocks = _COMMONMARK.parse(_FRONT_MATTER.sub("", source, count=1))
    for destination, _ in _markdown_links(blocks):
        yield destination
    parser = _RawHtmlLinks()
    for block in blocks:
        if block.type == "html_block":
            parser.feed(block.content)
        for token in block.children or ():
            if token.type == "html_inline":
                parser.feed(token.content)
    for _, destination in parser.found:
        yield destination


def _rewrite_markdown(source: str, config, page_uri: str, *, page_url: str | None = None) -> str:
    marked, spans = _mark_destinations(source, rebase_links=page_url is not None)
    if not spans:
        return source
    links, images = _markdown_targets(_FRONT_MATTER.sub("", marked, count=1))
    rewrite = _page_rewriter(config, page_uri)
    for marker, (start, end, target) in reversed(spans.items()):
        if marker not in links and marker not in images:
            continue
        url = rewrite(target, image=marker in images)
        if page_url is not None:
            url = urljoin(page_url, url)
        if url == target:
            continue
        if source[start] == "<" or "(" in url or ")" in url:
            url = f"<{url}>"
        source = source[:start] + url + source[end:]
    return source


def list_mismatch(source: str, html: str) -> str | None:
    """How the site's lists differ from CommonMark's for ``source``; None if they match."""
    github = list_items(_COMMONMARK.render(_FRONT_MATTER.sub("", source, count=1)))
    site = list_items(html)
    for i, (g, s) in enumerate(zip(github, site, strict=False)):
        if g[1][:25] != s[1][:25]:
            return f"list item {i + 1} on GitHub, {g[1]!r}, is not a list item on the site"
        if g[0] != s[0]:
            return (f"list item {i + 1}, {g[1]!r}, is at depth {g[0]} on GitHub "
                    f"but {s[0]} on the site")
    if len(github) > len(site):
        n = len(site)
        return f"list item {n + 1} on GitHub, {github[n][1]!r}, is not a list item on the site"
    if len(github) < len(site):
        return f"{len(github)} list items on GitHub but {len(site)} on the site"
    return None


def on_nav(nav, config, files):
    # literate-nav has read the generated reference/*/SUMMARY.md by now (on_files);
    # without this they are also published as pages, in the sitemap and in search.
    from mkdocs.structure.files import InclusionLevel  # only here: the tests run without mkdocs

    for file in files:
        if file.generated_by and posixpath.basename(file.src_uri) == "SUMMARY.md":
            file.inclusion = InclusionLevel.EXCLUDED
    return nav


def on_page_context(context, page, config, nav):
    html = PurePosixPath(page.file.dest_uri)
    context["markdown_alternate"] = quote(html.with_suffix(".md").as_posix())
    context["llms_index"] = quote(html.with_name("llms.txt").as_posix())
    return context


def _api_markdown(file, site_url: str) -> str:
    from bs4 import BeautifulSoup
    from markdownify import MarkdownConverter

    page_url = urljoin(site_url, file.url)
    soup = BeautifulSoup(file.page.content, "html.parser")
    for headerlink in soup.select("a.headerlink"):
        headerlink.decompose()
    for element in soup.select("a[href], img[src]"):
        attr = "href" if element.name == "a" else "src"
        # Keep mkdocstrings' deep links to Python objects on their rendered HTML anchors.
        element[attr] = urljoin(page_url, element[attr])
    converter = MarkdownConverter(heading_style="atx")
    return converter.convert_soup(soup).strip() + "\n"


def _write_markdown(site: Path, target: PurePosixPath, text: str) -> None:
    file = site / target
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(text.encode("utf-8"))


def on_env(env, config, files):
    """Publish Markdown, scoped agent indexes and the complete text bundle."""
    site = Path(config["site_dir"])
    site_url = config["site_url"]
    bundle = ["# Dokimi documentation\n"]
    scopes: dict[PurePosixPath, list[str]] = defaultdict(list)
    for file in sorted(files.documentation_pages(), key=lambda file: file.dest_uri):
        html = PurePosixPath(file.dest_uri)
        canonical = html.with_suffix(".md")
        source_path = PurePosixPath(file.src_uri)
        page_url = urljoin(site_url, quote(canonical.as_posix()))
        if file.generated_by and source_path.parts[:2] == ("reference", "api"):
            body = content = _api_markdown(file, site_url)
            module = source_path.with_suffix("").parts[2:]
            title = ".".join(module[:-1] if module[-1] == "index" else module) or file.page.title
        else:
            source = file.content_bytes.decode("utf-8")
            content = _rewrite_markdown(source, config, file.src_uri)
            source_url = page_url if canonical.parent == source_path.parent else urljoin(site_url, quote(file.src_uri))
            body = _rewrite_markdown(_FRONT_MATTER.sub("", source, count=1), config, file.src_uri,
                                     page_url=source_url)
            headings = file.page.toc.items
            title = headings[0].title if headings else file.page.title

        targets = {source_path, canonical, html.with_suffix(".html.md")}
        if html.name == "index.html" and html.parent.parts:
            targets.add(PurePosixPath(f"{html.parent}.md"))
        for target in sorted(targets):
            _write_markdown(site, target, content if target.parent == source_path.parent else body)
        bundle.append(f"---\n\n[Published page]({page_url})\n\n{body.rstrip()}\n")
        entry = f"- [{_link_label(title)}]({page_url})\n"
        for scope in html.parents:
            if scope.parts:
                scopes[scope].append(entry)

    (site / "llms-full.txt").write_text("\n".join(bundle), encoding="utf-8")
    base = site_url.rstrip("/")
    sections = []
    for scope, entries in sorted(scopes.items()):
        heading = f"# Dokimi / {scope.as_posix()}\n\n> Documentation in the {scope.as_posix()} section.\n"
        _write_markdown(site, scope / "llms.txt", f"{heading}\n## Pages\n\n{''.join(entries)}"
                        f"\n## Optional\n\n- [Dokimi documentation index]({base}/llms.txt)\n")
        if len(scope.parts) == 1 and len(entries) > 1:
            sections.append(f"- [{_link_label(scope.name)}]({base}/{quote(scope.name)}/llms.txt): Browse the section.\n")

    (site / "llms.txt").write_text(
        f"""# Dokimi

> Compare AI-agent answers and task outcomes with and without documentation, skills, MCP sources or agent profiles.

## When to use

Use Dokimi to check agent guidance, compare context variants on the same inputs, or measure whether a change improves coding-task outcomes.

## When not to use

Use your project's test runner for a direct correctness check of a patch. Dokimi compares how agents perform on the checks you supply.

## Documentation

- [Overview]({base}/index.md): Choose what to measure and try a local check.
- [Start here]({base}/start/index.md): Set up Dokimi and choose a workflow by role.
- [Installation]({base}/installation/index.md): Install from PyPI or from a source checkout on Linux or Windows.
- [System requirements]({base}/system-requirements/index.md): Check Python, platforms, and prerequisites by workflow.
- [Troubleshooting]({base}/troubleshooting/index.md): Diagnose installation, provider, and runtime errors.
- [FAQ]({base}/faq/index.md): Find answers about inputs, credentials, and what Dokimi measures.
- [Start a product skill]({base}/start/product-skill/index.md): Give your agent a copyable assignment, run local checks and preview the cost.
- [Create a product skill]({base}/start/create-skill/index.md): Interview the owner, prepare cases and evaluate the draft.
- [Q&A pipeline walkthrough]({base}/quickstart/index.md): Run a model-backed evaluation from questions through judging and reporting.
- [External content]({base}/external-content/index.md): Supply skills, question sets, repositories and executable tasks.
- [All guides]({base}/documentation-index/index.md): Browse the documentation by topic.
- [CLI commands]({base}/reference/cli/index.md): Read usage and find help for individual subcommands.
- [API reference]({base}/reference/api/llms.txt): Find Markdown pages for Python modules and their rendered docstrings.

## Section indexes

{''.join(sections)}
## Optional

- [Full documentation]({base}/llms-full.txt): Read the guides and CLI and API reference in one file.
""",
        encoding="utf-8",
    )
    return env


# Autorefs resolves cross-references at priority -50.
on_env.mkdocs_priority = -60


def _link_label(title: str) -> str:
    return title.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def on_post_build(config):
    """Verify local targets in the published Markdown and index against the built site."""
    from dokimi.digest_entries import listed_entries

    site = Path(config["site_dir"]).resolve()
    site_url = config["site_url"]
    base = urlsplit(site_url)
    root = unquote(base.path)
    files = {site / "llms.txt", site / "llms-full.txt"}
    files.update(file for file in listed_entries(site) if file.suffix == ".md" or file.name == "llms.txt")
    for file in sorted(files):
        uri = file.relative_to(site).as_posix()
        page_url = urljoin(site_url, quote(uri))
        for destination in sorted(set(_published_destinations(file.read_text(encoding="utf-8")))):
            url = urlsplit(urljoin(page_url, destination))
            if (url.scheme, url.netloc) != (base.scheme, base.netloc):
                continue
            path = unquote(url.path)
            if path.startswith(root):
                target = (site / path[len(root):]).resolve()
                if target.is_relative_to(site) and (target.is_file() or (target / "index.html").is_file()):
                    continue
            elif urlsplit(destination).netloc:
                # An explicit URL outside this project can belong to another site on the same host.
                continue
            log.warning("Published Markdown '%s' links to missing site file %r", uri, destination)


def on_page_content(html, page, config, files):
    global _page, _config
    _page, _config = None, None
    if page.file.generated_by is None:  # the generated reference pages are not read on GitHub
        problem = list_mismatch(page.file.content_string, html)
        if problem:
            log.warning("Doc file '%s': %s. Indent nested items 4 spaces and put a blank "
                        "line before a list.", page.file.src_uri, problem)
    return html
