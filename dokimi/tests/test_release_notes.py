# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""scripts/release_notes.py and scripts/prepare_release.py: the version and the Release body (docs/releasing.md)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, PROJECT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up there
    spec.loader.exec_module(module)
    return module


rn = _load("release_notes")
prep = _load("prepare_release")
ORDER = ["Breaking", "Added", "Changed", "Deprecated", "Removed", "Fixed", "Security", "Documentation"]
LINK = "https://example.test/CHANGELOG.md#changelog-1.2.3"


@pytest.mark.parametrize("current, counts, expected", [
    ("0.2.0", {"Fixed": 3}, "0.2.1"),
    ("0.2.0", {"Security": 1, "Documentation": 2}, "0.2.1"),
    ("0.2.0", {"Added": 1, "Fixed": 9}, "0.3.0"),
    ("0.2.5", {"Changed": 1}, "0.3.0"),
    ("0.2.0", {"Deprecated": 1}, "0.3.0"),
    ("0.2.0", {"Removed": 1}, "0.3.0"),
    ("0.2.0", {"Breaking": 1}, "0.3.0"),
    ("1.4.2", {"Breaking": 1}, "2.0.0"),
    ("1.4.2", {"Removed": 1}, "2.0.0"),
    ("1.4.2", {"Added": 1}, "1.5.0"),
    ("1.4.2", {"Fixed": 1}, "1.4.3"),
    ("0.2.0", {}, None),
    ("0.2.0", {"Fixed": 0}, None),
])
def test_the_version_follows_the_categories_as_releasing_md_says(current, counts, expected):
    """docs/releasing.md "Version numbers": before 1.0 the minor is the breaking one; new features are minor too."""
    assert rn.next_version(current, counts) == expected


def test_a_version_that_is_not_x_y_z_is_refused():
    with pytest.raises(ValueError, match="X.Y.Z"):
        rn.next_version("0.3", {"Fixed": 1})


SECTION = """Full list of changes: [compare](https://example.test).

### Fixed

- **Fix one.** Long
  text.

- **Fix two.** More.

### Added

- **New thing.** Body.

```md
### Not a heading
- not an entry
```

- plain entry with no lead-in. Second sentence.

<!--
### Removed
- hidden
-->

### Changed

- **Changed default.** Users must react.
"""


def test_parse_reads_categories_entries_and_preamble_not_fences_or_comments():
    section = rn.parse(SECTION)
    assert section.preamble.startswith("Full list of changes")
    assert list(section.categories) == ["Fixed", "Added", "Changed"]
    assert len(section.categories["Fixed"]) == 2 and section.categories["Fixed"][0].endswith("text.")
    assert len(section.categories["Added"]) == 2 and "### Not a heading" in section.categories["Added"][0]


def test_parse_keeps_reading_after_a_fence_in_a_quote_that_shows_an_open_comment():
    """#2230: a quoted fence is a fence, so its ``<!--`` hides neither the entry nor the next category."""
    text = ("### Fixed\n\n> ```html\n> <!-- an open one\n> ```\n\n- ```md\n  - **Example.** x\n  ```\n\n- **One.** a.\n\n"
            "### Added\n\n- **Two.** b.\n")
    assert rn.parse(text).categories == {"Fixed": ["- **One.** a."], "Added": ["- **Two.** b."]}


def test_parse_reads_a_bullet_in_a_raw_html_block_as_text_and_the_bullet_after_it_as_an_entry():
    """A draft in a ``<div>`` is raw HTML, so it is no entry (the release check reads it so too); the bullet after the block is one."""
    draft = "### Fixed\n\n<div>\n<!--\n- Draft entry\n-->\n</div>\n"
    assert rn.parse(draft).categories == {"Fixed": []}
    after = "### Fixed\n\n<div>\n- Raw bullet\n</div>\n\n- **Real.** x.\n"
    assert rn.parse(after).categories == {"Fixed": ["- **Real.** x."]}


