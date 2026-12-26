# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for scripts/check_changelog_fragment.py — the changelog-fragment gate."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]
PYPROJECT = PROJECT / "pyproject.toml"
_SCRIPT = PROJECT / "scripts" / "check_changelog_fragment.py"
_spec = importlib.util.spec_from_file_location("check_changelog_fragment", _SCRIPT)
assert _spec and _spec.loader
ccf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ccf)

TEMPLATE = PROJECT / "changelog.d" / "fragment_template.md.j2"
CODE = ("M", "dokimi/dokimi/cli.py")


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("path, needed", [
    ("dokimi/dokimi/cli.py", True),
    ("dokimi/dokimi/products.yaml", True),        # shipped data is user-visible too
    ("dokimi/data/explore_tasks/t.yaml", True),   # read by `explore` from a checkout
    ("dokimi/tests/test_cli.py", False),
    ("dokimi/docs/quickstart.md", False),
    ("dokimi/scripts/ci_local.py", False),
    (".github/workflows/ci.yml", False),
])
def test_which_paths_need_a_fragment(path, needed):
    assert ccf.needs_fragment([("M", path)]) is needed


def test_deleting_a_package_file_needs_a_fragment():
    assert ccf.needs_fragment([("D", "dokimi/dokimi/old.py")])


def test_a_written_fragment_passes(tmp_path):
    rel = "dokimi/changelog.d/20261014_x.md"
    _write(tmp_path, rel, "### Fixed\n\n- **Thing** — now works.\n")
    assert ccf.has_fragment([CODE, ("A", rel)], root=tmp_path)


@pytest.mark.parametrize("rel, status", [
    ("dokimi/changelog.d/20261014_x.md", "D"),     # deleting a fragment adds nothing
    ("dokimi/changelog.d/README.md", "M"),
    ("dokimi/changelog.d/sub/20261014_x.md", "A"),  # scriv does not recurse
    ("dokimi/changelog.d/20261014_x.txt", "A"),
    ("dokimi/CHANGELOG.md", "M"),
])
def test_files_that_are_not_fragments(tmp_path, rel, status):
    _write(tmp_path, rel, "### Fixed\n\n- **Thing** — now works.\n")
    assert not ccf.has_fragment([CODE, (status, rel)], root=tmp_path)


def test_the_unedited_template_has_no_content():
    # Render it the way `scriv create` does, with the categories from pyproject.
    jinja2 = pytest.importorskip("jinja2")
    scriv = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["scriv"]
    config = types.SimpleNamespace(categories=scriv["categories"])
    text = jinja2.Template(TEMPLATE.read_text(encoding="utf-8")).render(config=config)
    assert "### Added" in text
    assert not ccf.has_content(text)


def test_a_bare_category_heading_has_no_content():
    assert not ccf.has_content("### Fixed\n\n<!-- - **x** — y. -->\n")


def test_the_template_example_under_an_uncommented_category_has_no_content():
    example = ("### Added\n\n- **Short bold summary** — the rest of the sentence: what changed,"
               " for whom,\n  and why it matters. Backtick commands, flags and fields, like\n"
               "  `dokimi repo run` or `--tasks-root`.\n\n")
    assert not ccf.has_content(example)
    assert ccf.has_content(example + "- **Real** — entry.\n")


def test_main_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(ccf, "changed_files", lambda base, head: [CODE])
    assert ccf.main(["--base", "b", "--head", "h"]) == 1
    assert "skip-changelog" in capsys.readouterr().err
    assert ccf.main(["--skip-label"]) == 0
    monkeypatch.setattr(ccf, "changed_files", lambda base, head: [("M", "dokimi/docs/a.md")])
    assert ccf.main([]) == 0


# changed_files() runs git; the tests above stub it, so these use a real repository.


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=repo, check=True, capture_output=True,
    )


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _write(tmp_path, "dokimi/dokimi/a.py", "x = 1\n")
    _write(tmp_path, "other.txt", "o\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-qb", "pr")
    monkeypatch.setattr(ccf, "REPO", tmp_path)
    real = ccf.has_fragment
    monkeypatch.setattr(ccf, "has_fragment", lambda changed: real(changed, root=tmp_path))
    return tmp_path


def test_a_file_moved_out_of_the_package_counts_as_a_package_change(repo):
    _git(repo, "mv", "dokimi/dokimi/a.py", "other_a.py")
    _git(repo, "commit", "-qm", "move")
    changed = ccf.changed_files("main", "pr")
    assert ("D", "dokimi/dokimi/a.py") in changed
    assert ccf.needs_fragment(changed)


