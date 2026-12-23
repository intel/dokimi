# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A page's opening is read from inside its main landmark (docs/start/automation.md, `retirements` and `pages`).

The rule under test: "On an HTML page that marks its content with a `main` element or `role="main"`, the blocks are
read from inside it, so the theme's links, sidebars and announcement bars outside it fall outside the check."
"""

import pytest

from dokimi.scorecard.release import check_items
from dokimi.scorecard.release_sources import page_lead
from tests.release_cli import run_release_check

# A Sphinx page of the Furo theme: the content column as the theme writes it, cut down to its links and controls,
# with their nesting, their `svg`s and their `visually-hidden` spans, then the page's own article.
FURO_HEAD = """<!doctype html>
<html class="no-js" lang="en">
  <head><meta charset="utf-8"/>
    <title>Quick Start Guide - Example 1.0 documentation</title>
  </head>
  <body>
  <div class="main">
    <div class="content">
      <div class="article-container">
        <a href="#" class="back-to-top muted-link">
          <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">
            <path d="M13 20h-2V8l-5.5 5.5-1.42-1.42L12 4.16l7.92 7.92-1.42 1.42L13 8v12z"></path>
          </svg>
          <span>Back to top</span>
        </a>
        <div class="content-icon-container">
          <div class="view-this-page">
  <a class="muted-link" href="_sources/quick_start_guide.rst.txt" title="View this page">
    <svg><use href="#svg-eye"></use></svg>
    <span class="visually-hidden">View this page</span>
  </a>
</div>"""
FURO_EDIT = """<div class="edit-this-page">
  <a class="muted-link" href="https://example.invalid/edit/main/docs/quick_start_guide.rst" rel="edit" title="Edit this page">
    <svg><use href="#svg-pencil"></use></svg>
    <span class="visually-hidden">Edit this page</span>
  </a>
</div>"""
FURO_TAIL = """<div class="theme-toggle-container theme-toggle-content">
            <button class="theme-toggle" aria-label="Toggle Light / Dark / Auto color theme">
              <svg class="theme-icon-when-auto-light"><use href="#svg-sun-with-moon"></use></svg>
              <svg class="theme-icon-when-auto-dark"><use href="#svg-moon-with-sun"></use></svg>
              <svg class="theme-icon-when-dark"><use href="#svg-moon"></use></svg>
              <svg class="theme-icon-when-light"><use href="#svg-sun"></use></svg>
            </button>
          </div>
          <label class="toc-overlay-icon toc-content-icon" for="__toc">
            <span class="icon"><svg><use href="#svg-toc"></use></svg></span>
          </label>
        </div>
        <article role="main" id="furo-main-content">
          <span class="target" id="quick-start-guide"></span><section id="id1">
<h1>Quick Start Guide<a class="headerlink" href="#id1" title="Link to this heading">&#182;</a></h1>
<p>Example is a library for arrays.</p>
<p>It runs on CPUs and GPUs.</p>
<p>This module is deprecated and replaced by example.next. Install it with pip install example.</p>
</section>
        </article>
      </div>
    </div>
  </div>
  </body>
