# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
import re
import shutil
import sys
from functools import partial
from pathlib import Path

import httpx
import pytest

from dokimi import cli, process
from dokimi.artifacts import ArtifactValidationError, save_artifact
from dokimi.files import InputError
from dokimi.scorecard.release import _command, checks
from dokimi.scorecard.release_sources import page_lead
from tests.fast_venv import without_pip


@pytest.fixture
def spec(tmp_path):
    (tmp_path / "guide.md").write_text(
        '# Quick start\n\nInstall example now.\n\n```sh\nprintf "ready" > output\n```\n\n'
        '```sh\ntest "$(cat output)" = ready\n```\n', encoding="utf-8",
    )
    (tmp_path / "simple.json").write_text('{"project-status":{"status":"archived"}}', encoding="utf-8")
    (tmp_path / "old.md").write_text('# Archived\n\nUse new-package for current releases.\n', encoding="utf-8")
    (tmp_path / "pypi.json").write_text('{"info":{"version":"1.0","project_urls":{"Home":"https://example.org"}}}', encoding="utf-8")
    (tmp_path / "llms.txt").write_text('# Example\n\n[Quick start](guide.md)\n', encoding="utf-8")
    return {"product": "example", "profile": "wheel Linux Xeon", "quickstart": {
        "install": {"source": "guide.md", "block": 1}, "run": {"source": "guide.md", "block": 2}, "shell": "sh"},
        "retirements": [{"package": "old-package", "module": "old_package", "final_version": "1.0",
                         "successor": "new-package", "simple_api": "simple.json", "readme": "old.md", "docs": "old.md"}],
        "listings": [{"id": "pypi", "source": "pypi.json", "fields": {"info.version": "1.0", "info.project_urls.Home": "https://example.org"}}],
        "pages": [{"id": "guide", "source": "guide.md", "title": ["Quick start"], "lead": ["Install example"], "markdown": "guide.md"}],
        "docs_files": {"llms.txt": "llms.txt", "llms-full.txt": "llms.txt"}}


def _mark_quickstart(env):
    if phase := env.set.get("DOKIMI_RELEASE_PHASE"):
        Path(phase).touch()


@pytest.mark.parametrize("wrong", [False, True])
def test_release_controls_distinguish_opening_listing_retirement_and_workaround(tmp_path, spec, wrong):
    commands = []

    def run(argv, **kwargs):
        commands.append(argv)
        _mark_quickstart(kwargs["env"])
        warning = b"DeprecationWarning: Use new-package instead\n" if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    if wrong:
        spec["quickstart"]["workaround"] = True
        (tmp_path / "simple.json").write_text('{"project-status":{"status":"active"}}', encoding="utf-8")
        (tmp_path / "pypi.json").write_text('{"info":{"version":"1.0","project_urls":{"Home":"https://old.example.org"}}}', encoding="utf-8")
        spec["pages"][0]["lead"] = ["Install old-package"]
    data = save_artifact("release_check", checks(spec, tmp_path, runner=run), tmp_path / "report.json")
    assert set(data["actions"].values()) == ({"FAIL"} if wrong else {"PASS"})
    if not wrong:
        assert commands[1][-1] == (
            'printf "ready" > output\n\n: > "$DOKIMI_RELEASE_PHASE"\ntest "$(cat output)" = ready\n'
        )
    assert "ready" not in json.dumps(data)


@pytest.mark.parametrize("error", [b"ProxyError", b"No available GPU", b"Cannot connect to the Docker daemon"])
def test_environment_failure_during_as_pasted_install_is_inconclusive(tmp_path, spec, error):
    spec["retirements"] = []

    def run(argv, **kwargs):
        failed = argv[0] in {"sh", "cmd"}
        return process.Completed(tuple(map(str, argv)), int(failed), stderr_bytes=error if failed else b"")

    report = checks(spec, tmp_path, runner=run)
    assert report["actions"]["1"] == "INCONCLUSIVE"
    assert report["actions"]["2"] == "PASS"


@pytest.mark.parametrize(("missing_evidence", "status", "reason"), [
    (True, "FAIL", "source does not exist"),
    (False, "INCONCLUSIVE", "could not launch or prepare check"),
])
def test_release_records_evidence_and_launch_errors(tmp_path, spec, missing_evidence, status, reason):
    spec["retirements"] = []
    if missing_evidence:
        spec["quickstart"]["install"]["source"] = "missing-guide.md"

    def run(*args, **kwargs):
        if missing_evidence:
            pytest.fail("quickstart ran without its published install instructions")
        raise PermissionError("cannot launch venv")

    report = checks(spec, tmp_path, runner=run)
    [row] = [item for item in report["items"] if item["action"] == 1]
    assert row["status"] == report["actions"]["1"] == status
    assert row["reason"] == reason