@pytest.mark.parametrize("html", ["<!-- a --> <!-- b", "<details>\n<!-- start"])
def test_parse_skips_the_bullets_in_a_comment_an_html_block_leaves_open(html):
    """The ``<!--`` left open in the block hides the bullets up to the next ``-->``, as the release check reads them."""
    text = f"### Added\n\n{html}\n\n- hidden\n\n-->\n\n- **Real.** x.\n"
    assert rn.parse(text).categories == {"Added": ["- **Real.** x."]}


def test_an_indented_top_level_bullet_is_an_entry_and_a_deeper_one_is_nested_in_it(tmp_path):
    text = "### Changed\n\n  - **New default.** Details.\n    - a nested point\n  - **Second.** More.\n"
    section = rn.parse(text)
    assert section.categories["Changed"] == ["- **New default.** Details.\n  - a nested point", "- **Second.** More."]
    (tmp_path / "f.md").write_text(text, encoding="utf-8")
    assert rn.fragment_categories(tmp_path) == {"Changed": 2}
    assert rn.next_version("0.2.0", rn.fragment_categories(tmp_path)) == "0.3.0"


def test_the_text_a_category_opens_with_is_kept_in_every_form():
    section = rn.parse("### Changed\n\nBack up the database before upgrading.\n\n- **New storage.** Details.\n\n"
                       "### Fixed\n\nOnly a note.\n")
    assert section.leads == {"Changed": "Back up the database before upgrading.", "Fixed": "Only a note."}
    assert section.categories == {"Changed": ["- **New storage.** Details."], "Fixed": []}
    for form in (1, 2, 3, 4):
        body = rn.render(section, ORDER, form, LINK)
        assert "### Changed\n\nBack up the database before upgrading.\n\n- **New storage.** Details." in body
        assert "### Fixed\n\nOnly a note." in body and "0 entries" not in body


def test_lead_is_the_bold_lead_in_even_across_lines_else_the_first_sentence():
    assert rn.lead("- **Fix\n  across lines.** Body") == "Fix across lines."
    assert rn.lead("- plain entry. Second.") == "plain entry."
    long = "- " + "x" * 300
    assert len(rn.lead(long)) == rn.LEAD_FALLBACK and rn.lead(long).endswith("…")
    assert rn.has_lead("- **x** y") and not rn.has_lead("- x **y**")


def test_the_forms_shorten_only_what_is_not_must_read():
    section = rn.parse(SECTION)
    full = rn.render(section, ORDER, 1, LINK)
    assert "Long\n  text." in full and "Body." in full
    second = rn.render(section, ORDER, 2, LINK)
    assert "- Fix one." in second and "Long" not in second and "Users must react." in second
    assert "_2 entries in full: [CHANGELOG.md]" in second
    third = rn.render(section, ORDER, 3, LINK)
    assert "Fix one" not in third and "- New thing." in third
    fourth = rn.render(section, ORDER, 4, LINK)
    assert "New thing" not in fourth and "Users must react." in fourth
    assert fourth.index("### Added") < fourth.index("### Changed") < fourth.index("### Fixed")


def test_fitted_takes_the_first_form_under_the_budget_and_none_when_none_fits():
    long = " ".join(["detail"] * 80)
    section = rn.parse("\n\n".join(["### Fixed", *[f"- **Fix {i}.** {long}" for i in range(5)],
                                      "### Added", *[f"- **New {i}.** {long}" for i in range(5)],
                                      "### Changed", f"- **Changed.** {long}"]))
    sizes = [len(rn.render(section, ORDER, form, LINK)) for form in (1, 2, 3, 4)]
    assert sizes == sorted(sizes, reverse=True)
    assert rn.fitted(section, ORDER, LINK, budget=sizes[0])[1] == 1
    assert rn.fitted(section, ORDER, LINK, budget=sizes[0] - 1)[1] == 2
    assert rn.fitted(section, ORDER, LINK, budget=sizes[3])[1] == 4
    body, form = rn.fitted(section, ORDER, LINK, budget=sizes[3] - 1)
    assert form is None and len(body) == sizes[3]