</html>
"""
FURO = FURO_HEAD + FURO_TAIL
FURO_WITH_EDIT = FURO_HEAD + FURO_EDIT + FURO_TAIL
FURO_TITLE = "Quick Start Guide - Example 1.0 documentation"
FURO_OPENING = ("Quick Start Guide¶ Example is a library for arrays. It runs on CPUs and GPUs. "
                "This module is deprecated and replaced by example.next. Install it with pip install example.")
LEAD = {"id": "quickstart", "source": "quick_start_guide.html", "title": ["Quick Start Guide"],
        "lead": ["replaced by example.next"], "markdown": "quick_start_guide.md"}
RETIREMENT = {"package": "example", "module": "example", "final_version": "1.0", "successor": "example.next",
              "docs": "quick_start_guide.html", "scope": "module"}
BANNER_FAIL = {"status": "FAIL", "reason": "opening text needs a retirement banner naming the successor",
               "location": "quick_start_guide.html"}


def _page(tmp_path, html):
    (tmp_path / "quick_start_guide.html").write_text(html, encoding="utf-8")
    (tmp_path / "quick_start_guide.md").write_text("# Quick Start Guide\n\nExample is a library for arrays.\n",
                                                   encoding="utf-8")


def _banner(tmp_path, html):
    _page(tmp_path, html)
    spec = {"product": "example", "profile": "docs", "retirements": [RETIREMENT]}
    [row] = check_items(spec, tmp_path, 2, "example docs banner")
    return row


@pytest.mark.parametrize("html", [FURO, FURO_WITH_EDIT], ids=["view", "view-and-edit"])
def test_a_furo_page_opens_at_its_heading_not_at_the_theme_links(html):
    """automation.md, `retirements`: the blocks are read from inside `role="main"`, so "Back to top", "View this page"
    and "Edit this page" before Furo's article fall outside the check and the opening starts at the `h1`."""
    assert page_lead(html) == (FURO_TITLE, FURO_OPENING)


@pytest.mark.parametrize("html", [FURO, FURO_WITH_EDIT], ids=["view", "view-and-edit"])
def test_a_furo_page_row_passes_its_lead_check_on_the_third_paragraph(tmp_path, monkeypatch, html):
    """automation.md, `pages`: "The blocks of an HTML page are read from inside its main content": the phrase in the
    article's third paragraph is the fifth block, where the theme's links used to push it out of the window."""
    _page(tmp_path, html)
    spec = {"product": "example", "profile": "docs", "pages": [LEAD]}
    code, record = run_release_check(monkeypatch, tmp_path, spec)
    assert code == 3
    [row] = [row for row in record["items"] if row["action"] == 4 and row["item"] == "quickstart"]
    assert row == {"action": 4, "item": "quickstart", "location": "quick_start_guide.html", "status": "PASS",
                   "checks": [{"check": "title", "status": "PASS"}, {"check": "lead", "status": "PASS"},
                              {"check": "markdown", "status": "PASS"}]}


def test_a_furo_page_with_the_banner_in_its_third_paragraph_passes_the_banner_check(tmp_path):
    """automation.md, `retirements`: "Place the retirement banner in the page's main content": the banner in the
    article passes, with the theme's links before it outside the five blocks."""
    assert _banner(tmp_path, FURO) == {"action": 2, "item": "example docs banner",
                                       "location": "quick_start_guide.html", "status": "PASS"}


def test_an_announcement_div_outside_the_main_landmark_no_longer_carries_the_banner(tmp_path):
    """automation.md, `retirements`: "announcement bars outside it fall outside the check": a banner in a plain `div`
    above `role="main"`, read on main as the first block, fails now."""
    html = ('<html><head><title>Example</title></head><body><div class="announcement">'
            "This package is deprecated and replaced by example.next.</div>"
            '<div role="main"><h1>Example</h1><p>Example is a library for arrays.</p></div></body></html>')
    assert page_lead(html) == ("Example", "Example Example is a library for arrays.")
    assert _banner(tmp_path, html) == {"action": 2, "item": "example docs banner", **BANNER_FAIL}