@pytest.mark.parametrize("failure", ["fence", "run", "install", "markdown"])
def test_release_attributes_failures_to_the_actual_source(tmp_path, spec, failure):
    setup = spec["quickstart"]
    setup["run"] = {"source": "run.md", "block": 1}
    (tmp_path / "run.md").write_text(
        "# No runnable example" if failure == "fence" else "```sh\nfalse\n```",
        encoding="utf-8",
    )
    (tmp_path / "rendered.md").write_text("<html><body>not Markdown</body></html>", encoding="utf-8")
    spec["pages"][0]["markdown"] = "rendered.md" if failure == "markdown" else "guide.md"
    spec["retirements"] = []

    def run(argv, **kwargs):
        executes_quickstart = "DOKIMI_RELEASE_PHASE" in kwargs["env"].set
        if failure != "install":
            _mark_quickstart(kwargs["env"])
        return process.Completed(tuple(map(str, argv)), int(executes_quickstart and failure in {"install", "run"}))

    [row] = [item for item in checks(spec, tmp_path, runner=run)["items"] if item["status"] == "FAIL"]
    assert row["location"] == {"fence": "run.md", "run": "run.md", "install": "guide.md",
                               "markdown": "rendered.md"}[failure]


def test_import_information_is_not_considered_a_retirement_warning(tmp_path, spec):
    def run(argv, **kwargs):
        _mark_quickstart(kwargs["env"])
        return process.Completed(tuple(map(str, argv)), 0,
                                 stderr_bytes=b"Info: Package retired, see new-package\n" if "-W" in argv else b"")

    report = checks(spec, tmp_path, runner=run)
    assert report["actions"]["2"] == "FAIL"
    assert next(row for row in report["items"] if row["item"].endswith("import warning"))["status"] == "FAIL"


@pytest.mark.parametrize(("category", "expected"), [
    ("DeprecationWarning", "PASS"),
    ("PendingDeprecationWarning", "PASS"),
    ("UserWarning", "FAIL"),
])
def test_deprecation_warning_category_qualifies_with_successor(tmp_path, spec, category, expected):
    spec.pop("quickstart")

    def run(argv, **kwargs):
        warning = f"{category}: Install new-package to replace your hand-written config.\n" if "-W" in argv else ""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning.encode())

    [row] = [item for item in checks(spec, tmp_path, runner=run)["items"] if item["item"].endswith("import warning")]
    assert row["status"] == expected


@pytest.mark.parametrize("prose", [
    "Install new-package to replace your hand-written config.",
    "This project is maintained; see new-package for the archive format.",
    "This project is maintained. Older releases are archived on new-package.",
])
def test_retirement_requires_explicit_retirement_wording(tmp_path, spec, prose):
    spec.pop("quickstart")
    (tmp_path / "old.md").write_text(f"# Old package\n\n{prose}", encoding="utf-8")

    def run(argv, **kwargs):
        warning = f"UserWarning: {prose}\n".encode() if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    report = checks(spec, tmp_path, runner=run)
    assert {row["item"] for row in report["items"] if row["action"] == 2 and row["status"] == "FAIL"} == {
        "old-package readme banner", "old-package docs banner", "old-package import warning",
    }


@pytest.mark.parametrize("announcement", [
    "This package has been replaced with new-package.",
    "Retirement notice: use new-package.",
    "This package is archived. Use new-package instead.",
    "This package is now archived. Use new-package instead.",
    "This package has been archived. Use new-package instead.",
    "This package is replaced by new-package.",
    "This package is retired. Use new-package instead.",
])
def test_release_accepts_retirement_announcement(tmp_path, spec, announcement):
    spec.pop("quickstart")
    (tmp_path / "old.md").write_text(f"# Old package\n\n{announcement}", encoding="utf-8")

    def run(argv, **kwargs):
        warning = f"UserWarning: {announcement}\n".encode() if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    assert checks(spec, tmp_path, runner=run)["actions"]["2"] == "PASS"


@pytest.mark.parametrize(("messages", "expected"), [
    (["This package is deprecated.\nRead the migration guide.\nUse new-package instead."], "PASS"),
    (["This package is deprecated.", "Use new-package instead."], "FAIL"),
])
def test_retirement_reads_complete_python_warning_messages(tmp_path, spec, messages, expected):
    spec.pop("quickstart")

    def run(argv, *, cwd, **kwargs):
        if "-W" not in argv:
            return process.Completed(tuple(map(str, argv)), 0)
        (cwd / "old_package.py").write_text(
            "import warnings\n" + f"for message in {messages!r}:\n    warnings.warn(message, UserWarning)\n",
            encoding="utf-8",
        )
        return process.run([sys.executable, *argv[1:]], cwd=cwd, **kwargs)

    report = checks(spec, tmp_path, runner=run)
    [warning] = [row for row in report["items"] if row["item"] == "old-package import warning"]
    assert warning["status"] == expected


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
@pytest.mark.parametrize("expected", ["ready", "different"])
def test_as_pasted_quickstart_preserves_shell_state(tmp_path, spec, expected):
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text(
        '# Quick start\n\nInstall example now.\n\n```sh\nexport EXAMPLE_READY=ready\n```\n'
        f'\n```sh\ntest "$EXAMPLE_READY" = {expected}\n```\n', encoding="utf-8",
    )
    assert checks(spec, tmp_path, runner=without_pip)["actions"]["1"] == ("PASS" if expected == "ready" else "FAIL")


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
def test_as_pasted_install_runs_the_pip_of_its_own_venv(tmp_path, spec):
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text("```sh\npython -m pip --version\n```\n\n```sh\ntrue\n```\n", encoding="utf-8")
    # A pasted install pip-installs the product; the venv has no system or user site-packages (#1596 I).
    assert checks(spec, tmp_path)["actions"]["1"] == "PASS"