def test_a_change_that_landed_on_main_after_the_fork_is_not_the_prs(repo):
    _write(repo, "other.txt", "pr\n")
    _git(repo, "commit", "-qam", "pr")
    _git(repo, "checkout", "-q", "main")
    _write(repo, "dokimi/dokimi/a.py", "x = 2\n")
    _git(repo, "commit", "-qam", "main moves on")
    changed = ccf.changed_files("main", "pr")
    assert changed == [("M", "other.txt")]
    assert not ccf.needs_fragment(changed)


def test_a_non_ascii_package_path_is_not_quoted(repo):
    _write(repo, "dokimi/dokimi/café.yaml", "x: 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "accent")
    assert ccf.changed_files("main", "pr") == [("A", "dokimi/dokimi/café.yaml")]


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="a CR or a 0xff byte in a file name")
def test_a_path_with_a_cr_or_a_non_utf8_byte_comes_back_as_its_name(repo):
    for name in (b"a\rb.py", b"r\xff.py"):
        (repo / os.fsdecode(name)).write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "odd names")
    assert ccf.changed_files("main", "pr") == [("A", "a\rb.py"), ("A", os.fsdecode(b"r\xff.py"))]


@pytest.mark.parametrize("edit, needed", [
    ('requires-python = ">=3.12"', True),
    ('dependencies = ["pyyaml>=6", "httpx"]', True),
    ('[project.scripts]\ndokimi = "dokimi.cli:run"', True),
    ('[tool.setuptools.package-data]\ndokimi = ["*.yaml"]', True),
    ('[project.optional-dependencies]\ndev = ["ruff", "scriv"]', False),  # contributors only
    ('[tool.ruff]\nline-length = 120', False),
])
def test_a_pyproject_change_needs_a_fragment_if_it_changes_the_install(repo, edit, needed):
    base = ('[project]\nname = "dokimi"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
            'dependencies = ["pyyaml>=6"]\n')
    _write(repo, "dokimi/pyproject.toml", base)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "pyproject")
    _git(repo, "branch", "-qf", "main")
    key = edit.split(" = ")[0]
    text = "\n".join(line for line in base.splitlines() if not line.startswith(key + " "))
    _write(repo, "dokimi/pyproject.toml", text + "\n" + edit + "\n")
    _git(repo, "commit", "-qam", "edit")
    changed = ccf.changed_files("main", "pr")
    assert changed == [("M", "dokimi/pyproject.toml")]
    assert ccf.needs_fragment(changed, "main", "pr") is needed
    assert not ccf.needs_fragment(changed)   # paths alone never flag pyproject.toml
    assert ccf.main(["--base", "main", "--head", "pr"]) == int(needed)


