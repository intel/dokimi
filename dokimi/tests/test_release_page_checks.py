# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A page row of ``release check`` records its title, lead and Markdown copy checks (docs/start/automation.md, `pages`)."""

from functools import partial

import httpx
import pytest

from dokimi import cli
from dokimi.artifacts import load_artifact, save_artifact
from dokimi.scorecard.release import check_items

DOCS = "https://intelpython.github.io/dpnp/"
# The spec pages of a product's published docs, as a release specification declares them.
PAGES = [
    {"id": "landing", "source": "index.html", "title": ["Data Parallel Extension for NumPy"],
     "lead": ["NumPy-compatible", "drop-in replacement"], "markdown": "index.html.md"},
    {"id": "quickstart", "source": "quick_start_guide.html", "title": ["Quick Start Guide"],
     "lead": ["pip install dpnp"], "markdown": "quick_start_guide.html.md"},
    {"id": "api-reference", "source": "reference/index.html", "title": ["API Reference"],
     "lead": ["API reference"], "markdown": "reference/index.html.md"},
]
OPENINGS = {
    "index.html": ("Data Parallel Extension for NumPy - dpnp", "Data Parallel Extension for NumPy",
                   "Data Parallel Extension for NumPy (dpnp) is a NumPy-compatible drop-in replacement for NumPy."),
    "quick_start_guide.html": ("Quick Start Guide - dpnp", "Quick Start Guide",
                               "Follow these steps to build dpnp from source."),
    "reference/index.html": ("API Reference - dpnp", "API Reference", "The API reference of dpnp lists every function."),
}
PASS = [{"check": "title", "status": "PASS"}, {"check": "lead", "status": "PASS"}, {"check": "markdown", "status": "PASS"}]
MISSING = {"check": "markdown", "status": "FAIL", "reason": "source does not exist"}


def _html(path):
    title, heading, lead = OPENINGS[path]
    return (f"<html><head><title>{title}</title></head><body><main><h1>{heading}</h1>"
            f"<p>{lead}</p></main></body></html>")


def _spec(tmp_path, *, copies=(), pages=PAGES, prefix=""):
    """Write the pages, the Markdown copies named in ``copies`` and the spec; return the spec's path."""
    for page in pages:
        if not prefix:
            target = tmp_path / page["source"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_html(page["source"]), encoding="utf-8")
        if page["id"] in copies:
            _, heading, lead = OPENINGS[page["source"]]
            (tmp_path / page["markdown"]).write_text(f"# {heading}\n\n{lead}\n", encoding="utf-8")
    (tmp_path / "llms.txt").write_text("# dpnp\n\n[Quick Start Guide](quick_start_guide.html)\n", encoding="utf-8")
    spec = {"product": "dpnp", "profile": "docs", "retirements": [],
            "pages": [{**page, "source": prefix + page["source"], "markdown": prefix + page["markdown"]} for page in pages],
            "docs_files": {"llms.txt": "llms.txt", "llms-full.txt": "llms.txt"}}
    save_artifact("release_check_spec", spec, tmp_path / "spec.json")
    return tmp_path / "spec.json"


def _release_check(specfile, monkeypatch, *extra):
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), *extra])
    with pytest.raises(SystemExit) as caught:
        cli.main()
    return caught.value.code


def _rows(tmp_path, specfile, monkeypatch, expected_exit=1):
    out = tmp_path / "release-check.json"
    assert _release_check(specfile, monkeypatch, "--out", str(out)) == expected_exit
    record = load_artifact("release_check", out)
    return {row["item"]: row for row in record["items"] if row["action"] == 4}, record


def test_a_page_whose_title_and_lead_pass_and_whose_copy_is_missing_records_all_three(tmp_path, monkeypatch):
    """automation.md, `pages`: "Each page row records all three checks, title, lead and Markdown copy, in `checks`,
    and the row's status is the worst of them." The row reads as before: FAIL at the `.md` address."""
    rows, record = _rows(tmp_path, _spec(tmp_path, pages=[PAGES[0], PAGES[2]]), monkeypatch)
    assert rows["landing"] == {"action": 4, "item": "landing", "location": "index.html.md", "status": "FAIL",
                               "reason": "source does not exist",
                               "checks": [*PASS[:2], {**MISSING, "location": "index.html.md"}]}
    assert rows["api-reference"] == {"action": 4, "item": "api-reference", "location": "reference/index.html.md",
                                     "status": "FAIL", "reason": "source does not exist",
                                     "checks": [*PASS[:2], {**MISSING, "location": "reference/index.html.md"}]}
    assert rows["llms.txt"] == {"action": 4, "item": "llms.txt", "location": "llms.txt", "status": "PASS"}
    assert record["actions"]["4"] == "FAIL"