@pytest.mark.parametrize("shell, name, check", [
    ("cmd", None, 'if not "%errorlevel%"=="0" exit %errorlevel%'),
    ("powershell", "quickstart.ps1", None),
])
def test_windows_quickstart_runs_both_published_snippets_in_one_shell(tmp_path, spec, shell, name, check):
    spec["quickstart"]["shell"] = shell
    spec["retirements"] = []
    scripts = []

    def run(argv, *, cwd, env, **kwargs):
        _mark_quickstart(env)
        if argv[0] == shell:
            if shell == "powershell":
                assert "-Command" in argv and "-File" not in argv
                assert "EndBlock.Statements" in argv[-1]
            if name is None:
                assert argv == ["cmd", "/d", "/q", "/k", "prompt $"]
                source = kwargs["input"]
                assert source.endswith(b"exit 0\r\n")
                assert b"\n" not in source.replace(b"\r\n", b"")
                scripts.append(source.decode("ascii").replace("\r\n", "\n"))
            else:
                scripts.append((cwd / name).read_text(encoding="utf-8-sig"))
        return process.Completed(tuple(argv), 0)

    assert checks(spec, tmp_path, runner=run)["actions"]["1"] == "PASS"
    [script] = scripts
    install = script.index('printf "ready" > output')
    quickstart = script.index('test "$(cat output)"')
    assert install < quickstart
    if check is not None:
        assert install < script.index(check) < quickstart


@pytest.mark.parametrize("status, expected", [(200, "PASS"), (404, "FAIL"), (403, "INCONCLUSIVE"), (503, "INCONCLUSIVE")])
def test_public_docs_only_use_the_visible_opening_and_classify_unavailable_sites(tmp_path, spec, monkeypatch, status, expected):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    spec["pages"][0]["source"] = "https://example.org/docs"
    page = ("<html><title>Quick start</title><body><header>Outdated command</header>"
            "<nav>Install old package</nav><main><h1>Quick start</h1>"
            "<p>Install <code>example</code> now.</p></main></body></html>")
    def respond(request):
        return httpx.Response(status, stream=httpx.ByteStream(page.encode()))

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    assert checks(spec, tmp_path)["actions"]["4"] == expected
    if status == 200:
        spec["pages"][0]["lead"] = ["Install old package"]
        assert checks(spec, tmp_path)["actions"]["4"] == "FAIL"
        spec["pages"][0]["lead"] = ["Install example"]
        spec["pages"][0]["markdown"] = spec["pages"][0]["source"]
        assert checks(spec, tmp_path)["actions"]["4"] == "FAIL"


@pytest.mark.parametrize(("markdown", "expected"), [
    ("```html\n<!doctype html>\n<html><body>Hello</body></html>\n```\n", "PASS"),
    ("# Quick start\n\nInstall example.\n\n```html\n<!doctype html>\n<html><body>Hello</body></html>\n```\n", "PASS"),
    ("<style>body { color: black }</style>\n\n# Quick start", "PASS"),
    (" \n<!doctype html>\n<html><body>Hello</body></html>\n", "FAIL"),
    ("\ufeff<!-- Site notice -->\n<html><body>Hello</body></html>\n", "FAIL"),
    ("<meta charset=utf-8>\n<html><body>Hello</body></html>\n", "FAIL"),
    ("<head><title>Not found</title></head><body>Not found</body>", "FAIL"),
    ("<script>console.log('ready')</script>\n<html><body>Hello</body></html>", "FAIL"),
    ('<?xml version="1.0"?>\n<!doctype html><html><body>Hello</body></html>', "FAIL"),
])
def test_release_text_sources_allow_html_examples_and_reject_html_documents(tmp_path, spec, markdown, expected):
    spec.pop("quickstart")
    spec["retirements"] = []
    (tmp_path / "reference.md").write_text(markdown, encoding="utf-8")
    spec["pages"][0]["markdown"] = "reference.md"
    spec["docs_files"]["llms-full.txt"] = "reference.md"

    items = checks(spec, tmp_path)["items"]
    assert {item["item"]: item["status"] for item in items if item["action"] == 4} == {
        "guide": expected, "llms.txt": "PASS", "llms-full.txt": expected,
    }


@pytest.mark.parametrize("head", [
    "<title>Quick start</title>",
    "<!doctype html><html><head><title>Quick start</title></head>",
    "<!doctype html><meta charset=utf-8><title>Quick start</title><style>p { color: red }</style>",
    '<meta charset="utf-8"><title>Quick start</title>',
    '<base href="/docs/"><title>Quick start</title>',
    '<link rel="stylesheet" href="docs.css"><title>Quick start</title>',
])
def test_html_page_lead_accepts_an_omitted_body_start_tag(head):
    page = head + "<nav><p>Old install</p></nav><h1>Quick start</h1><p>Install example now.</p>"
    assert page_lead(page) == ("Quick start", "Quick start Install example now.")


@pytest.mark.parametrize("head", [
    "<style>p { color: red }</style>",
    '<script src="site.js"></script>',
    "<template><p>Old install</p></template>",
])
def test_release_page_opening_accepts_metadata_before_html_title(tmp_path, spec, head):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    spec["pages"][0]["source"] = "guide.html"
    (tmp_path / "guide.html").write_text(
        head + "<title>Quick start</title><p>Install example now.</p>", encoding="utf-8",
    )
    assert checks(spec, tmp_path)["actions"]["4"] == "PASS"


