# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Fetch declared release evidence and parse the visible opening of a doc page."""

from __future__ import annotations

import asyncio
import os
import re
import stat
from collections.abc import Iterator
from html.parser import HTMLParser
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import idna
from markdown_it import MarkdownIt
from markdown_it.token import Token

from dokimi import markdown_blocks
from dokimi.frontmatter import parse_frontmatter

if TYPE_CHECKING:
    import httpx

_SOURCE_LIMIT = 4 * 1024 * 1024
_SOURCE_TIMEOUT = 20.0
_MARKDOWN = MarkdownIt("commonmark")
_HTML_EMBEDDABLE_HEAD = {"noscript", "script", "style", "template"}
_HTML_HEAD_TAGS = {"html", "head", "title", "base", "link", "meta"} | _HTML_EMBEDDABLE_HEAD
_HTML_DOCUMENT_STARTS = _HTML_HEAD_TAGS | {"body", "!doctype"}
_START_TAG = re.compile(r"\s*<(!doctype|[a-z][a-z0-9-]*)(?=[\s/>])", re.I)
_XML_DECLARATION = re.compile(r"\A\s*<\?xml\s[^?]*\?>", re.I)
_HTML_PREAMBLE = re.compile(
    r"""\s*(?:<!--.*?(?:-->|\Z)|<(noscript|script|style|template)(?=[\s>])"""
    r"""(?:[^>"']|"[^"]*"|'[^']*')*>.*?</\1\s*>)""",
    re.I | re.S,
)
_ASCII_SPACE = " \t\n\f\r"
_ASCII_SPACES = re.compile(f"[{_ASCII_SPACE}]+")


class EvidenceError(RuntimeError):
    def __init__(self, status: str, reason: str, *, http_status: int | None = None,
                 location: str | None = None, log_tail: str | None = None):
        super().__init__(reason)
        self.status = status
        self.http_status = http_status
        self.location = location
        self.log_tail = log_tail


def declared_sources(spec: dict[str, Any]) -> Iterator[tuple[str, str]]:
    if quickstart := spec.get("quickstart"):
        for phase in ("install", "run"):
            yield f"quickstart/{phase}/source", quickstart[phase]["source"]
    for group, fields in (("retirements", ("readme", "docs", "simple_api")),
                          ("listings", ("source",)), ("pages", ("source", "markdown"))):
        for index, item in enumerate(spec.get(group, [])):
            for field in fields:
                module_ignores = group == "retirements" and item.get("scope") == "module" and field != "docs"
                if field in item and not module_ignores:
                    yield f"{group}/{index}/{field}", item[field]
    for name, target in spec.get("docs_files", {}).items():
        yield f"docs_files/{name}", target


def source_url(target: str) -> bool:
    """Distinguish HTTP(S) evidence from local paths and reject malformed targets."""
    if "\0" in target:
        raise EvidenceError("FAIL", "source must not contain a NUL character")
    if "://" not in target and not target.lower().startswith(("http:", "https:")):
        return False
    try:
        parts = urlsplit(target)
        if parts.scheme not in {"http", "https"}:
            raise EvidenceError("FAIL", "source must be a local path or an HTTP(S) URL")
        if parts.username is not None or "?" in target or "#" in target:
            raise EvidenceError("FAIL", "source URL must omit credentials, query and fragment")
        host = parts.hostname
        if not host:
            raise EvidenceError("FAIL", "source URL must name a host")
        if re.search(r"[\x00-\x20\x7f]", parts.netloc) or re.search(r"[\x00-\x1f\x7f]", target):
            raise EvidenceError("FAIL", "invalid source URL")
        _ = parts.port
        if not host.isascii():
            idna.encode(host)
    except ValueError as exc:
        raise EvidenceError("FAIL", "invalid source URL") from exc
    return True


def read_source(target: str, base: Path, *, accept: str = "text/html, text/plain, application/json") -> str:
    remote = source_url(target)
    try:
        if remote:
            text, _ = asyncio.run(_read_remote_source(target, accept, for_snapshot=False))
            return text
        return _read_local_source(base / target)
    except EvidenceError as exc:
        exc.location = target
        raise


def read_http_source(target: str, *, accept: str = "text/html, text/plain, application/json") -> tuple[str, int | None]:
    """Read archivable HTTP evidence and report only direct HTTP statuses."""
    return asyncio.run(_read_remote_source(target, accept, for_snapshot=True))