@pytest.mark.parametrize("title", [False, True])
def test_a_failed_opening_keeps_its_reason_and_shows_the_missing_copy_too(tmp_path, monkeypatch, title):
    """automation.md, `pages`: "Each page row records all three checks ... in `checks`, and the row's status is the
    worst of them." The row keeps the first failed check's reason and location, in the order title, lead, markdown."""
    page = {**PAGES[1], "title": ["Installation Guide"]} if title else PAGES[1]
    rows, _ = _rows(tmp_path, _spec(tmp_path, pages=[page]), monkeypatch)
    opening = {"location": "quick_start_guide.html", "status": "FAIL"}
    title_check = ({"check": "title", **opening, "reason": "page title omits expected words"} if title else PASS[0])
    reason = "page title omits expected words" if title else "page opening omits the current answer"
    assert rows["quickstart"] == {
        "action": 4, "item": "quickstart", "location": "quick_start_guide.html", "status": "FAIL", "reason": reason,
        "checks": [title_check, {"check": "lead", **opening, "reason": "page opening omits the current answer"},
                   {**MISSING, "location": "quick_start_guide.html.md"}]}


def test_a_page_that_passes_every_check_reads_as_before_with_its_checks(tmp_path, monkeypatch):
    """automation.md, `pages`: "Each page row records all three checks ... in `checks`, and the row's status is the
    worst of them." A page that passes all three has its source as the location and no reason."""
    specfile = _spec(tmp_path, copies={"landing", "api-reference"}, pages=[PAGES[0], PAGES[2]])
    rows, record = _rows(tmp_path, specfile, monkeypatch, expected_exit=3)
    assert rows["landing"] == {"action": 4, "item": "landing", "location": "index.html", "status": "PASS", "checks": PASS}
    assert rows["api-reference"] == {"action": 4, "item": "api-reference", "location": "reference/index.html",
                                     "status": "PASS", "checks": PASS}
    assert record["actions"]["4"] == "PASS"


def test_an_html_document_served_as_the_copy_fails_the_markdown_check(tmp_path, monkeypatch):
    """automation.md, `pages`: "Each page row records all three checks, title, lead and Markdown copy, in `checks`"."""
    specfile = _spec(tmp_path, pages=[PAGES[0]])
    (tmp_path / "index.html.md").write_text(_html("index.html"), encoding="utf-8")
    rows, _ = _rows(tmp_path, specfile, monkeypatch)
    rendered = {"check": "markdown", "location": "index.html.md", "status": "FAIL",
                "reason": "expected a nonempty text or Markdown response"}
    assert rows["landing"] == {"action": 4, "item": "landing", "location": "index.html.md", "status": "FAIL",
                               "reason": "expected a nonempty text or Markdown response", "checks": [*PASS[:2], rendered]}


@pytest.mark.parametrize(("lead_lines", "lead"), [(None, "FAIL"), (6, "PASS")])
def test_the_lead_check_reads_five_text_blocks_unless_told_otherwise(tmp_path, monkeypatch, lead_lines, lead):
    """automation.md, `pages`: "Set `lead_lines` to change how many visible Markdown text lines or HTML text blocks
    are read. The default is five." The heading and four paragraphs fill the five; the answer is the sixth block."""
    page = {**PAGES[0], **({"lead_lines": lead_lines} if lead_lines else {})}
    specfile = _spec(tmp_path, copies={"landing"}, pages=[page])
    filler = "".join(f"<p>Release note {n}.</p>" for n in range(4))
    (tmp_path / "index.html").write_text(
        "<html><head><title>Data Parallel Extension for NumPy - dpnp</title></head><body><main>"
        f"<h1>Data Parallel Extension for NumPy</h1>{filler}<p>dpnp is a NumPy-compatible drop-in replacement.</p>"
        "</main></body></html>", encoding="utf-8")
    rows, _ = _rows(tmp_path, specfile, monkeypatch, expected_exit=1 if lead == "FAIL" else 3)
    assert [check["status"] for check in rows["landing"]["checks"]] == ["PASS", lead, "PASS"]