@pytest.mark.parametrize("body", [
    "<p hidden>Old text.</p><p>Install example now.</p>",
    "<section hidden><section><p>Old text.</p></section><p>Old text.</p></section><p>Install example now.</p>",
    '<p hidden="until-found">Old text.</p><p>Install example now.</p>',
    "<br hidden><p>Install example now.</p>",
    "<body><p hidden>Old text.<p>Install example now.</p></body>",
    "<p hidden>Old text.<section><p>Install example now.</p></section>",
    "<section><p hidden>Old text.</section><p>Install example now.</p>",
    "<ul><li hidden>Old text.</ul><p>Install example now.</p>",
    "<ul><li hidden>Old text.<ul><li>Old text.<li>Old text.</ul><li>Install example now.</ul>",
    "<p hidden><template><p>Old text.</p></template></p><p>Install example now.</p>",
    "<ul><li hidden><template><li>Old text.</li></template><li>Install example now.</ul>",
])
def test_release_page_opening_excludes_hidden_html_and_reads_visible_siblings(tmp_path, spec, body):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    spec["pages"][0]["source"] = "guide.html"
    (tmp_path / "guide.html").write_text(f"<title>Quick start</title>{body}", encoding="utf-8")
    assert checks(spec, tmp_path)["actions"]["4"] == "PASS"
    spec["pages"][0]["lead"] = ["Old text"]
    assert checks(spec, tmp_path)["actions"]["4"] == "FAIL"


@pytest.mark.parametrize(("line_break", "expected"), [
    ("<br>", "Install example"),
    ("<br />", "Install example"),
    ("<br hidden>", "Installexample"),
])
def test_release_page_opening_preserves_only_visible_html_line_breaks(tmp_path, spec, line_break, expected):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    spec["pages"][0].update(source="guide.html", lead=[expected])
    (tmp_path / "guide.html").write_text(
        f"<title>Quick start</title><p>Install{line_break}example now.</p>", encoding="utf-8",
    )
    assert checks(spec, tmp_path)["actions"]["4"] == "PASS"


def test_markdown_page_lead_reads_formatted_text_within_opening_limit():
    page = (
        "---\nauthor: Example\n---\n# Quick **start**\n\n"
        "Install [**example**](guide.md) now.\nRun `example --help`.\nExcluded later text."
    )
    assert page_lead(page, lines=2) == ("Quick start", "Install example now. Run example --help.")


def test_markdown_page_lead_resolves_references_below_opening_limit():
    page = (
        "# Quick [start][guide]\n\nInstall [example][guide] now.\n\n"
        "Excluded later text.\n\n[guide]: /hidden-destination"
    )
    assert page_lead(page, lines=1) == ("Quick start", "Install example now.")


@pytest.mark.parametrize("hidden", [
    "<span hidden>Install example now.</span>",
    "<span hidden><span>Install</span> example now.</span>",
])
def test_release_page_opening_excludes_hidden_inline_markdown(tmp_path, spec, hidden):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    page = spec["pages"][0]
    page["lead_lines"] = 1
    (tmp_path / "guide.md").write_text(
        f"# Quick start\n\n{hidden}\n\nUse the obsolete command.\n\nOutside the opening.", encoding="utf-8",
    )
    assert checks(spec, tmp_path)["actions"]["4"] == "FAIL"
    page["lead"] = ["Use the obsolete command"]
    assert checks(spec, tmp_path)["actions"]["4"] == "PASS"
    page["lead"] = ["Outside the opening"]
    assert checks(spec, tmp_path)["actions"]["4"] == "FAIL"


def test_retirement_does_not_accept_successor_hidden_by_inline_markdown(tmp_path, spec):
    spec["quickstart"]["workaround"] = True

    def run(argv, **kwargs):
        warning = b"DeprecationWarning: Use new-package instead\n" if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    retirement = tmp_path / "old.md"
    retirement.write_text(
        "# Archived\n\n<span hidden>Use new-package instead.</span>\n\nUse the existing version.", encoding="utf-8",
    )
    assert checks(spec, tmp_path, runner=run)["actions"]["2"] == "FAIL"
    retirement.write_text("# Archived\n\n<span>Use new-package instead.</span>", encoding="utf-8")
    assert checks(spec, tmp_path, runner=run)["actions"]["2"] == "PASS"


@pytest.mark.parametrize("tag", ["aside", "header"])
def test_retirement_requires_the_banner_in_the_html_opening(tmp_path, spec, tag):
    spec.pop("quickstart")
    spec["retirements"][0]["docs"] = "old.html"
    page = tmp_path / "old.html"
    banner = "This project is deprecated, use new-package."

    def run(argv, **kwargs):
        warning = b"DeprecationWarning: Use new-package instead\n" if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    page.write_text(
        f'<title>Old package</title><body><{tag} class="md-banner"><p>{banner}</p></{tag}>'
        '<main><p>Old intro.</p></main></body>', encoding="utf-8",
    )
    assert checks(spec, tmp_path, runner=run)["actions"]["2"] == "FAIL"

    page.write_text(f"<title>Old package</title><body><main><p>{banner}</p></main></body>", encoding="utf-8")
    assert checks(spec, tmp_path, runner=run)["actions"]["2"] == "PASS"


def test_markdown_page_lead_keeps_literal_html_in_code_and_escaped_text():
    page = "# Quick start\n\n`<span hidden>literal</span>` and \\<span hidden>escaped\\</span>"
    assert page_lead(page) == ("Quick start", "<span hidden>literal</span> and <span hidden>escaped</span>")


