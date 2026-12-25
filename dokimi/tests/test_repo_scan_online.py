# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2109: ``repo scan --online`` checks the http(s) links of the scanned files; a dead one is a ``link-dead`` warning.

Opt-in and warnings only (docs/repo-evaluation-contract.md, `repo scan --online`). The network is fake: no request.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

from dokimi.cli_flags import CONCEPTS
from dokimi.commands.repo import cmd_repo_scan
from dokimi import external
from dokimi.external import online_checks
from dokimi.files import InputError
from dokimi.report.summary import render_annotations, summarize
from repo_eval_fixture import cli_parser
from tests.fake_web import Web, dns_failure

DOCS = "https://intelpython.github.io/dpctl/latest/docfiles/user_guides/manual/dpctl/queues.html"
ISSUE_AGENTS = f"""### AGENTS.md

- Queues are explained in [docs/queues.md](docs/queues.md) and in the [user guide][queues].

[queues]: {DOCS}
"""


@pytest.fixture(autouse=True)
def _no_environment_proxy(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)


def _repo(root: Path, agents: str = ISSUE_AGENTS, **more: str) -> Path:
    files = {"AGENTS.md": agents, "docs/queues.md": "# Queues\n", **more}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str, web: Web | None = None, monkeypatch=None, as_json: bool = True):
    """``repo scan`` of ``root``: the exit code and the document (its text without ``--json``). ``web`` is the network."""
    if web is not None:
        monkeypatch.setattr(online_checks, "make_client", web.client)
    args = cli_parser().parse_args(["repo", "scan", str(root), *argv, *(["--json"] if as_json else [])])
    assert args.func is cmd_repo_scan
    code = 0
    try:
        cmd_repo_scan(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    out = capsys.readouterr().out
    return code, json.loads(out) if as_json else out


def _dead(doc: dict) -> list[tuple[str, int, str]]:
    return [(d["file"], d["line"], d["why"]) for d in doc["data"].get("online", {}).get("dead_links", [])]


def _link_findings(doc: dict) -> list[tuple[str, str, int, str]]:
    return [(s["subject"], f["level"], f["line"], f["message"]) for s in doc["subjects"] for f in s["findings"]
            if f["code"] == "link-dead"]


def _heads(web: Web, url: str) -> int:
    return sum(1 for method, seen in web.requests if method == "HEAD" and seen == url)


def test_the_issues_queues_definition_is_a_dead_link_at_its_line(tmp_path, capsys, monkeypatch):
    web = Web({DOCS: 404})
    code, doc = _scan(capsys, _repo(tmp_path), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0
    assert _dead(doc) == [("AGENTS.md", 5, f"link {DOCS} returned 404")]
    assert _link_findings(doc) == [("AGENTS.md", "warn", 5, f"link {DOCS} returned 404")]


def test_a_dead_link_changes_no_claim_no_count_and_no_exit_code_under_the_gate(tmp_path, capsys, monkeypatch):
    root = _repo(tmp_path)
    offline_code, offline = _scan(capsys, root, "--fail-on", "fail")
    code, online = _scan(capsys, root, "--online", "--fail-on", "fail", web=Web({DOCS: 404}), monkeypatch=monkeypatch)
    assert offline_code == code == 0
    assert online["data"]["counts"] == offline["data"]["counts"]
    assert offline["data"]["counts"]["total"] == 2
    assert online["data"]["claims"] == offline["data"]["claims"]
    assert online["verdict"] == offline["verdict"] == "pass" and online["status"] == "complete"
    assert [f for s in online["subjects"] for f in s["findings"] if f["level"] == "error"] == []


def test_the_report_without_online_has_no_online_key_and_no_request_is_made(tmp_path, capsys, monkeypatch):
    def no_client():
        raise AssertionError("a scan without --online opened a client")

    monkeypatch.setattr(online_checks, "make_client", no_client)
    code, doc = _scan(capsys, _repo(tmp_path))
    assert code == 0
    assert "online" not in doc["data"]
    assert _link_findings(doc) == []


def test_an_offline_scan_does_not_import_httpx_which_the_core_install_lacks(tmp_path, capsys, monkeypatch):
    attempted: list[str] = []

    class Recorder:
        """Notes each import of httpx or of the probe module and lets the import go on."""

        @staticmethod
        def find_spec(name, path=None, target=None):
            if name in ("httpx", "dokimi.external.online_checks"):
                attempted.append(name)
            return None

    monkeypatch.delitem(sys.modules, "httpx", raising=False)
    monkeypatch.delitem(sys.modules, "dokimi.external.online_checks", raising=False)
    monkeypatch.delattr(external, "online_checks", raising=False)  # restored with the rest: a late import must not stay
    monkeypatch.setattr(sys, "meta_path", [Recorder, *sys.meta_path])
    root = _repo(tmp_path)
    code, doc = _scan(capsys, root)
    code_text, text = _scan(capsys, root, as_json=False)
    assert (code, code_text) == (0, 0) and doc["data"]["counts"]["total"] == 2 and "claims: 2 " in text
    assert attempted == []


def _help(capsys, *words: str) -> str:
    with pytest.raises(SystemExit):
        cli_parser().parse_args([*words, "--help"])
    return " ".join(capsys.readouterr().out.split())


def test_the_help_of_online_names_the_links_of_a_repository_and_catalog_check_keeps_its_line(capsys):
    scan = _help(capsys, "repo", "scan")
    assert "[--online]" in scan and "Opt in to a network check of the http(s) links of the scanned files" in scan
    catalog = _help(capsys, "catalog", "check")
    assert "--online Opt in to network checks of the skills: a pip/npm/npx package missing" in catalog
    concept = next(c for c in CONCEPTS if c.name == "online")
    assert "packages and links" in concept.help and "a repository's guidance" in concept.help


def test_an_online_scan_is_the_offline_scan_plus_its_online_block_and_findings(tmp_path, capsys, monkeypatch):
    root = _repo(tmp_path)
    _, offline = _scan(capsys, root)
    _, online = _scan(capsys, root, "--online", web=Web({DOCS: 404}), monkeypatch=monkeypatch)
    online["data"].pop("online")
    assert online["data"] == offline["data"]


@pytest.mark.parametrize("status", [404, 410])
def test_a_404_and_a_410_link_are_dead(tmp_path, capsys, monkeypatch, status):
    code, doc = _scan(capsys, _repo(tmp_path), "--online", web=Web({DOCS: status}), monkeypatch=monkeypatch)
    assert _dead(doc) == [("AGENTS.md", 5, f"link {DOCS} returned {status}")]


@pytest.mark.parametrize("answer", [200, 301, 403, 500, 503, httpx.ReadTimeout("slow")])
def test_any_other_answer_and_a_timeout_are_no_finding(tmp_path, capsys, monkeypatch, answer):
    web = Web({DOCS: answer})
    code, doc = _scan(capsys, _repo(tmp_path), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0 and _dead(doc) == [] and _link_findings(doc) == []
    assert doc["data"]["online"]["checked"] + doc["data"]["online"]["unchecked"] == 1


def test_a_dns_failure_is_dead_when_another_probe_got_an_answer(tmp_path, capsys, monkeypatch):
    other = "https://docs.acme.dev/guide"
    agents = f"- [a]({DOCS}) and [b]({other}).\n"
    code, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=Web({DOCS: dns_failure()}), monkeypatch=monkeypatch)
    assert _dead(doc) == [("AGENTS.md", 1, f"link {DOCS} does not resolve (DNS failure)")]
    assert doc["data"]["online"]["checked"] == 2 and doc["data"]["online"]["unchecked"] == 0


def test_a_dns_failure_with_no_answer_in_the_run_is_not_checked_and_not_dead(tmp_path, capsys, monkeypatch):
    code, doc = _scan(capsys, _repo(tmp_path), "--online", web=Web({DOCS: dns_failure()}), monkeypatch=monkeypatch)
    assert code == 0 and _dead(doc) == []
    online = doc["data"]["online"]
    assert (online["checked"], online["unchecked"], online["not_checked"]["dns"]) == (0, 1, 1)


def test_one_url_twice_in_a_file_and_in_two_files_is_one_probe_and_a_finding_at_each_place(tmp_path, capsys, monkeypatch):
    agents = f"- [one]({DOCS})\n- [two]({DOCS})\n"
    root = _repo(tmp_path, agents, **{"docs/guide.md": f"# Guide\n\n[queues]({DOCS})\n"})
    web = Web({DOCS: 404})
    _, doc = _scan(capsys, root, "--online", "--manifest-file", str(_manifest(tmp_path)), web=web, monkeypatch=monkeypatch)
    assert _heads(web, DOCS) == 1
    assert sorted(_dead(doc)) == [("AGENTS.md", 1, f"link {DOCS} returned 404"), ("AGENTS.md", 2, f"link {DOCS} returned 404"),
                                  ("docs/guide.md", 3, f"link {DOCS} returned 404")]
    assert sorted((s, line) for s, _, line, _ in _link_findings(doc)) == [("AGENTS.md", 1), ("AGENTS.md", 2), ("docs/guide.md", 3)]
    assert doc["data"]["online"]["checked"] == 1


def _manifest(root: Path) -> Path:
    """A manifest that scans AGENTS.md and the docs: `guidance.globs` and `also_scan` (the doc is a listed file)."""
    path = root.parent / f"{root.name}-repo.yaml"
    path.write_text("schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\n"
                    "guidance:\n  globs: [AGENTS.md]\n  also_scan: [docs/guide.md]\n", encoding="utf-8")
    return path


def test_an_inline_link_and_a_reference_definition_are_both_probed(tmp_path, capsys, monkeypatch):
    inline, ref = "https://docs.acme.dev/inline", "https://docs.acme.dev/ref"
    agents = f"- See [inline]({inline}) and [ref][r].\n\n[r]: {ref}\n"
    web = Web({inline: 404, ref: 404})
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert _dead(doc) == [("AGENTS.md", 1, f"link {inline} returned 404"), ("AGENTS.md", 3, f"link {ref} returned 404")]


def test_the_parentheses_after_a_defined_reference_are_text_and_are_not_probed(tmp_path, capsys, monkeypatch):
    text, nested = "https://docs.acme.dev/appendix", "https://docs.acme.dev/nested"
    agents = f"- See [guide][ok]({text}) and [more][ok]([x]({nested})).\n\n[ok]: docs/queues.md\n"
    web = Web(default=404)
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert [seen for _, seen in web.requests] == [nested, nested]  # HEAD, then GET: the link inside the text stays
    assert _dead(doc) == [("AGENTS.md", 1, f"link {nested} returned 404")]


def test_a_link_with_an_uppercase_scheme_to_another_site_is_probed(tmp_path, capsys, monkeypatch):
    web = Web({"https://docs.acme.dev/missing": 404})
    agents = "- See [guide](HTTPS://docs.acme.dev/missing).\n"
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert _dead(doc) == [("AGENTS.md", 1, "link HTTPS://docs.acme.dev/missing returned 404")]


def test_a_link_in_a_code_fence_or_a_code_span_is_not_probed(tmp_path, capsys, monkeypatch):
    fenced, spanned = "https://docs.acme.dev/fenced", "https://docs.acme.dev/spanned"
    agents = f"```md\n[a]({fenced})\n[r]: {fenced}\n```\n\nWrite `[b]({spanned})` in a doc.\n"
    web = Web(default=404)
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert web.requests == [] and _dead(doc) == []
    assert doc["data"]["online"]["checked"] == doc["data"]["online"]["unchecked"] == 0


def test_the_fragment_of_a_link_is_not_sent_and_its_anchors_are_one_request(tmp_path, capsys, monkeypatch):
    page = "https://docs.acme.dev/page"
    agents = f"- [a]({page}#one) and [b]({page}#two).\n"
    web = Web({page: 404})
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert {url for _, url in web.requests} == {page}
    assert _heads(web, page) == 1
    assert [d[:2] for d in _dead(doc)] == [("AGENTS.md", 1), ("AGENTS.md", 1)]


def test_the_punctuation_of_a_destination_is_part_of_the_url_a_query_is_kept(tmp_path, capsys, monkeypatch):
    dotted, query = "https://docs.acme.dev/page.", "https://docs.acme.dev/p?a=1&b=2"
    agents = f"- [a]({dotted}) and [b]({query}).\n"
    web = Web({dotted: 404, query: 404})
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert [why for _, _, why in _dead(doc)] == [f"link {dotted} returned 404", f"link {query} returned 404"]


def test_an_angle_bracket_target_is_probed_without_its_brackets(tmp_path, capsys, monkeypatch):
    plain, spaced = "https://docs.acme.dev/angle", "https://docs.acme.dev/a b"
    agents = f"- [a](<{plain}>)\n- [b](<{spaced}>)\n\n[r]: <https://docs.acme.dev/ref>\n"
    web = Web(default=404)
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert {url for _, url in web.requests} == {plain, "https://docs.acme.dev/a%20b", "https://docs.acme.dev/ref"}
    assert [(file, line) for file, line, _ in _dead(doc)] == [("AGENTS.md", 1), ("AGENTS.md", 2), ("AGENTS.md", 4)]


def test_a_private_host_a_template_and_another_scheme_make_no_request(tmp_path, capsys, monkeypatch):
    agents = ("- [a](http://localhost/x) [b](http://127.0.0.1:8000/y) [c](http://intranet/z) [d](https://x.org/{id})\n"
              "- [e](ftp://docs.acme.dev/f) [f](mailto:a@docs.acme.dev) [g](https://example.com/h)\n")
    web = Web(default=404)
    code, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0 and web.requests == [] and _dead(doc) == []


def test_an_angle_bracket_template_variable_in_a_destination_makes_no_request(tmp_path, capsys, monkeypatch):
    agents = "- [a](https://docs.acme.dev/<id>) and [b][r]\n\n[r]: https://docs.acme.dev/users/<id>/keys\n"
    web = Web(default=404)
    code, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0 and web.requests == [] and _dead(doc) == []


def test_an_entity_encoded_template_variable_in_a_destination_makes_no_request(tmp_path, capsys, monkeypatch):
    agents = "- [a](https://docs.acme.dev/&#123;id&#125;) and [b](https://docs.acme.dev/&lt;id&gt;) and [c][r]\n\n[r]: <https://docs.acme.dev/&#36;&#123;V&#125;>\n"
    web = Web(default=404)
    code, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0 and web.requests == [] and _dead(doc) == []


def test_a_template_variable_after_a_space_in_an_angle_bracket_destination_makes_no_request(tmp_path, capsys, monkeypatch):
    agents = ("- [a](<https://docs.acme.dev/a {id}>) and [b](<https://docs.acme.dev/a &#123;id&#125;>)\n"
              "- [c](<https://docs.acme.dev/a <id>>) and [d](<https://docs.acme.dev/a ${V}>)\n")
    web = Web(default=404)
    code, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0 and web.requests == [] and _dead(doc) == []


def test_an_escaped_or_entity_encoded_scheme_is_decoded_before_it_is_read_as_http(tmp_path, capsys, monkeypatch):
    escaped, entity = "https://docs.acme.dev/escaped", "https://docs.acme.dev/entity"
    agents = ("- [a](https\\://docs.acme.dev/escaped)\n\n[r]: https&#58;//docs.acme.dev/entity\n"
              "- [b](ftp&#58;//docs.acme.dev/f)\n")
    web = Web(default=404)
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert {url for _, url in web.requests} == {escaped, entity}
    assert [(file, line) for file, line, _ in _dead(doc)] == [("AGENTS.md", 1), ("AGENTS.md", 3)]
    assert doc["data"]["online"]["checked"] == 2


def test_a_destination_with_a_bracket_or_a_pipe_is_probed_whole(tmp_path, capsys, monkeypatch):
    bracket, pipe = "https://docs.acme.dev/a]b", "https://docs.acme.dev/c|d"
    agents = f"- [a]({bracket}) and [b]({pipe})\n"
    web = Web(default=200)
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert {url for _, url in web.requests} == {bracket, pipe}
    assert _dead(doc) == []


def test_a_redirect_into_a_private_host_is_not_requested_and_counted_unchecked(tmp_path, capsys, monkeypatch):
    start = "https://docs.acme.dev/old"

    class Redirecting(Web):
        def handle(self, request):
            self.requests.append((request.method, str(request.url)))
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    web = Redirecting()
    _, doc = _scan(capsys, _repo(tmp_path, f"- [a]({start})\n"), "--online", web=web, monkeypatch=monkeypatch)
    assert {url for _, url in web.requests} == {start}
    assert _dead(doc) == [] and doc["data"]["online"]["not_checked"]["internal"] == 1


def test_a_link_into_the_repository_itself_keeps_its_claim_and_is_not_probed(tmp_path, capsys, monkeypatch):
    own = "https://github.com/acme/toy/blob/main/docs/queues.md"
    manifest = ("schema: repo_manifest.v1\nid: toy\nsource: {url: https://github.com/acme/toy}\n"
                "guidance:\n  instructions: all\n")
    root = _repo(tmp_path, f"- [q]({own})\n", **{".github/dokimi/repo.yaml": manifest})
    web = Web(default=404)
    _, doc = _scan(capsys, root, "--online", "--manifest", ".github/dokimi/repo.yaml", web=web, monkeypatch=monkeypatch)
    assert [c["status"] for c in doc["data"]["claims"] if c["kind"] == "link"] == ["ok"]
    assert web.requests == [] and _dead(doc) == []


def test_the_other_pages_of_the_repository_are_not_probed_but_another_repository_is(tmp_path, capsys, monkeypatch):
    mine = ["https://github.com/acme/toy/issues/12", "https://github.com/Acme/Toy/pull/3#issuecomment-1",
            "https://github.com/acme/toy/wiki", "https://github.com/acme/toy", "<https://github.com/acme/toy?tab=readme>"]
    other = ["https://github.com/acme/toy-extra/issues/1", "https://github.com/acme/other/issues/2"]
    manifest = ("schema: repo_manifest.v1\nid: toy\nsource: {url: https://github.com/acme/toy}\n"
                "guidance:\n  instructions: all\n")
    text = "".join(f"- [l]({url})\n" for url in mine + other)
    root = _repo(tmp_path, text, **{".github/dokimi/repo.yaml": manifest})
    web = Web(default=404)
    _, doc = _scan(capsys, root, "--online", "--manifest", ".github/dokimi/repo.yaml", web=web, monkeypatch=monkeypatch)
    assert {url for _, url in web.requests} == set(other)
    assert sorted(why for _, _, why in _dead(doc)) == sorted(f"link {url} returned 404" for url in other)


def _scan_of_repository(tmp_path, capsys, monkeypatch, source: str, links: list[str]):
    """An online scan of a repository whose ``source.url`` is ``source``, with one list item per link; the requests made."""
    manifest = f"schema: repo_manifest.v1\nid: toy\nsource: {{url: '{source}'}}\nguidance:\n  instructions: all\n"
    root = _repo(tmp_path, "".join(f"- [l]({url})\n" for url in links), **{".github/dokimi/repo.yaml": manifest})
    web = Web(default=404)
    _, doc = _scan(capsys, root, "--online", "--manifest", ".github/dokimi/repo.yaml", web=web, monkeypatch=monkeypatch)
    return {url for _, url in web.requests}, doc


def test_an_escape_or_character_reference_in_a_link_to_the_repository_does_not_make_it_another_page(tmp_path, capsys, monkeypatch):
    mine = ["https://github.com/acme/my\\_repo/issues/3", "https://github.com/acme/my&#95;repo/issues/3",
            "https://github.com/acme/my&lowbar;repo/issues/3"]
    other = ["https://github.com/acme/my\\_repo2/issues/3", "https://github.com/acme/my&#95;repo2/issues/3"]
    requested, _ = _scan_of_repository(tmp_path, capsys, monkeypatch, "https://github.com/acme/my_repo", [*mine, *other])
    assert requested == {"https://github.com/acme/my_repo2/issues/3"}


def test_the_clone_url_of_the_repository_is_one_of_its_pages_and_a_longer_name_is_not(tmp_path, capsys, monkeypatch):
    clone, longer = "https://github.com/acme/toy.git", "https://github.com/acme/toy.github.io/x"
    requested, _ = _scan_of_repository(tmp_path, capsys, monkeypatch, "https://github.com/acme/toy", [clone, longer])
    assert requested == {longer}


@pytest.mark.parametrize("source", ["git@github.com:acme/toy.git", "ssh://git@github.com/acme/toy", "ssh://git@github.com/Acme/Toy.git/"])
def test_a_source_url_written_for_ssh_names_the_same_repository(tmp_path, capsys, monkeypatch, source):
    mine, other = ["https://github.com/acme/toy/issues/12", "https://github.com/acme/toy"], "https://github.com/acme/toy2/issues/1"
    requested, _ = _scan_of_repository(tmp_path, capsys, monkeypatch, source, [*mine, other])
    assert requested == {other}


def test_a_link_into_a_repository_that_is_not_on_github_keeps_its_claim_and_is_not_probed(tmp_path, capsys, monkeypatch):
    own, other = "https://gitlab.com/acme/toy/blob/main/docs/queues.md", "https://gitlab.com/acme/other/issues/1"
    requested, doc = _scan_of_repository(tmp_path, capsys, monkeypatch, "https://gitlab.com/acme/toy", [own, other])
    assert [c["status"] for c in doc["data"]["claims"] if c["kind"] == "link"] == ["ok"]
    assert requested == {other}


def test_a_link_into_a_repository_not_on_github_with_an_escaped_scheme_is_not_probed_either(tmp_path, capsys, monkeypatch):
    """#2278: the link claim is made on the decoded target, so the target is decoded before it is matched as the repository's own."""
    own = ["https\\://gitlab.com/acme/toy/blob/main/docs/queues.md", "https&#58;//gitlab.com/acme/toy/blob/main/docs/queues.md"]
    other = "https://gitlab.com/acme/other/issues/1"
    requested, doc = _scan_of_repository(tmp_path, capsys, monkeypatch, "https://gitlab.com/acme/toy", [*own, other])
    assert [c["status"] for c in doc["data"]["claims"] if c["kind"] == "link"] == ["ok", "ok"]
    assert requested == {other}


def test_an_empty_destination_is_no_link_to_probe(tmp_path, capsys, monkeypatch):
    web = Web(default=404)
    code, doc = _scan(capsys, _repo(tmp_path, "- [guide](<>) and [b](< >)\n"), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0 and web.requests == [] and _dead(doc) == []


def test_a_port_out_of_range_or_a_user_and_password_make_no_request(tmp_path, capsys, monkeypatch):
    agents = ("- [a](https://docs.acme.dev:99999/x) [b](https://docs.acme.dev:abc/x) [c](https://me:pw@docs.acme.dev/y)\n"
              "- [d](<https://me@docs.acme.dev/z>)\n")
    web = Web(default=404)
    code, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert code == 0 and web.requests == [] and _dead(doc) == []
    port = "https://docs.acme.dev:8443/ok"
    _, doc = _scan(capsys, _repo(tmp_path / "p", f"- [a]({port})\n"), "--online", web=web, monkeypatch=monkeypatch)
    assert {url for _, url in web.requests} == {port} and [d[:2] for d in _dead(doc)] == [("AGENTS.md", 1)]


def test_online_on_a_core_install_without_httpx_is_a_refusal_that_names_the_full_lock(tmp_path, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "httpx", None)
    monkeypatch.delitem(sys.modules, "dokimi.external.online_checks", raising=False)
    monkeypatch.delattr(external, "online_checks")
    args = cli_parser().parse_args(["repo", "scan", str(_repo(tmp_path)), "--online", "--json"])
    with pytest.raises(InputError, match=r"needs httpx.*core install.*full"):
        cmd_repo_scan(args)


def test_the_online_record_counts_the_urls_checked_and_not_checked(tmp_path, capsys, monkeypatch):
    ok, dead, slow = "https://docs.acme.dev/ok", "https://docs.acme.dev/dead", "https://docs.acme.dev/slow"
    agents = f"- [a]({ok}) [b]({dead}) [c]({slow})\n"
    web = Web({dead: 404, slow: httpx.ReadTimeout("slow")})
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert doc["data"]["online"] == {
        "checked": 2, "unchecked": 1, "not_checked": {"network": 1, "dns": 0, "internal": 0, "over_cap": 0},
        "dead_links": [{"file": "AGENTS.md", "line": 1, "url": dead, "why": f"link {dead} returned 404"}]}


def test_urls_past_the_cap_of_the_run_are_not_probed_and_counted(tmp_path, capsys, monkeypatch):
    cap = online_checks.MAX_URLS_PER_SCAN
    agents = "".join(f"- [a](https://docs.acme.dev/p{n})\n" for n in range(cap + 3))
    web = Web()
    _, doc = _scan(capsys, _repo(tmp_path, agents), "--online", web=web, monkeypatch=monkeypatch)
    assert len({url for _, url in web.requests}) == cap
    assert doc["data"]["online"]["checked"] == cap and doc["data"]["online"]["not_checked"]["over_cap"] == 3


def test_the_text_report_has_the_online_line_and_each_dead_link(tmp_path, capsys, monkeypatch):
    _, text = _scan(capsys, _repo(tmp_path), "--online", web=Web({DOCS: 404}), monkeypatch=monkeypatch, as_json=False)
    assert "  # online: 1 checked, 0 not checked\n" in text
    assert f"  WARN link-dead AGENTS.md:5 -- link {DOCS} returned 404\n" in text
    _, offline = _scan(capsys, _repo(tmp_path), as_json=False)
    assert "online" not in offline


def test_the_annotations_show_the_dead_link_at_its_file_and_line(tmp_path, capsys, monkeypatch):
    _, doc = _scan(capsys, _repo(tmp_path / "r"), "--online", web=Web({DOCS: 404}), monkeypatch=monkeypatch)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "repo-scan.json").write_text(json.dumps(doc), encoding="utf-8")
    annotations = render_annotations(summarize([str(tmp_path / "out")]))
    assert f"::warning file=AGENTS.md,line=5,title=repo scan link-dead::AGENTS.md: link {DOCS} returned 404" in annotations