async def _read_remote_source(target: str, accept: str, *, for_snapshot: bool) -> tuple[str, int | None]:
    try:
        import httpx
    except ModuleNotFoundError as exc:
        if exc.name != "httpx":
            raise
        raise EvidenceError("INCONCLUSIVE", "online evidence requires httpx from the full Dokimi package") from exc
    body_status = None
    # One deadline also covers redirects and responses that keep sending bytes
    # often enough to avoid the HTTP client's inactivity timeout.
    try:
        async with asyncio.timeout(_SOURCE_TIMEOUT), httpx.AsyncClient(timeout=_SOURCE_TIMEOUT) as client:
            headers = {"Accept": accept, "Accept-Encoding": "identity"}
            request = client.build_request("GET", target, headers=headers)
            for redirects in range(client.max_redirects + 1):
                response = await client.send(request, stream=True)
                try:
                    if response.next_request is None:
                        status = None if for_snapshot and redirects else response.status_code
                        body_status = status if for_snapshot else None
                        return await _remote_text(response, status, for_snapshot=for_snapshot), status
                    request = response.next_request
                finally:
                    # Automatic redirect following buffers the preceding response.
                    await response.aclose()
    except TimeoutError as exc:
        raise EvidenceError("INCONCLUSIVE", "source exceeded the download deadline", http_status=body_status) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise EvidenceError("INCONCLUSIVE", "could not reach source", http_status=body_status) from exc
    raise EvidenceError("INCONCLUSIVE", "source exceeded the redirect limit")


async def _remote_text(response: httpx.Response, status: int | None, *, for_snapshot: bool) -> str:
    if response.status_code in {404, 410}:
        raise EvidenceError("FAIL", "source does not exist", http_status=status)
    if response.status_code != 200:
        raise EvidenceError("INCONCLUSIVE", f"source returned HTTP {response.status_code}", http_status=status)
    body_status = status if for_snapshot else None
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise EvidenceError("INCONCLUSIVE", "source sent compressed evidence despite requesting identity",
                            http_status=body_status)
    data = bytearray()
    async for chunk in response.aiter_raw(chunk_size=64 * 1024):
        if len(data) + len(chunk) > _SOURCE_LIMIT:
            raise EvidenceError("INCONCLUSIVE", "source exceeds the evidence size limit", http_status=body_status)
        data.extend(chunk)
    text = data.decode(response.encoding or "utf-8", errors="replace")
    if for_snapshot and len(text.encode("utf-8", errors="replace")) > _SOURCE_LIMIT:
        raise EvidenceError("INCONCLUSIVE", "decoded source exceeds the evidence size limit", http_status=status)
    return text