@pytest.mark.parametrize("line_break", ["<br />", " <br /> "])
def test_markdown_page_lead_preserves_word_boundaries_around_inline_html(line_break):
    page = f"# Quick start\n\nInstall <span hidden>obsolete</span> example{line_break}now."
    assert page_lead(page) == ("Quick start", "Install example now.")


@pytest.mark.parametrize(("opening", "expected"), [
    ("Use `   value ` <em>now</em>.", "Use   value now."),
    ("Use <em>&nbsp;value</em> now.", "Use \u00a0value now."),
    ("`   value ` <em>now</em>.", "  value now."),
    ("Use <span hidden>obsolete</span>`   value ` now.", "Use   value now."),
])
def test_release_page_opening_keeps_significant_markdown_whitespace(tmp_path, spec, opening, expected):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    spec["pages"][0]["lead"] = [expected]
    (tmp_path / "guide.md").write_text(f"# Quick start\n\n{opening}", encoding="utf-8")
    assert checks(spec, tmp_path)["actions"]["4"] == "PASS"


@pytest.mark.parametrize("definition", [
    "[guide]: /hidden-destination",
    '[guide]:\n  /hidden-destination\n  "Hidden link title"',
    "[guide]: /hidden-destination\n[guide]: /hidden-destination-again",
])
def test_release_page_opening_hides_reference_definitions_inside_limit(tmp_path, spec, definition):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    page = spec["pages"][0]
    page["lead_lines"] = 1
    (tmp_path / "guide.md").write_text(
        f"# Quick start\n\n{definition}\n\nInstall [example][guide] now.\n\nOutside the opening.",
        encoding="utf-8",
    )
    assert checks(spec, tmp_path)["actions"]["4"] == "PASS"
    for hidden_text in ("hidden-destination", "Hidden link title", "Outside the opening"):
        page["lead"] = [hidden_text]
        assert checks(spec, tmp_path)["actions"]["4"] == "FAIL"


def test_style_block_before_markdown_heading_stays_markdown():
    page = "<style>p { color: red }</style>\n\n# Quick start\n\nInstall example now."
    assert page_lead(page, lines=1) == ("Quick start", "Install example now.")


def test_listing_proxy_failure_is_inconclusive(tmp_path, spec, monkeypatch):
    spec["quickstart"]["workaround"] = True
    spec["retirements"] = []
    spec["listings"][0]["source"] = "https://example.org/listing"

    def unavailable(*args, **kwargs):
        raise httpx.ConnectError("proxy unavailable")

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(unavailable)))
    assert checks(spec, tmp_path)["actions"]["3"] == "INCONCLUSIVE"


@pytest.mark.parametrize(("change", "exit_code"), [("pass", 0), ("fail", 1), ("partial", 3), ("invalid", 2)])
def test_release_cli_writes_machine_readable_evidence_and_exit_codes(tmp_path, spec, monkeypatch, capsys, change, exit_code):
    spec["retirements"] = []
    if change == "fail":
        spec["quickstart"]["workaround"] = True
    elif change == "partial":
        spec["quickstart"]["preflight"] = ["missing-device-probe"]
    elif change == "invalid":
        spec["quickstart"].pop("run")
    specfile = tmp_path / "spec.json"
    if change == "invalid":
        specfile.write_text(json.dumps({**spec, "schema_version": "release_check_spec.v1"}), encoding="utf-8")
    else:
        save_artifact("release_check_spec", spec, specfile)
    out = tmp_path / "release-check.json"
    monkeypatch.setattr("dokimi.scorecard.release.checks", partial(checks, runner=without_pip))
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), "--out", str(out), "--json"])
    if exit_code:
        with pytest.raises(SystemExit) as caught:
            cli.main()
        assert caught.value.code == exit_code
    else:
        cli.main()
    cli_result = json.loads(capsys.readouterr().out)
    assert cli_result["cost"]["calls"] == 0
    if exit_code != 2:
        assert cli_result["data"] == json.loads(out.read_text(encoding="utf-8"))


def _failed_release_artifact(tmp_path, spec, monkeypatch):
    specfile = tmp_path / "spec.json"
    out = tmp_path / "release-check.json"
    save_artifact("release_check_spec", spec, specfile)
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), "--out", str(out), "--json"])
    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 1
    return json.loads(out.read_text(encoding="utf-8"))


def test_release_listing_distinguishes_booleans_from_numbers_in_dotted_fields(tmp_path, spec, monkeypatch):
    spec.pop("quickstart")
    spec["retirements"] = []
    spec["listings"][0]["fields"] = {"metadata.retired": False, "metadata.releases": 1}
    listing = tmp_path / "pypi.json"
    listing.write_text('{"metadata":{"retired":0,"releases":true}}', encoding="utf-8")
    report = _failed_release_artifact(tmp_path, spec, monkeypatch)
    [row] = [item for item in report["items"] if item["action"] == 3]
    assert row["status"] == "FAIL"
    assert row["reason"] == "metadata differs for metadata.releases, metadata.retired"

    listing.write_text('{"metadata":{"retired":false,"releases":1.0}}', encoding="utf-8")
    assert checks(spec, tmp_path)["actions"]["3"] == "PASS"