def _published(monkeypatch, *, reachable):
    def respond(request):
        url = str(request.url)
        if url.endswith(".md"):
            return httpx.Response(404, stream=httpx.ByteStream(b"Not Found"))
        if not reachable:
            raise httpx.ConnectError("unreachable", request=request)
        return httpx.Response(200, stream=httpx.ByteStream(_html(url.removeprefix(DOCS)).encode()))

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))


def test_an_unreachable_page_with_a_missing_copy_fails_on_the_copy(tmp_path, monkeypatch, capsys):
    """automation.md, `pages`: "... the row's status is the worst of them." FAIL over INCONCLUSIVE: the row reads the
    copy's 404 (on main the row read INCONCLUSIVE "could not reach source")."""
    _published(monkeypatch, reachable=False)
    rows, record = _rows(tmp_path, _spec(tmp_path, pages=[PAGES[0]], prefix=DOCS), monkeypatch)
    unreachable = {"location": DOCS + "index.html", "status": "INCONCLUSIVE", "reason": "could not reach source"}
    copy = DOCS + "index.html.md"
    assert rows["landing"] == {
        "action": 4, "item": "landing", "location": copy, "http_status": 404, "status": "FAIL",
        "reason": "source does not exist",
        "checks": [{"check": "title", **unreachable}, {"check": "lead", **unreachable},
                   {**MISSING, "location": copy, "http_status": 404}]}
    assert record["actions"]["4"] == "FAIL"
    assert capsys.readouterr().out.splitlines()[1:5] == [
        "4 FAIL landing (source does not exist)",
        f"  title INCONCLUSIVE (could not reach source, at {DOCS}index.html)",
        f"  lead INCONCLUSIVE (could not reach source, at {DOCS}index.html)",
        f"  markdown FAIL (source does not exist, at {copy}, HTTP 404)",
    ]


def test_text_output_lists_each_check_that_did_not_pass_under_its_row(tmp_path, monkeypatch, capsys):
    """automation.md, `pages`: "Each page row records all three checks, title, lead and Markdown copy, in `checks`";
    the text output prints each one that did not pass, indented under the row's unchanged line."""
    _published(monkeypatch, reachable=True)
    assert _release_check(_spec(tmp_path, prefix=DOCS), monkeypatch) == 1
    assert capsys.readouterr().out.splitlines() == [
        "2 PASS retirement list (no retirements declared)",
        "4 FAIL landing (source does not exist)",
        f"  markdown FAIL (source does not exist, at {DOCS}index.html.md, HTTP 404)",
        "4 FAIL quickstart (page opening omits the current answer)",
        f"  lead FAIL (page opening omits the current answer, at {DOCS}quick_start_guide.html)",
        f"  markdown FAIL (source does not exist, at {DOCS}quick_start_guide.html.md, HTTP 404)",
        "4 FAIL api-reference (source does not exist)",
        f"  markdown FAIL (source does not exist, at {DOCS}reference/index.html.md, HTTP 404)",
        "4 PASS llms.txt",
        "4 PASS llms-full.txt",
        "1 INCONCLUSIVE release evidence (no items declared)",
        "3 INCONCLUSIVE release evidence (no items declared)",
    ]


def test_recheck_of_one_page_returns_its_one_row_with_the_checks(tmp_path):
    """automation.md, `pages`: "Each page row records all three checks ... in `checks`"; `recheck` selects the page's
    one row by action and item, as `scorecard findings` names it."""
    spec = load_artifact("release_check_spec", _spec(tmp_path, copies={"quickstart"}))
    assert check_items(spec, tmp_path, 4, "landing") == [
        {"action": 4, "item": "landing", "location": "index.html.md", "status": "FAIL", "reason": "source does not exist",
         "checks": [*PASS[:2], {**MISSING, "location": "index.html.md"}]}]
    [quickstart] = check_items(spec, tmp_path, 4, "quickstart")
    assert quickstart["checks"] == [PASS[0], {"check": "lead", "location": "quick_start_guide.html", "status": "FAIL",
                                              "reason": "page opening omits the current answer"}, PASS[2]]