def test_main_exit_code_against_a_real_repository(repo):
    _write(repo, "dokimi/dokimi/a.py", "x = 3\n")
    _git(repo, "commit", "-qam", "code")
    assert ccf.main(["--base", "main", "--head", "pr"]) == 1
    _write(repo, "dokimi/changelog.d/f.md", "### Fixed\n\n- **x** - y.\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "fragment")
    assert ccf.main(["--base", "main", "--head", "pr"]) == 0


def test_main_exits_2_for_a_base_git_cannot_diff(repo, capsys):
    assert ccf.main(["--base", "no-such-ref", "--head", "pr"]) == 2
    assert capsys.readouterr().err.startswith("cannot diff no-such-ref...pr: ")


_PYPROJECT_0_1 = ('[project]\nname = "dokimi"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
                  'dependencies = ["pyyaml>=6"]\n')


def _release_base(repo: Path) -> None:
    _write(repo, "dokimi/pyproject.toml", _PYPROJECT_0_1)
    _write(repo, "dokimi/CHANGELOG.md", "# Changelog\n")
    _write(repo, "dokimi/changelog.d/a.md", "### Fixed\n\n- **x** - y.\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "pyproject")
    _git(repo, "branch", "-qf", "main")


def test_a_release_pr_that_bumps_the_version_and_collects_the_fragments_needs_none(repo):
    """#587: ``scriv collect`` deletes every fragment, so the version bump adds none."""
    _release_base(repo)
    _write(repo, "dokimi/pyproject.toml", _PYPROJECT_0_1.replace("0.1.0", "0.2.0"))
    _write(repo, "dokimi/CHANGELOG.md", "# Changelog\n\n## [0.2.0]\n\n- **x** - y.\n")
    (repo / "dokimi/changelog.d/a.md").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "release")
    changed = ccf.changed_files("main", "pr")
    assert ("M", "dokimi/pyproject.toml") in changed
    assert not ccf.needs_fragment(changed, "main", "pr")
    assert ccf.main(["--base", "main", "--head", "pr"]) == 0


def test_a_version_bump_with_a_dependency_change_still_needs_a_fragment(repo):
    """#587: only ``version`` is ignored; the rest of ``[project]`` still counts."""
    _release_base(repo)
    _write(repo, "dokimi/pyproject.toml",
           _PYPROJECT_0_1.replace("0.1.0", "0.2.0").replace('"pyyaml>=6"', '"pyyaml>=6", "httpx"'))
    _git(repo, "commit", "-qam", "bump and dependency")
    assert ccf.main(["--base", "main", "--head", "pr"]) == 1


def test_a_version_bump_with_a_package_change_still_needs_a_fragment(repo):
    """#587: the version bump does not excuse a change under ``dokimi/dokimi/``."""
    _release_base(repo)
    _write(repo, "dokimi/pyproject.toml", _PYPROJECT_0_1.replace("0.1.0", "0.2.0"))
    _write(repo, "dokimi/dokimi/a.py", "x = 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "bump and code")
    assert ccf.main(["--base", "main", "--head", "pr"]) == 1


def test_a_pyproject_without_a_version_is_read(repo):
    """#587: dropping ``version`` from the tables must not need the key to exist."""
    _write(repo, "dokimi/pyproject.toml", '[project]\nname = "dokimi"\ndynamic = ["version"]\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "dynamic")
    project, _ = ccf._install_tables("HEAD")
    assert "version" not in project


def test_the_script_finds_its_sibling_git_z_with_pythonsafepath():
    # ci/test.py sets PYTHONSAFEPATH=1, which keeps scripts/ off sys.path.
    result = subprocess.run([sys.executable, str(_SCRIPT), "--help"], capture_output=True, text=True,
                            env={**os.environ, "PYTHONSAFEPATH": "1"}, check=False)
    assert result.returncode == 0, result.stderr


def test_an_entry_without_a_bold_lead_in_fails(repo, capsys):
    """The release notes shorten a long category to each entry's bold lead-in (scripts/release_notes.py)."""
    _write(repo, "dokimi/dokimi/a.py", "x = 4\n")
    _write(repo, "dokimi/changelog.d/f.md", "### Fixed\n\n- **Kept.** Fine.\n\n- plain text, no lead-in.\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "leadless")
    assert ccf.main(["--base", "main", "--head", "pr"]) == 1
    err = capsys.readouterr().err
    assert "bold lead-in" in err and "plain text, no lead-in" in err and "Kept" not in err


def test_leadless_entries_ignore_comments_and_the_template_example(tmp_path):
    rel = "dokimi/changelog.d/20261211_x.md"
    _write(tmp_path, rel, "<!--\n### Added\n\n- not an entry\n-->\n### Changed\n\n- **Lead.** Body\n  continues.\n")
    assert ccf.leadless_entries([CODE, ("A", rel)], root=tmp_path) == []
    _write(tmp_path, rel, "### Changed\n\n- **Short bold summary** — the rest.\n\n- no lead\n")
    assert ccf.leadless_entries([CODE, ("A", rel)], root=tmp_path) == [f"{rel}: - no lead"]


#: #2303: text that shows a ``<!--`` and opens no comment, with the number of entries it adds to the one after it.
_SHOWN = {
    "fence": ("```html\n<!-- an open one\n```", 0),
    "quoted-fence": ("> ```html\n> <!-- an open one\n> ```", 0),
    "list-fence": ("- **Zero.** z.\n\n  ```html\n  <!-- an open one\n  ```", 1),
    "indented": ("    <!-- an open one", 0),
    "code-span": ("Write `<!--` to open one.", 0),
}


@pytest.mark.parametrize("shown, more", _SHOWN.values(), ids=_SHOWN)
def test_a_comment_opener_in_code_hides_no_entry_and_a_real_comment_still_does(tmp_path, shown, more):
    """#2303: each reader of a fragment."""
    import release_notes

    rel = "dokimi/changelog.d/x.md"
    text = f"### Fixed\n\n{shown}\n\n- no lead\n\n<!--\n- hidden\n-->\n"
    _write(tmp_path, rel, text)
    assert release_notes.fragment_categories(tmp_path / "dokimi/changelog.d") == {"Fixed": 1 + more}
    assert ccf.leadless_entries([("A", rel)], root=tmp_path) == [f"{rel}: - no lead"]
    assert ccf.has_content(text)


def test_a_leadless_entry_is_printed_with_the_text_of_its_code_span(tmp_path):
    """#2303: only comments are removed."""
    rel = "dokimi/changelog.d/x.md"
    _write(tmp_path, rel, "### Fixed\n\n- write `<!--` to hide\n\n<!-- note -->\n")
    assert ccf.leadless_entries([("A", rel)], root=tmp_path) == [f"{rel}: - write `<!--` to hide"]


@pytest.mark.parametrize("code", ["```sh\npip install x\n```", "    pip install x"])
def test_an_entry_that_is_only_code_is_content(code):
    """#2303: only comments are removed."""
    assert ccf.has_content(f"### Fixed\n\n{code}\n")


def test_a_comment_in_a_heading_or_in_an_entry_is_removed(tmp_path):
    """#2303: a real comment is removed wherever it is."""
    import release_notes

    rel = "dokimi/changelog.d/x.md"
    _write(tmp_path, rel, "### Added <!-- new -->\n\n- no <!-- c --> lead\n")
    assert release_notes.fragment_categories(tmp_path / "dokimi/changelog.d") == {"Added": 1}
    assert ccf.leadless_entries([("A", rel)], root=tmp_path) == [f"{rel}: - no  lead"]


@pytest.mark.parametrize("line", ["<!-- c --> ```", "<!-- c --> - x", "- <!-- todo -->"],
                         ids=["fence-after-a-comment", "bullet-after-a-comment", "bullet-of-a-comment"])
def test_removing_a_comment_adds_and_hides_no_entry(tmp_path, line):
    """#2303: what follows a comment on its line stays raw HTML."""
    import release_notes

    rel = "dokimi/changelog.d/x.md"
    _write(tmp_path, rel, f"### Fixed\n\n{line}\n\n- no lead\n")
    assert release_notes.fragment_categories(tmp_path / "dokimi/changelog.d") == {"Fixed": 1}
    assert ccf.leadless_entries([("A", rel)], root=tmp_path) == [f"{rel}: - no lead"]


@pytest.mark.parametrize("html", ['<div title="<!--">x</div>', '<script>\nvar s = "<!--";\n</script>'],
                         ids=["attribute", "script"])
def test_an_opener_inside_a_tag_or_a_script_hides_no_entry(tmp_path, html):
    """#2303: such a ``<!--`` opens no comment."""
    import release_notes

    _write(tmp_path, "x.md", f"### Fixed\n\n{html}\n\n- **One.** a.\n\n<!-- note -->\n")
    assert release_notes.fragment_categories(tmp_path) == {"Fixed": 1}


def test_a_fragment_entry_keeps_the_text_after_an_opener_in_an_attribute():
    """#2303: the entry is not cut at such a ``<!--``."""
    import release_notes

    entry = '- **One.**\n  <div title="<!--">\n  x\n  </div>'
    assert release_notes.fragment_entries(f"### Fixed\n\n{entry}\n") == {"Fixed": [entry]}


def test_a_fragment_entry_keeps_the_text_after_a_comment_an_html_block_left_open():
    """#2303: the comment ends at the ``-->``, not at the end of its line."""
    import release_notes

    entry = "- **One.**\n<div>\n<!-- open\n\n<div>--> Visible text"
    assert release_notes.fragment_entries(f"### Fixed\n\n{entry}\n") == {
        "Fixed": ["- **One.**\n<div>\n\n\n Visible text"]}


def test_an_unclosed_comment_block_hides_the_rest_of_the_fragment(tmp_path):
    """#2303: as CommonMark renders it."""
    import release_notes

    _write(tmp_path, "x.md", "### Fixed\n\n- **One.** a.\n\n<!-- open\n\n- **Two.** b.\n")
    assert release_notes.fragment_categories(tmp_path) == {"Fixed": 1}
    assert not ccf.has_content("### Fixed\n\n<!-- open\n\n- **Two.** b.\n")
    assert not ccf.has_content("### Fixed\n\n<!-- a --> <!-- b\n\n- hidden\n\n-->\n")


@pytest.mark.parametrize("html", ["<!-- a --> <!-- b", "<details>\n<!-- start"])
def test_a_comment_an_html_block_leaves_open_hides_up_to_its_end(tmp_path, html):
    """#2303: the rule the changelog is read by."""
    import release_notes

    _write(tmp_path, "x.md", f"### Added\n\n{html}\n\n- hidden\n\n-->\n\n- **Real.** x.\n")
    assert release_notes.fragment_categories(tmp_path) == {"Added": 1}