@pytest.mark.parametrize("status", [["archived"], {"value": "deprecated"}])
def test_release_reports_malformed_pypi_status_as_failed_evidence(tmp_path, spec, monkeypatch, status):
    spec.pop("quickstart")
    (tmp_path / "simple.json").write_text(json.dumps({"project-status": {"status": status}}), encoding="utf-8")

    def run(argv, **kwargs):
        warning = b"DeprecationWarning: Use new-package instead\n" if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    monkeypatch.setattr("dokimi.scorecard.release.checks", partial(checks, runner=run))
    report = _failed_release_artifact(tmp_path, spec, monkeypatch)
    [row] = [item for item in report["items"] if item["item"] == "old-package PyPI status"]
    assert row["status"] == "FAIL"
    assert row["reason"] == "PyPI has no archived or deprecated project status"


def test_bad_spec_error_names_invalid_field(tmp_path, spec, monkeypatch, capsys):
    spec["quickstart"]["install"]["block"] = 0
    source = tmp_path / "spec.json"
    source.write_text(json.dumps({**spec, "schema_version": "release_check_spec.v1"}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(source)])
    with pytest.raises(SystemExit) as caught:
        cli.main()
    error = capsys.readouterr().err
    assert caught.value.code == 2
    assert "spec.json" in error and "quickstart/install/block" in error


@pytest.mark.parametrize("source", ["https://[invalid", "https://example.org/doc?draft=1", "https://example.org:bad/doc"])
def test_bad_source_url_is_input_error_before_any_checks(tmp_path, spec, monkeypatch, capsys, source):
    spec["docs_files"]["llms.txt"] = source
    specfile = tmp_path / "spec.json"
    save_artifact("release_check_spec", spec, specfile)
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile)])
    calls = []
    monkeypatch.setattr("dokimi.scorecard.release.checks", lambda *args: calls.append(args))
    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 2
    assert "docs_files/llms.txt" in capsys.readouterr().err
    assert not calls


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink", "rejected"])
def test_report_cannot_replace_or_remove_a_local_source(tmp_path, spec, monkeypatch, capsys, alias):
    out = tmp_path / "report.json"
    evidence = tmp_path / "guide.md"
    if alias == "direct":
        out = evidence
    elif alias == "symlink":
        try:
            out.symlink_to(evidence)
        except OSError:
            pytest.skip("creating a symlink needs privileges on this host")
    elif alias == "hardlink":
        try:
            os.link(evidence, out)
        except OSError:
            pytest.skip("hard links are unavailable on this filesystem")
    else:
        evidence = out.with_name(out.name + ".rejected")
        (tmp_path / "guide.md").rename(evidence)
        spec["pages"][0]["markdown"] = evidence.name
    specfile = tmp_path / "spec.json"
    save_artifact("release_check_spec", spec, specfile)
    original = evidence.read_bytes()
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), "--out", str(out)])
    calls = []
    monkeypatch.setattr("dokimi.scorecard.release.checks", lambda *args: calls.append(args))
    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 2
    assert "would overwrite" in capsys.readouterr().err
    assert not calls
    assert evidence.read_bytes() == original


def test_release_report_accepts_a_new_file_beside_the_spec(tmp_path, spec, monkeypatch):
    spec["retirements"] = []
    specfile = tmp_path / "spec.json"
    out = tmp_path / "report.json"
    save_artifact("release_check_spec", spec, specfile)
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), "--out", str(out)])
    calls = []

    def run(argv, *, env, **kwargs):
        calls.append(argv)
        _mark_quickstart(env)
        return process.Completed(tuple(map(str, argv)), 0)

    monkeypatch.setattr("dokimi.scorecard.release.checks", partial(checks, runner=run))
    cli.main()
    assert calls
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["schema_version"] == "release_check.v1"
    assert set(report["actions"].values()) == {"PASS"}


def test_release_report_directory_is_rejected_before_checking(tmp_path, spec, monkeypatch, capsys):
    specfile = tmp_path / "spec.json"
    save_artifact("release_check_spec", spec, specfile)
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), "--out", str(tmp_path)])
    calls = []
    monkeypatch.setattr("dokimi.scorecard.release.checks", lambda *args: calls.append(args))
    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 2
    assert "cannot write" in capsys.readouterr().err
    assert not calls