def _require_regular(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise EvidenceError("FAIL", "local source must be a regular file")
    if info.st_size > _SOURCE_LIMIT:
        raise EvidenceError("INCONCLUSIVE", "source exceeds the evidence size limit")


def _read_local_source(path: Path) -> str:
    try:
        _require_regular(path.stat())
        # If another process swaps in a pipe between stat and open, opening must still return.
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            _require_regular(os.fstat(handle.fileno()))
            data = handle.read(_SOURCE_LIMIT + 1)
    except FileNotFoundError as exc:
        raise EvidenceError("FAIL", "source does not exist") from exc
    except OSError as exc:
        raise EvidenceError("INCONCLUSIVE", "source could not be read as text") from exc
    if len(data) > _SOURCE_LIMIT:
        raise EvidenceError("INCONCLUSIVE", "source exceeds the evidence size limit")
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError as exc:
        raise EvidenceError("INCONCLUSIVE", "source could not be read as text") from exc


class _Lead(HTMLParser):
    _NESTED_DOCUMENTS = {"svg", "template"}
    _IGNORED = {"header", "nav", "aside", "footer"} | _NESTED_DOCUMENTS | _HTML_EMBEDDABLE_HEAD
    _TEXT = {"h1", "h2", "h3", "p", "pre", "li"}
    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    _LISTS = {"menu", "ol", "ul"}
    _P_BLOCKS = {
        "address", "article", "aside", "blockquote", "dd", "details", "div", "dl", "dt", "fieldset", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "li",
        "main", "nav", "p", "pre", "search", "section", "table",
    } | _LISTS
    _P_PARENTS = _P_BLOCKS | {"body", "html", "td", "th"}

    def __init__(self, *, inline: bool = False):
        super().__init__()
        self.title = ""
        self.parts: list[str] = []
        self._inline = inline
        self._inline_at_boundary = False
        self._inline_previous_prose = False
        self._skip: list[str] = []
        self._active: str | None = None
        self._div_depth = 0
        self._in_head = True  # HTML permits the opening <head> tag to be omitted.
        self._in_body: bool | None = None  # None until the explicit or implicit body starts.
        self._found_title = False
        self._landmark: str | None = None  # The tag of the open main landmark, as in docs/start/automation.md.
        self._landmark_depth = 0  # mutation-ok[delete-statement,bump-int]: set to 1 whenever a landmark opens, read only then
        self._landmark_parts: set[int] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self._inline and self._in_body is None and tag not in _HTML_HEAD_TAGS and not self._skip:
            self._in_head = False
            self._in_body = True
        if self._skip_start(tag, attrs):
            self._inline_at_boundary = self._inline
            return
        if tag == "br" and (self._inline or self._active not in {None, "title"}):
            self._inline_at_boundary = self._inline
            self.handle_data(" ")
            self._inline_at_boundary = self._inline
        if self._inline:
            return
        if tag == "title" and self._in_head and not self._found_title:
            self._found_title = True
            self._active = tag
        elif self._in_body:
            self._open_landmark(tag, attrs)
            self._start_body_block(tag)

    def _start_body_block(self, tag: str) -> None:
        if tag == "div":
            self._div_depth += 1
            self._active = None
        elif tag in self._TEXT:
            self._active = tag
            self._add_part("")
        elif self._active == "div" and tag in self._P_BLOCKS:
            self._active = None

    def _open_landmark(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._landmark is None:
            if tag not in self._VOID and _main_landmark(tag, attrs):
                self._landmark, self._landmark_depth = tag, 1
                self._active = None  # The text before the landmark ends here, so none of what follows joins it.
        elif tag == self._landmark:
            self._landmark_depth += 1

    def _close_landmark(self, tag: str) -> None:
        if tag == self._landmark:
            self._landmark_depth -= 1
            if not self._landmark_depth:
                self._landmark = None
                self._active = None  # An omitted `</p>` ends here: the text after the landmark is its own block.

    def _add_part(self, text: str) -> None:
        if self._landmark is not None:
            self._landmark_parts.add(len(self.parts))
        self.parts.append(text)

    def blocks(self) -> list[str]:
        """The text blocks inside the main landmarks when they hold one, else all (docs/start/automation.md, `retirements`)."""
        found = [(index, part) for index, part in enumerate(self.parts) if part.strip()]
        inside = [part for index, part in found if index in self._landmark_parts]
        return inside or [part for _, part in found]

    def _skip_start(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if self._skip and self._inside_hidden(tag):
            return True
        if tag not in self._IGNORED and not any(name == "hidden" for name, _ in attrs):
            return False
        if tag not in self._VOID:
            self._skip.append(tag)
        return True

    def _inside_hidden(self, tag: str) -> bool:
        if self._skip[-1] in self._NESTED_DOCUMENTS:
            if tag in self._NESTED_DOCUMENTS:
                self._skip.append(tag)
            return True
        root = self._skip[0]
        closes_paragraph = root == "p" and tag in self._P_BLOCKS
        closes_item = self._skip == ["li"] and tag == "li"
        if closes_paragraph or closes_item:
            self._skip.clear()
            return False
        # A new item inside a nested list remains inside the hidden outer item.
        tracked_tags = self._LISTS if root == "li" else {root}
        if tag in tracked_tags or tag in self._NESTED_DOCUMENTS:
            self._skip.append(tag)
        return True

    def _end_hidden(self, tag: str) -> bool:
        if tag == self._skip[-1]:
            self._skip.pop()
            return True
        elif self._skip == ["p"] and tag in self._P_PARENTS:
            self._skip.clear()
        elif self._skip == ["li"] and tag in self._LISTS:
            self._skip.clear()
        return bool(self._skip)

    def handle_endtag(self, tag: str) -> None:
        if self._skip and self._end_hidden(tag):
            return
        if self._inline:
            return
        self._close_landmark(tag)
        if tag == "head":
            self._in_head = False
        elif tag == "body":
            self._in_body = False
            self._active = None
            self._div_depth = 0
        elif tag == "div" and self._div_depth:
            self._div_depth -= 1
            self._active = None
        elif self._active == tag or (self._active == "div" and tag in self._P_BLOCKS):
            self._active = None

    def handle_data(self, data: str, *, prose: bool = True) -> None:
        if self._skip:
            return
        if self._inline:
            # Collapse ordinary prose spaces where markup inserts or removes a boundary.
            if self._inline_at_boundary and prose and self._inline_previous_prose and self.parts[-1].endswith(" "):
                data = data.lstrip(" ")
            if data:
                self.parts.append(data)
                self._inline_previous_prose = prose
                self._inline_at_boundary = False
        elif self._active == "title":
            self.title += data
        elif self._active is not None:
            self.parts[-1] += data
        elif (self._div_depth or self._landmark is not None) and data.strip():
            self._active = "div"  # Bare text in the open landmark is a block, as in a `div` (`<main>`, `role="main"`).
            self._add_part(data)

    def take_inline_text(self) -> str:
        text = "".join(self.parts)
        self.parts.clear()
        self._inline_at_boundary = False
        self._inline_previous_prose = False
        return text


def page_lead(content: str, lines: int = 5) -> tuple[str, str]:
    content = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    visible = re.sub(r"<!--.*?(?:-->|$)", "", content, flags=re.S)
    if (html_lead := _html_lead(content, _opening_tag(visible), lines)) is not None:
        return html_lead
    opening = _markdown_lines(_markdown_body(content))
    return next(opening, ""), " ".join(islice(opening, lines))


def is_html_document(content: str) -> bool:
    """Recognize an HTML document's opening without searching Markdown examples."""
    opening = _XML_DECLARATION.sub("", content.lstrip("\ufeff"), count=1)
    offset = 0
    while prefix := _HTML_PREAMBLE.match(opening, offset):
        offset = prefix.end()
    tag = _opening_tag(opening, offset)
    return tag in _HTML_DOCUMENT_STARTS and tag not in _HTML_EMBEDDABLE_HEAD


def _opening_tag(content: str, offset: int = 0) -> str:
    match = _START_TAG.match(content, offset)
    return match[1].lower() if match else ""


def _html_lead(content: str, tag: str, lines: int) -> tuple[str, str] | None:
    if tag not in _HTML_DOCUMENT_STARTS:
        return None
    page = _Lead()
    page.feed(content)
    if tag in _HTML_EMBEDDABLE_HEAD and not (page.title or page.parts):
        return None  # These blocks can also appear at the start of Markdown.
    opening = " ".join(page.blocks()[:lines])
    return " ".join(page.title.split()), " ".join(opening.split())


def _main_landmark(tag: str, attrs: list[tuple[str, str | None]]) -> bool:
    """A `main` element, or a first ARIA role of `main` in any ASCII case (ARIA's fallback to a later role is not modelled)."""
    if tag == "main":
        return True
    role = next((value for name, value in attrs if name == "role"), None) or ""
    first = _ASCII_SPACES.split(role.strip(_ASCII_SPACE))[0]
    return first.lower() == "main"


def _markdown_body(content: str) -> str:
    candidate = re.sub(r"\A(?:[ \t\n]*<!--.*?-->)*(?:[ \t]*\n)*", "", content, flags=re.S)
    fence, _, after_fence = candidate.partition("\n")
    first_field = after_fence.partition("\n")[0].strip()
    # A leading rule separated from the document, or followed by a Markdown
    # heading, can also look like YAML when the prose uses a colon.
    if fence.rstrip() == "---" and first_field and not first_field.startswith("#"):
        metadata, body = parse_frontmatter(candidate)
        if metadata:
            return body
    return content


def _markdown_lines(content: str) -> Iterator[str]:
    # A raw HTML container can open in one token and close after Markdown
    # paragraphs, so keep its visibility state across block boundaries.
    parser = _Lead(inline=True)
    for token in _MARKDOWN.parse(content):
        if token.type == "inline":
            _feed_inline_tokens(parser, token.children or [])
        elif token.type == "html_block":
            parser.feed(token.content)
        elif token.type in {"fence", "code_block"}:
            parser.handle_data(token.content, prose=False)
        else:
            continue
        for line in parser.take_inline_text().split("\n"):
            if line.strip():
                yield line.strip() if token.type == "html_block" else line


def _feed_inline_tokens(parser: _Lead, tokens: list[Token]) -> None:
    for token in tokens:
        if token.type == "html_inline":
            parser.feed(token.content)
        elif token.type in {"text", "code_inline"}:
            parser.handle_data(token.content, prose=token.type == "text")
        elif token.type in {"softbreak", "hardbreak"}:
            parser.parts.append("\n")


def fenced_block(content: str, index: int) -> str:
    fences = markdown_blocks.read(content).fences
    if index <= len(fences):
        if not fences[index - 1].closed:
            raise EvidenceError("INCONCLUSIVE", f"fenced block {index} has no closing fence")
        return fences[index - 1].content
    raise EvidenceError("FAIL", f"document has no fenced block {index}")