THEMES = {
    "read-the-docs": (
        '<div class="rst-content"><div role="navigation" aria-label="Page navigation"><ul class="wy-breadcrumbs">'
        '<li><a href="_sources/index.rst.txt">View page source</a></li></ul></div>'
        '<div role="main" class="document" itemscope="itemscope"><section><h1>Read the Docs Sphinx Theme</h1>'
        "<p>This Sphinx theme was designed for readers.</p></section></div></div>",
        "Read the Docs Sphinx Theme This Sphinx theme was designed for readers."),
    "pydata-sphinx-book": (
        '<div><a class="skip-link" href="#main-content">Skip to main content</a></div>'
        '<main id="main-content" class="bd-main" role="main"><div class="bd-content"><article class="bd-article">'
        "<section><h1>User Guide</h1><p>You can configure the theme.</p></section></article></div></main>",
        "User Guide You can configure the theme."),
    "alabaster": (
        '<div class="document"><div class="sphinxsidebar" role="navigation"><div class="sphinxsidebarwrapper">'
        '<p class="blurb">A light, configurable Sphinx theme</p></div></div>'
        '<div class="body" role="main"><section><h1>Alabaster: a Sphinx theme</h1>'
        "<p>Alabaster is a visually clean theme.</p></section></div></div>",
        "Alabaster: a Sphinx theme Alabaster is a visually clean theme."),
    "material-for-mkdocs": (
        '<div data-md-component="skip"><a href="#getting-started" class="md-skip">Skip to content</a></div>'
        "<main class=md-main data-md-component=main><div class=md-content><article class=md-typeset>"
        "<h1>Getting started</h1><p>Material for MkDocs is a documentation framework.</p></article></div></main>",
        "Getting started Material for MkDocs is a documentation framework."),
    "mkdocs": (
        '<div class="navbar"><a class="navbar-brand" href=".">MkDocs</a></div><div class="row">'
        '<div class="col-md-3"><ul><li>User Guide</li></ul></div><div class="col-md-9" role="main">'
        "<h1>User Guide</h1><p>Building Documentation with MkDocs.</p></div></div>",
        "User Guide Building Documentation with MkDocs."),
}


@pytest.mark.parametrize("theme", THEMES)
def test_each_theme_landmark_shape_opens_at_its_content(theme):
    """automation.md, `retirements`: "a `main` element or `role="main"`" on a `div`, an unquoted `main`, and
    `role="main"` on a `main`: the theme's text block before the landmark, read first on main, is left out."""
    body, opening = THEMES[theme]
    assert page_lead(f"<html><head><title>{theme}</title></head><body>{body}</body></html>") == (theme, opening)


def _lead(body, lines=5):
    return page_lead(f"<html><head><title>Page</title></head><body>{body}</body></html>", lines)


@pytest.mark.parametrize(("body", "opening"), [
    ("<p>Outside</p><main><p>One</p></main><p>Between</p><div role='main'><p>Two</p></div><p>After</p>", "One Two"),
    ("<p>Outside</p><main><div role='main'><p>One</p></div><p>Two</p></main><p>After</p>", "One Two"),
    ("<p>Outside</p><div role='main'><main><p>One</p></main><p>Two</p></div><p>After</p>", "One Two"),
    ("<p>Outside</p><div role='main'><div><p>One</p></div><div>Two</div></div><p>After</p>", "One Two"),
], ids=["side-by-side", "main-holds-role", "role-holds-main", "nested-divs"])
def test_landmarks_side_by_side_or_nested_are_read_in_order_once(body, opening):
    """automation.md, `retirements`: every main landmark is read, in document order; a landmark inside another is one
    region, and a `div` inside a `div role="main"` does not end it."""
    assert _lead(body) == ("Page", opening)


@pytest.mark.parametrize("wrapper", [
    "<main hidden>{}</main>", "<aside><main>{}</main></aside>", "<header><main>{}</main></header>",
    "<nav><main>{}</main></nav>", "<footer><main>{}</main></footer>", "<template><main>{}</main></template>",
    "<svg><main>{}</main></svg>", "<div hidden><div role='main'>{}</div></div>",
])
def test_a_hidden_or_skipped_landmark_is_no_landmark(wrapper):
    """automation.md, `retirements`: "the first five visible ... HTML text blocks": a landmark that is hidden, or inside a
    skipped element, stays skipped and the page reads as if it had none, unless another landmark holds text."""
    hidden = wrapper.format("<p>Hidden</p>")
    assert _lead(f"<p>Before</p>{hidden}<p>After</p>") == ("Page", "Before After")
    assert _lead(f"<p>Before</p>{hidden}<p>After</p><div role='main'><p>Inside</p></div>") == ("Page", "Inside")