def test_release_check_keeps_host_proxy_and_locale(tmp_path, spec, monkeypatch):
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example.org")
    monkeypatch.setenv("all_proxy", "http://proxy.example.org")
    monkeypatch.setenv("LC_ALL", "C")
    spec["retirements"] = []
    environments = []

    def run(argv, *, env, **kwargs):
        environments.append(env.resolve())
        _mark_quickstart(env)
        return process.Completed(tuple(map(str, argv)), 0)

    assert checks(spec, tmp_path, runner=run)["actions"]["1"] == "PASS"
    for env in environments:
        assert env["ALL_PROXY"] == env["all_proxy"] == "http://proxy.example.org"
        assert env["LC_ALL"] == "C"


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
def test_quickstart_does_not_pick_up_host_venv_commands(tmp_path, spec, monkeypatch):
    parent = tmp_path / "parent-venv"
    host_bin = parent / "bin"
    host_bin.mkdir(parents=True)
    (parent / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    program = host_bin / "host-only-release-tool"
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", str(host_bin) + os.pathsep + os.environ.get("PATH", ""))
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text("```sh\ntrue\n```\n\n```sh\nhost-only-release-tool\n```\n", encoding="utf-8")
    assert checks(spec, tmp_path, runner=without_pip)["actions"]["1"] == "FAIL"


@pytest.mark.skipif(os.name == "nt" or not shutil.which("sh"), reason="requires a POSIX shell")
@pytest.mark.parametrize(("history", "active", "expected"), [
    (False, False, "PASS"), (True, False, "FAIL"), (False, True, "FAIL"),
])
def test_quickstart_keeps_host_tools_outside_conda_environments(tmp_path, spec, monkeypatch, history, active, expected):
    root = tmp_path / "env"
    host_bin = root / "bin"
    metadata = root / "conda-meta"
    host_bin.mkdir(parents=True)
    metadata.mkdir()
    if history:
        (metadata / "history").touch()
    program = host_bin / "release-helper"
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", str(host_bin) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.delenv("CONDA_PREFIX", raising=False)
    if active:
        monkeypatch.setenv("CONDA_PREFIX", str(root))
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text("```sh\ntrue\n```\n\n```sh\nrelease-helper\n```\n", encoding="utf-8")
    assert checks(spec, tmp_path, runner=without_pip)["actions"]["1"] == expected


def test_retirement_install_and_import_use_the_fresh_interpreter(tmp_path, spec):
    commands = []

    def run(argv, *, cwd, env, **kwargs):
        _mark_quickstart(env)
        if "install" in argv or "-W" in argv:
            commands.append((Path(argv[0]), cwd))
        warning = b"DeprecationWarning: Use new-package instead\n" if "-W" in argv else b""
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=warning)

    assert checks(spec, tmp_path, runner=run)["actions"]["2"] == "PASS"
    assert len(commands) == 2
    for interpreter, cwd in commands:
        suffix = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        assert interpreter == cwd / "venv" / suffix