def test_the_budget_stays_under_githubs_limit():
    assert rn.BUDGET < rn.GITHUB_LIMIT


def test_the_configured_categories_put_breaking_first_and_cover_the_must_read_ones():
    configured = rn.categories()
    assert configured[0] == "Breaking" and set(rn.MUST_READ) <= set(configured)


def test_fragment_categories_count_entries_and_skip_the_readme(tmp_path):
    (tmp_path / "README.md").write_text("### Added\n\n- **not a fragment**\n", encoding="utf-8")
    (tmp_path / "a.md").write_text("<!--\n### Added\n\n- **hidden**\n-->\n### Fixed\n\n- **one**\n\n- **two**\n",
                                   encoding="utf-8")
    (tmp_path / "b.md").write_text("### Breaking\n\n- **gone**\n", encoding="utf-8")
    assert rn.fragment_categories(tmp_path) == {"Fixed": 2, "Breaking": 1}


def _project(tmp_path: Path, fragments: dict[str, str]) -> Path:
    project = tmp_path / "dokimi"
    (project / "changelog.d").mkdir(parents=True)
    shutil.copy(PROJECT / "pyproject.toml", project / "pyproject.toml")
    shutil.copy(PROJECT / "changelog.d" / "fragment_template.md.j2", project / "changelog.d")
    (project / "CHANGELOG.md").write_text("# Changelog\n\n<!-- scriv-insert-here -->\n", encoding="utf-8")
    for name, text in fragments.items():
        (project / "changelog.d" / name).write_text(text, encoding="utf-8")
    (tmp_path / "conda-recipe").mkdir()
    shutil.copy(PROJECT.parent / "conda-recipe" / "meta.yaml", tmp_path / "conda-recipe" / "meta.yaml")
    return project


def _fake_collect(version: str, project: Path) -> None:
    """``scriv collect`` as far as these tests need it: the fragments become a section and are deleted."""
    body = "".join(p.read_text(encoding="utf-8") + "\n" for p in sorted((project / "changelog.d").glob("[0-9]*.md")))
    for path in (project / "changelog.d").glob("[0-9]*.md"):
        path.unlink()
    changelog = project / "CHANGELOG.md"
    marker = "<!-- scriv-insert-here -->\n"
    changelog.write_text(changelog.read_text(encoding="utf-8").replace(
        marker, f"{marker}\n<a id='changelog-{version}'></a>\n## [{version}] — 2026-12-11\n\n{body}"), encoding="utf-8")


def test_prepare_bumps_both_files_collects_and_reports(tmp_path, monkeypatch):
    project = _project(tmp_path, {"20261211_a.md": "### Added\n\n- **New.** Thing.\n",
                                  "20261211_b.md": "### Fixed\n\n- no lead-in here.\n"})
    monkeypatch.setattr(prep, "collect", _fake_collect)
    monkeypatch.setattr(prep.release_notes, "PROJECT", project)
    previous = prep.current_version(project)
    summary, body = prep.prepare(None, "intel/dokimi", project, tmp_path / "conda-recipe" / "meta.yaml")
    assert summary["previous"] == previous and summary["version"] == rn.next_version(previous, {"Added": 1})
    assert prep.current_version(project) == summary["version"]
    assert f"    version: {summary['version']}\n" in (tmp_path / "conda-recipe" / "meta.yaml").read_text(encoding="utf-8")
    assert summary["counts"] == {"Added": 1, "Fixed": 1} and summary["form"] == 1
    assert summary["entries_without_lead_in"] == 1 and summary["problems"] == []
    assert "- **New.** Thing." in body
    assert body.startswith(f"Full list of changes: [v{previous}...v{summary['version']}](https://github.com/intel/dokimi/compare/")