@pytest.mark.parametrize("landmark", [
    "<main></main>", "<main><svg><text>Chart</text></svg></main>", "<main> </main>", "<div role='main'><p> </p></div>",
    "<img role='main' alt='x'>",
], ids=["empty", "svg-only", "space-only", "blank-block", "void"])
def test_a_landmark_with_no_text_block_does_not_count(landmark):
    """automation.md, `retirements`: a page reads "from inside" a landmark only when it holds a text block; else as today."""
    assert _lead(f"<p>Before</p>{landmark}<p>After</p>") == ("Page", "Before After")


@pytest.mark.parametrize(("role", "landmark"), [
    ("main", True), ("MAIN", True), ("Main navigation", True), (" main\t", True), ("main\nbanner", True),
    ("navigation main", False), ("foo main", False), ("mainx", False), ("", False), ("\u00a0main", False),
])
def test_role_main_is_the_first_role_token_in_any_ascii_case(role, landmark):
    """automation.md, `retirements`: `role="main"`, compared ignoring ASCII case on the first role token, split on
    ASCII whitespace; a later token does not make a landmark (ARIA's fallback to it is not modelled)."""
    expected = "Inside" if landmark else "Before Inside After"
    assert _lead(f"<p>Before</p><div role='{role}'><p>Inside</p></div><p>After</p>") == ("Page", expected)


def test_text_after_a_landmark_closed_over_an_open_paragraph_is_outside_it(tmp_path):
    """automation.md, `retirements`: "announcement bars outside it fall outside the check": `</main>` ends a `<p>` whose
    end tag HTML lets a page omit, so a banner that follows it does not join the landmark's block."""
    html = ("<html><body><div><main><p>Introduction</main> This package is deprecated and replaced by example.next."
            "</div></body></html>")
    assert page_lead(html) == ("", "Introduction")
    assert _banner(tmp_path, html) == {"action": 2, "item": "example docs banner", **BANNER_FAIL}


def test_text_before_a_landmark_opened_over_an_open_paragraph_is_outside_it():
    """automation.md, `retirements`: the blocks are read "from inside" the landmark, so the text of an open `<p>` before
    `<main>` is not joined to the text inside it."""
    assert _lead("<div><p>Before<main>Inside text</main></div>") == ("Page", "Inside text")


@pytest.mark.parametrize("landmark", ["main", "article role='main'", "section role='main'", "div role='main'"])
def test_bare_text_in_a_landmark_is_a_block_whatever_its_tag(landmark):
    """automation.md, `retirements`: the blocks are read "from inside" a `main` element or `role="main"`, so text placed
    directly in the landmark is a block whether the landmark is a `div` or not."""
    tag = landmark.split()[0]
    body = f"<div><p>Announcement</p></div><{landmark}>This package is archived; use X.</{tag}><p>After</p>"
    assert _lead(body) == ("Page", "This package is archived; use X.")


def test_a_role_attribute_with_no_value_is_no_landmark():
    """automation.md, `retirements`: only `role="main"` marks the content: a bare `role` does not."""
    assert _lead("<p>Before</p><div role><p>Inside</p></div>") == ("Page", "Before Inside")


def test_the_window_counts_only_the_blocks_inside_the_landmark():
    """automation.md, `pages`: `lead_lines` blocks, read from inside the main content."""
    body = "<p>Skip</p><main>" + "".join(f"<p>B{n}</p>" for n in range(1, 8)) + "</main>"
    assert _lead(body, lines=2) == ("Page", "B1 B2")
    assert _lead(body) == ("Page", "B1 B2 B3 B4 B5")


def test_raw_main_in_markdown_does_not_change_the_lines_read():
    """automation.md, `pages`: the landmark rule is for HTML pages; a Markdown page keeps its visible text lines."""
    markdown = "# Guide\n\nOutside line.\n\n<main>\n\nInside line.\n\n</main>\n\nLast line.\n"
    assert page_lead(markdown) == ("Guide", "Outside line. Inside line. Last line.")