@pytest.mark.parametrize("shell", ["cmd", "powershell"])
@pytest.mark.skipif(os.name != "nt", reason="requires a native Windows shell")
def test_windows_quickstart_stops_at_nonzero_exit(tmp_path, spec, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is unavailable")
    spec["quickstart"]["shell"] = shell
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text(
        '```\npython -c "import sys; sys.exit(4)"\npython -c "print(1)"\n```\n\n```\npython -c "print(2)"\n```\n',
        encoding="utf-8",
    )
    assert checks(spec, tmp_path, runner=without_pip)["actions"]["1"] == "FAIL"


@pytest.mark.skipif(os.name != "nt", reason="requires a native Windows shell")
@pytest.mark.parametrize("activation", ["activate.bat", "call activate.bat", "activate"])
def test_cmd_quickstart_returns_from_activation(tmp_path, spec, activation):
    spec["quickstart"]["shell"] = "cmd"
    spec["retirements"] = []
    verb, _, name = activation.rpartition(" ")
    activate = f"{verb} venv\\Scripts\\{name}".lstrip()
    (tmp_path / "guide.md").write_text(
        f'```cmd\nset "VIRTUAL_ENV="\n{activate}\n'
        '>venv\\Scripts\\release-shim.cmd echo @set "RELEASE_SHIM=ready"\nrelease-shim\n```\n\n'
        '```cmd\nif not defined VIRTUAL_ENV exit 4\nif not "%RELEASE_SHIM%"=="ready" exit 5\n'
        'for %i in (one two) do @echo %i>>iterations.txt\n'
        'findstr /x one iterations.txt\nfindstr /x two iterations.txt\n```\n',
        encoding="utf-8",
    )
    assert checks(spec, tmp_path, runner=without_pip)["actions"]["1"] == "PASS"


def test_cmd_quickstart_checks_each_complete_command(tmp_path, spec):
    spec["quickstart"]["shell"] = "cmd"
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text(
        '```\nfirst ^\nmore.bat\nif exist marker (\n  @".\\batch tools\\activate.CMD"\n)\n'
        'call existing.bat\necho example.bat\n```\n\n```\nthird\n```\n',
        encoding="utf-8",
    )
    scripts = []

    def run(argv, *, cwd, env, **kwargs):
        _mark_quickstart(env)
        if argv[0] == "cmd":
            scripts.append(kwargs["input"].decode("ascii").replace("\r\n", "\n"))
        return process.Completed(tuple(map(str, argv)), 0)

    assert checks(spec, tmp_path, runner=run)["actions"]["1"] == "PASS"
    [script] = scripts
    assert "first ^\nmore.bat\nif" in script
    assert '\nif exist marker (\n  @".\\batch tools\\activate.CMD"\n)\nif' in script
    assert "\ncall existing.bat\n" in script
    assert "\necho example.bat\n" in script


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
@pytest.mark.parametrize("install", ["true", "exit 0"])
def test_quickstart_cannot_hide_product_errors_or_skip_the_run(tmp_path, spec, install):
    spec["retirements"] = []
    (tmp_path / "guide.md").write_text(
        f'```sh\n{install}\n```\n\n```sh\necho "Error: connection refused while calling the product server" >&2\nexit 1\n```\n',
        encoding="utf-8",
    )
    report = checks(spec, tmp_path, runner=without_pip)
    assert report["actions"]["1"] == "FAIL"
    expected = "documented quickstart exited 1" if install == "true" else "ended before the documented quickstart ran"
    assert expected in report["items"][0]["reason"]


_SPHINX = (
    '<html><body><div class="highlight-bash notranslate"><div class="highlight"><pre><span></span>true\n</pre></div></div>'
    '<div class="highlight-python"><div class="highlight"><pre><span></span><span class="linenos">1</span>'
    '<span class="kn">import</span><span class="w"> </span><span class="nn">sys</span>\n'
    '<span class="linenos">2</span><span class="nb">print</span><span class="p">(</span><span class="n">sys</span>'
    '<span class="o">.</span><span class="n">version_info</span><span class="p">[</span><span class="mi">0</span>'
    '<span class="p">])</span>\n</pre></div></div></body></html>'
)


def _quickstart_row(tmp_path, spec, files, install, run, runner):
    spec["retirements"] = []
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    spec["quickstart"].update(install=install, run=run)
    [row] = [item for item in checks(spec, tmp_path, runner=runner)["items"] if item["action"] == 1]
    return row


def _never(*args, **kwargs):
    pytest.fail("a quickstart in a format the check does not read reached a process")


@pytest.mark.parametrize("name, content", [
    ("page.rst", "Quick start\n===========\n\nInstall\n~~~~~~~\n\necho PROSE-RAN-AS-SHELL\n\n.. code-block:: bash\n\n    true\n"),
    ("guide.adoc", "= Quick start\n\n[source,sh]\n----\ntrue\n----\n"),
    ("guide.ipynb", '{"cells": [{"cell_type": "code", "source": ["true"]}], "nbformat": 4}'),
    ("open.md", "```sh\ntrue\n```\n\nProse.\n\n```sh\necho last\n\nProse after a fence that never closes.\n"),
    ("open.html", "<html><body><pre>true</pre><pre>echo last\n</body></html>"),
])
def test_quickstart_in_a_format_the_check_cannot_read_is_inconclusive_and_runs_nothing(tmp_path, spec, name, content):
    block = {"source": name, "block": 2 if name.startswith("open") else 1}
    row = _quickstart_row(tmp_path, spec, {name: content}, {"source": name, "block": 1}, block, _never)
    assert (row["status"], row["location"]) == ("INCONCLUSIVE", name)
    assert any(word in row["reason"] for word in ("reStructuredText", "AsciiDoc", "notebook", "no closing fence", "not closed"))


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
def test_sphinx_html_quickstart_runs_its_pre_blocks_without_line_numbers_and_python_runs_as_a_file(tmp_path, spec):
    ran = []

    def run(argv, **kwargs):
        ran.append(argv[-1])
        return without_pip(argv, **kwargs)

    row = _quickstart_row(tmp_path, spec, {"sphinx.html": _SPHINX}, {"source": "sphinx.html", "block": 1},
                          {"source": "sphinx.html", "block": 2, "language": "python"}, run)
    assert row["status"] == "PASS"
    assert re.fullmatch(r'true\n\n: > "\$DOKIMI_RELEASE_PHASE"\npython /\S+/quickstart-run\.py', ran[-1])


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
def test_python_block_runs_after_the_install_block_changed_directory(tmp_path, spec):
    row = _quickstart_row(tmp_path, spec, {"python.md": "```sh\nmkdir project\ncd project\n```\n\n```python\nprint('ok')\n```\n"},
                          {"source": "python.md", "block": 1}, {"source": "python.md", "block": 2, "language": "python"},
                          without_pip)
    assert row["status"] == "PASS"


@pytest.mark.parametrize("shell, name, quoted", [
    ("sh", "a b", "'{}/quickstart-run.py'"),
    ("bash", "a b", "'{}/quickstart-run.py'"),
    ("bash", "plain", "{}/quickstart-run.py"),
    ("cmd", "a b", '"{}/quickstart-run.py"'),
    ("powershell", "a b", "'{}/quickstart-run.py'"),
    ("powershell", "it's", "'{}/quickstart-run.py'"),
])
def test_python_block_command_names_its_file_by_a_path_quoted_for_the_shell(tmp_path, shell, name, quoted):
    work = tmp_path / name
    work.mkdir()
    command = _command("print(1)\n", "python", work, "run", shell)
    assert command == "python " + quoted.format(str(work).replace("'", "''") if "'" in name else work)
    assert (work / "quickstart-run.py").read_text() == "print(1)\n"


@pytest.mark.skipif(not shutil.which("sh"), reason="this quickstart documents a POSIX shell")
@pytest.mark.parametrize("code, status", [("import sys\nsys.exit(0)\n", "PASS"), ("import sys\nsys.exit(3)\n", "FAIL")])
def test_python_block_is_run_by_the_environments_python(tmp_path, spec, code, status):
    row = _quickstart_row(tmp_path, spec, {"python.md": f"```sh\ntrue\n```\n\n```python\n{code}```\n"},
                          {"source": "python.md", "block": 1}, {"source": "python.md", "block": 2, "language": "python"},
                          without_pip)
    assert row["status"] == status
    assert row.get("reason", "documented quickstart exited 3") == "documented quickstart exited 3"


def test_a_python_block_language_is_the_only_one_the_spec_takes(tmp_path, spec):
    spec["quickstart"]["run"]["language"] = "python"
    path = tmp_path / "spec.json"
    save_artifact("release_check_spec", spec, path)
    spec["quickstart"]["run"]["language"] = "ruby"
    with pytest.raises(ArtifactValidationError, match="language"):
        save_artifact("release_check_spec", spec, tmp_path / "bad.json")
    with pytest.raises(InputError, match=r"quickstart/run/language: 'ruby' is not supported.*#1996"):
        checks(spec, tmp_path, runner=_never)