def test_prepare_with_nothing_to_release_changes_nothing(tmp_path, monkeypatch):
    project = _project(tmp_path, {"20261211_a.md": "<!--\n### Added\n\n- **x**\n-->\n"})
    before = (project / "pyproject.toml").read_text(encoding="utf-8")
    with pytest.raises(LookupError, match="nothing to release"):
        prep.prepare(None, "intel/dokimi", project, tmp_path / "conda-recipe" / "meta.yaml")
    assert (project / "pyproject.toml").read_text(encoding="utf-8") == before


def test_set_version_refuses_a_file_without_exactly_one_version_line(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="expected one version line, found 0"):
        prep.set_version("1.0.0", project, tmp_path / "missing.yaml")


def test_prepare_main_exit_codes_and_files(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "prepare", lambda version, repo: ({"version": "9.9.9", "previous": "9.9.8",
                                                                 "bump": "b", "form": 1, "characters": 3,
                                                                 "problems": ["late fragment"]}, "body"))
    notes, summary = tmp_path / "n.md", tmp_path / "s.json"
    assert prep.main(["--notes-out", str(notes), "--summary-out", str(summary)]) == 1
    assert notes.read_text(encoding="utf-8") == "body" and json.loads(summary.read_text())["version"] == "9.9.9"

    def nothing(version, repo):
        raise LookupError("nothing to release")

    monkeypatch.setattr(prep, "prepare", nothing)
    assert prep.main(["--notes-out", str(notes), "--summary-out", str(summary)]) == 3

    def failed(version, repo):
        raise subprocess.CalledProcessError(1, ["scriv"])

    monkeypatch.setattr(prep, "prepare", failed)
    assert prep.main(["--notes-out", str(notes), "--summary-out", str(summary)]) == 2
    with pytest.raises(SystemExit) as caught:
        prep.main(["--version", "1.2", "--notes-out", str(notes), "--summary-out", str(summary)])
    assert caught.value.code == 2


def test_body_command_exits_1_when_no_form_fits(tmp_path, monkeypatch, capsys):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("## [1.2.3] — 2026-12-11\n\n### Changed\n\n- **x** " + "y" * 500 + "\n", encoding="utf-8")
    monkeypatch.setattr(rn, "PROJECT", tmp_path)
    shutil.copy(PROJECT / "pyproject.toml", tmp_path / "pyproject.toml")
    assert rn.main(["body", "1.2.3", "--budget", "100"]) == 1
    assert "Characters per category: Changed" in capsys.readouterr().err
    assert rn.main(["body", "1.2.3"]) == 0
    assert rn.main(["body", "9.9.9"]) == 1


def test_a_blocked_untagged_version_is_folded_into_the_next_release(tmp_path, monkeypatch):
    """main holds 0.3.0, never tagged (a blocked release); the next release PR releases its notes with the new ones."""
    project = _project(tmp_path, {"20261220_new.md": "### Fixed\n\n- **Later fix.** Body.\n"})
    prep.set_version("0.3.0", project, tmp_path / "conda-recipe" / "meta.yaml")
    (project / "CHANGELOG.md").write_text(
        "# Changelog\n\n<!-- scriv-insert-here -->\n\n<a id='changelog-0.3.0'></a>\n## [0.3.0] — 2026-12-16\n\n"
        "### Changed\n\n- **Changed default.** Body.\n\n<a id='changelog-0.2.0'></a>\n## [0.2.0] — 2026-11-11\n\n"
        "### Added\n\n- **Old.** Body.\n", encoding="utf-8")
    monkeypatch.setattr(prep, "collect", _fake_collect)
    monkeypatch.setattr(prep, "released_version", lambda project=None: "0.2.0")
    monkeypatch.setattr(prep.release_notes, "PROJECT", project)
    summary, body = prep.prepare(None, "intel/dokimi", project, tmp_path / "conda-recipe" / "meta.yaml")
    changelog = (project / "CHANGELOG.md").read_text(encoding="utf-8")
    assert summary["previous"] == "0.2.0" and summary["version"] == "0.3.0"
    assert changelog.count("## [0.3.0]") == 1 and changelog.count("## [0.2.0]") == 1
    assert "Changed default." in body and "Later fix." in body and summary["problems"] == []
