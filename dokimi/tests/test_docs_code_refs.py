# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The commands, flags, files and modules the docs name exist.

A doc that tells the reader to run a subcommand that was renamed, pass a flag that was
dropped, or open a file that moved is wrong in a way no reader can repair alone. The CLI
is the source of truth for commands and flags; the tree is the source of truth for paths.
Only code -- fenced blocks and inline code spans -- is checked, so prose that happens to
contain "dokimi" is not mistaken for a command.

Changelog fragments and the module and public top-level function docstrings name commands too (#1295). A
fragment goes into the release notes as written, so a wrong one is fixed in place and never
listed in the baseline; a docstring miss is listed in `docs_code_refs_baseline.txt`, which
only shrinks. A spelling the CLI retired and still answers with its new one resolves there,
since a fragment may record the rename itself.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import functools
import importlib
import importlib.util
import io
import re
import shlex
import sys
from pathlib import Path

import pytest

import dokimi
from dokimi import cli_routes
from dokimi.cli import _repo_scan_compat, build_parser

PROJECT = Path(__file__).resolve().parents[1]
DOCS = [
    *sorted((PROJECT / "docs").glob("*.md")),
    *sorted((PROJECT / "docs" / "user-journeys").glob("*.md")),
    *sorted((PROJECT / "docs" / "start").glob("*.md")),
    *sorted((PROJECT / "docs" / "features").glob("*.md")),
    *sorted((PROJECT / "docs" / "development").glob("*.md")),
    PROJECT / "formal" / "repo_batch" / "README.md",
    # Bundled skills tell an agent which commands to run: a renamed one breaks the skill.
    *sorted((PROJECT / "data" / "skills").rglob("*.md")),
    PROJECT / "README.md",
    PROJECT / "CONTRIBUTING.md",
    PROJECT.parent / "README.md",
    PROJECT.parent / "AGENTS.md",
    PROJECT.parent / "REVIEW.md",
    PROJECT.parent / "VISION.md",
    PROJECT.parent / "CONTRIBUTING.md",
    PROJECT.parent / "ci" / "README.md",
]
DOCS = [d for d in DOCS if d.exists()]

FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.M | re.S)
SPAN = re.compile(r"`([^`\n]+)`")
# `python cli.py ...`, `python -m dokimi ...`, `dokimi ...`
COMMAND = re.compile(
    r"(?:python3?\s+(?:-m\s+dokimi\b|\S*cli\.py)|(?<![\w/.=-])dokimi(?![\w/.-]))"
    r"\s+(.*)"
)
# Repo paths a reader is told to open. tests/ only as test modules: task-content docs
# talk about a task's own tests/ directory, which is not this repo's. The project
# directory and the package are both `dokimi/`, so a project doc's path resolves from
# the project directory; a top-level doc names repository paths and, in the sections
# about working inside the project, project paths, so either root resolves it.
PATH = re.compile(r"^(?:(?:dokimi|benchmarks|scripts|config)/[\w./-]+|tests/test_\w+\.py)$")
MODULE = re.compile(r"^dokimi(?:\.\w+)+$")
# `python -m dokimi.config_check ...`: the module a command runs.
RUN_MODULE = re.compile(r"python3?\s+-m\s+(dokimi(?:\.\w+)+)")
PLACEHOLDER = re.compile(r"[<>\[\]{}…*$]|\.\.\.")


def _code(text: str) -> list[str]:
    """Code lines: fenced blocks (continuations joined) and inline spans."""
    blocks = [re.sub(r"\s*\\\n\s*", " ", b) for b in FENCE.findall(text)]
    prose = FENCE.sub("", text)
    return [line for b in blocks for line in b.splitlines()] + SPAN.findall(prose)


@functools.cache
def _parser() -> argparse.ArgumentParser:
    """One parser for the whole module: building it takes seconds, and checks only read it."""
    return build_parser()


def _subcommands(parser: argparse.ArgumentParser) -> dict:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _flags(parser: argparse.ArgumentParser) -> set[str]:
    return {opt for action in parser._actions for opt in action.option_strings}


def _rewritten(tokens: list[str]) -> list[str] | None:
    """The argv the CLI answers a retired spelling with, or None when it is not retired.

    Raises RetiredFlagError for a retired spelling that has no replacement.
    """
    moved = cli_routes.moved_argv(tokens)
    if moved is not None:
        tokens = moved
    with contextlib.redirect_stderr(io.StringIO()):
        compat = _repo_scan_compat(tokens)
    flags = cli_routes.moved_flags_argv(compat)
    if flags is not None:
        return flags
    return compat if moved is not None or compat != tokens else None


def _flag_problems(token: str, parser: argparse.ArgumentParser, path: list[str]) -> list[str]:
    # `--personas/--topics` names two flags.
    flags = token.split("=", 1)[0].split("/")
    return [f"unknown flag: {' '.join(path)} {f}" for f in flags
            if f.startswith("--") and f not in _flags(parser)]


def _check_command(args: str, retired: bool = False) -> list[str]:
    """Problems of one command line; with ``retired``, a spelling the CLI still answers is read as its replacement."""
    try:
        tokens = shlex.split(re.split(r"\s(?:\||&&|;|#|>)", args)[0])
    except ValueError:
        return []
    if retired:
        try:
            tokens = _rewritten(tokens) or tokens
        except cli_routes.RetiredFlagError:
            return []  # a retired spelling with no replacement: the fragment records the retirement
    parser, path, problems = _parser(), [], []
    for token in tokens:
        if token == "--":  # Remaining words are positional, including forwarded CLI arguments.
            break
        subs = _subcommands(parser)
        if subs and not token.startswith("-"):
            if token in subs:
                parser = subs[token]
                path.append(token)
                continue
            if re.fullmatch(r"[a-z][a-z0-9-]*", token):
                problems.append(f"unknown command: {' '.join([*path, token])}")
            break
        if token.startswith("--") and not PLACEHOLDER.search(token):
            problems += _flag_problems(token, parser, path)
    return problems


def _module_exists(dotted: str) -> bool:
    # The module itself, or an attribute of its parent module (`pkg.mod.func`). Resolved by
    # import: a file-existence test of the parent accepts any name under any package.
    try:
        if importlib.util.find_spec(dotted) is not None:
            return True
    except ImportError:
        pass
    # `dokimi.records.Record.key`: the longest importable prefix, then attributes down the rest.
    parts = dotted.split(".")
    for n in range(len(parts) - 1, 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:n]))
        except ImportError:
            continue
        for name in parts[n:]:
            if not hasattr(obj, name):
                return False
            obj = getattr(obj, name)
        return True
    return False


def _runnable(dotted: str) -> bool:
    try:
        return importlib.util.find_spec(dotted) is not None
    except ImportError:
        return False


def _problems(doc: Path) -> list[str]:
    found = []
    roots = [PROJECT] if PROJECT in doc.parents else [PROJECT.parent, PROJECT]
    text = doc.read_text(encoding="utf-8")
    for code in _code(text):
        # A shell comment is prose: `make test  # runs the dokimi suite`.
        for match in COMMAND.finditer(re.split(r"(?:^|\s)#", code, maxsplit=1)[0]):
            found += _check_command(match.group(1))
        ref = code.strip()
        if PATH.match(ref) and not PLACEHOLDER.search(ref) and not any((r / ref).exists() for r in roots):
            found.append(f"missing path: {ref}")
        if MODULE.match(ref) and not _module_exists(ref):
            found.append(f"missing module: {ref}")
        for run in RUN_MODULE.findall(code):
            if not _runnable(run):
                found.append(f"missing module: {run}")
    found += _bare_problems(FENCE.sub("", text))
    return sorted(set(found))


def _bare_problems(prose: str) -> list[str]:
    """A span like `arms run --arm x` names a command without `dokimi` in front.

    Only a span of two or more words whose first is a command root is read, and only two
    problems count: a retired spelling the CLI answers with a live command (exit 2 for the
    reader who copies it), and an unknown flag. An unknown word after a root is not one: a
    span may quote a message (`questions source invalid`).
    """
    found = []
    for span in SPAN.findall(prose):
        words = re.split(r"\s(?:\||&&|;|#|>)", span)[0].split()
        if (len(words) < 2 or words[0] not in _roots() or COMMAND.match(span) or PLACEHOLDER.search(span)
                or OPERATORS.intersection(words)):
            continue
        try:
            new = _rewritten(shlex.split(" ".join(words)))
        except (cli_routes.RetiredFlagError, ValueError):
            continue
        if new is None:
            found += [p for p in _check_command(span) if p.startswith("unknown flag")]
        elif not any(p.startswith("unknown command") for p in _check_command(shlex.join(new))):
            found.append(f"retired spelling: {span} (now {shlex.join(new)})")
    return found


@pytest.mark.parametrize("doc", DOCS, ids=lambda d: str(d.relative_to(PROJECT.parent)))
def test_doc_code_references_resolve(doc):
    assert _problems(doc) == []


def test_the_checker_sees_commands_flags_and_paths():
    assert _check_command("tasks run --tasks x --harness docker-oracle") == []
    assert _check_command("tasks sprint") == ["unknown command: tasks sprint"]
    assert _check_command("tasks run --no-such-flag") == ["unknown flag: tasks run --no-such-flag"]
    assert _check_command("tasks run --tasks <id> | tee log") == []
    assert _code("x `dokimi/cli.py` y\n```bash\npython cli.py tasks \\\n  run\n```\n") == [
        "python cli.py tasks run", "dokimi/cli.py"]


def test_the_start_pages_are_checked_and_a_misspelled_flag_in_one_fails(tmp_path):
    start = sorted((PROJECT / "docs" / "start").glob("*.md"))
    assert start and set(start) <= set(DOCS)
    page = tmp_path / "start" / "x.md"
    page.parent.mkdir()
    page.write_text("```bash\ndokimi repo scan . --fail-onn fail\n```\n")
    assert _problems(page) == ["unknown flag: repo scan --fail-onn"]


def test_the_checker_resolves_modules():
    assert _module_exists("dokimi.eval.stats.mean_ci")
    assert not _module_exists("dokimi.eval.nope")
    assert not _module_exists("dokimi.config_chek")


def test_the_checker_resolves_python_m_modules(tmp_path):
    doc = tmp_path / "x.md"
    doc.write_text("```bash\npython -m dokimi.config_chek --x\n"
                   "python -m dokimi.nope.deeper\npython -m dokimi.config_check\n```\n")
    assert _problems(doc) == ["missing module: dokimi.config_chek",
                              "missing module: dokimi.nope.deeper"]


def test_a_coverage_flag_naming_the_package_is_not_a_command(tmp_path):
    doc = tmp_path / "x.md"
    doc.write_text("```bash\npytest --cov=dokimi --cov-branch\n```\n")
    assert _problems(doc) == []


def test_paths_resolve_from_the_root_their_doc_is_written_against(tmp_path, monkeypatch):
    # The project directory and the package share a name: `dokimi/docs/x.md` is a repo
    # path in the top-level README and a (missing) package path in a project doc.
    project = tmp_path / "dokimi"
    (project / "docs").mkdir(parents=True)
    (project / "docs" / "x.md").write_text("")
    (project / "dokimi").mkdir()
    (project / "dokimi" / "cli.py").write_text("")
    monkeypatch.setattr(sys.modules[__name__], "PROJECT", project)
    refs = "`dokimi/docs/x.md` `dokimi/cli.py`\n"
    top, inner = tmp_path / "README.md", project / "docs" / "y.md"
    top.write_text(refs)
    inner.write_text(refs)
    assert _problems(top) == []
    assert _problems(inner) == ["missing path: dokimi/docs/x.md"]


# Changelog fragments and docstrings (#1295).
FRAGMENTS = sorted((PROJECT / "changelog.d").glob("*.md"))
SPAN2 = re.compile(r"``([^`\n]+)``|`([^`\n]+)`")
BASELINE = PROJECT / "tests" / "docs_code_refs_baseline.txt"
PACKAGE = Path(dokimi.__file__).resolve().parent


@functools.cache
def _roots() -> frozenset[str]:
    return frozenset(_subcommands(_parser())) | {t.old[0] for t in cli_routes.TOMBSTONES}


# A skill's own `scripts/<dir>/x.sh` is an example in a fragment, not a path of this repository.
SKILL_SCRIPT = re.compile(r"^scripts/[^/]+/")
# The baseline only shrinks: it may hold only rows of this set. Remove a row here when its
# docstring is fixed; adding one is a visible change to this test (#1295).
BASELINE_CEILING = frozenset({
    "dokimi/config.py::<module>\tmissing path: config/products.yaml",
    "dokimi/config_check.py::<module>\tmissing path: config/products.yaml",
    "dokimi/external/bundle_paths.py::<module>\tmissing path: scripts/x.py",
    "dokimi/repos/environment/structure.py::detect_prefix\tmissing path: dokimi/a/b.py",
})


def _literal_blocks(text: str) -> list[str]:
    """Lines of the reStructuredText literal blocks (`Example::` and an indented block) in ``text``."""
    out, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        if lines[i].rstrip().endswith("::"):
            indent = len(lines[i]) - len(lines[i].lstrip())
            i += 1
            while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
                out.append(lines[i])
                i += 1
            continue
        i += 1
    return out


OPERATORS = frozenset("-+*/=<>")


def _is_command(span: str) -> bool:
    words = span.split()
    return bool(COMMAND.match(span) or (words and words[0] in _roots()))


def _candidates(text: str) -> list[str]:
    """Code to check: fenced and literal-block lines (prompts and comments cut) and inline spans.

    A span of flags (`--x`) right after a command span is the command's own flags: they join it.
    After any other span (a path, a word) it stays alone.
    """
    fenced = [re.sub(r"\s*\\\n\s*", " ", b) for b in FENCE.findall(text)]
    prose = FENCE.sub("", text)
    raw = [ln for b in fenced for ln in b.splitlines()] + _literal_blocks(prose)
    lines = [re.split(r"(?:^|\s)#", ln, maxsplit=1)[0].strip().removeprefix("$ ").strip() for ln in raw]
    spans: list[str] = []
    end = -1
    for m in SPAN2.finditer(prose):
        span = m.group(1) or m.group(2)
        if spans and span.startswith("--") and not prose[end:m.start()].strip() and _is_command(spans[-1]):
            spans[-1] += " " + span
        else:
            spans.append(span)
        end = m.end()
    return [c for c in [*lines, *spans] if c and c == c.strip()]


def _text_problems(text: str, paths: bool = False, modules: bool = False) -> list[str]:
    """Problems of the commands, flags and (with ``paths``) repository paths in the code of ``text``.

    With ``modules`` the modules it names must exist: a docstring describes the tree as it is,
    while a fragment may record a module that was removed or moved.
    """
    found = []
    roots = _roots()
    for span in _candidates(text):
        # `dokimi x y --flag`, or a bare `x y --flag` whose first word is a command root.
        for cmd in COMMAND.finditer(span):
            found += _check_command(cmd.group(1), retired=True)
        # A lone operator in a span is arithmetic (`context - baseline`), not a command line;
        # a redirection or pipe after the command is not an operator of the command itself.
        words = re.split(r"\s(?:\||&&|;|#|>)", span)[0].split()
        if words and words[0] in roots and not COMMAND.match(span) and not OPERATORS.intersection(words):
            found += _check_command(span, retired=True)
        if paths and (PATH.match(span) and not PLACEHOLDER.search(span) and not SKILL_SCRIPT.match(span)
                      and not any((r / span).exists() for r in (PROJECT.parent, PROJECT))):
            found.append(f"missing path: {span}")
        if modules and MODULE.match(span) and not _module_exists(span):
            found.append(f"missing module: {span}")
        if modules:
            found += [f"missing module: {run}" for run in RUN_MODULE.findall(span) if not _runnable(run)]
    return sorted(set(found))


def _docstring_problems(package: Path = PACKAGE) -> dict[str, list[str]]:
    """``dokimi/<module path>.py::<function>`` -> problems, for module and public function docstrings.

    The label comes from the module's path inside the package, so a source tree and an
    installed copy under site-packages give the same rows. Private modules count: their
    docstrings describe the commands as much as the public ones do.
    """
    out: dict[str, list[str]] = {}
    for path in sorted(package.rglob("*.py")):
        rel = path.relative_to(package)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        nodes = [("<module>", tree), *((n.name, n) for n in tree.body
                                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                                       and not n.name.startswith("_"))]
        for name, node in nodes:
            doc = ast.get_docstring(node)
            if doc and (problems := _text_problems(doc, paths=True, modules=True)):
                out[f"dokimi/{rel.as_posix()}::{name}"] = problems
    return out


def _baseline() -> set[str]:
    rows = BASELINE.read_text(encoding="utf-8").splitlines() if BASELINE.exists() else []
    return {r for r in rows if r.strip() and not r.startswith("#")}


@pytest.mark.parametrize("fragment", FRAGMENTS, ids=lambda f: f.name)
def test_changelog_fragment_references_resolve(fragment):
    """#1295: a fragment is fixed in place, never baselined: the release deletes it."""
    assert _text_problems(fragment.read_text(encoding="utf-8"), paths=True) == []


def test_docstring_references_resolve_or_are_in_the_baseline():
    """#1295: a miss is listed in the baseline, and a row that no longer misses is removed."""
    found = {f"{label}\t{p}" for label, ps in _docstring_problems().items() for p in ps}
    baseline = _baseline()
    assert sorted(found - baseline) == []
    assert sorted(baseline - found) == [], "remove the rows that no longer miss"


def test_the_baseline_names_no_fragment():
    """#1295: the baseline file exists, and no row of it names a changelog fragment."""
    assert BASELINE.exists()
    assert not [r for r in _baseline() if "changelog.d" in r]


def test_the_checker_resolves_retired_spellings_in_fragment_text():
    """#1295: a fragment may record a rename; a name the CLI never had is wrong."""
    assert _text_problems("`dokimi orchestrate` ends") == ["unknown command: orchestrate"]
    assert _text_problems("`arms matrix` and `benchmark check`") == [
        "unknown command: arms matrix", "unknown command: benchmark check"]
    assert _text_problems("`tasks list` moved to `eval tasks list`") == []
    assert _text_problems("`repo scan --fail-on-fail` still gates") == []
    assert _text_problems("`skill routing --all-vs-all` and `skill routing`") == [
        "unknown flag: skill routing --all-vs-all"]
    assert _text_problems("`tasks generate`") == ["unknown command: tasks generate"]
    assert _text_problems("`dokimi evaluate --no-such`") == ["unknown flag: evaluate --no-such"]


def test_fragment_text_edges():
    """#1295: empty text, padded and one-word spans, and a missing path in fragment text."""
    assert _text_problems("") == []
    assert _text_problems("` runs the `, `data`, `x --flag`") == []
    assert _text_problems("see `dokimi/cli.py` and `dokimi/nope.py`", paths=True) == ["missing path: dokimi/nope.py"]
    assert _text_problems("see `dokimi/nope.py`") == []
    assert _text_problems("`scripts/alpha/run.sh`", paths=True) == []
    # Docs keep the strict check: a retired spelling is still wrong there.
    assert _check_command("tasks list") == ["unknown command: tasks list"]
    assert _check_command("tasks list", retired=True) == []
    assert _check_command("tasks generate", retired=True) == ["unknown command: tasks generate"]


def test_fenced_blocks_in_a_fragment_are_checked():
    """#1295: a shell example in a fragment names real commands and flags."""
    text = "x\n```bash\n$ dokimi evaluate --no-such  # a comment\nbenchmark check \\\n  --x\n```\n"
    assert _text_problems(text) == ["unknown command: benchmark check", "unknown flag: evaluate --no-such"]
    assert _text_problems("```bash\ndokimi evaluate\n```\n") == []


def test_a_scripts_path_is_checked_unless_it_is_a_skills_own():
    """#1295: `scripts/x.py` is a repository path; `scripts/alpha/run.sh` is a skill's example."""
    assert _text_problems("`scripts/nonexistent_1295.py`", paths=True) == ["missing path: scripts/nonexistent_1295.py"]
    assert _text_problems("`scripts/alpha/run.sh`", paths=True) == []


def test_docstrings_of_private_modules_and_their_paths_are_checked(tmp_path):
    """#1295: a module docstring is checked whatever the module's name, for commands and for paths."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "_probe.py").write_text('"""Run ``catalog granularity``."""\n')
    (tmp_path / "sub" / "m.py").write_text('"""See ``dokimi/nonexistent_1295.py``."""\n'
                                           'def run():\n    """Run `dokimi evaluate --no-such`."""\n'
                                           'def _hidden():\n    """Run `dokimi nope`."""\n')
    assert _docstring_problems(tmp_path) == {
        "dokimi/_probe.py::<module>": ["unknown command: catalog granularity"],
        "dokimi/sub/m.py::<module>": ["missing path: dokimi/nonexistent_1295.py"],
        "dokimi/sub/m.py::run": ["unknown flag: evaluate --no-such"],
    }


def test_the_baseline_cannot_grow():
    """#1295: a row swapped for a new miss would pass the equality check, so the rows are a subset of a fixed set."""
    assert _baseline() <= BASELINE_CEILING


def test_flags_in_a_span_after_their_command_span_are_checked():
    """#1295: `dokimi evaluate` `--x` is the flag of that command, as `dokimi evaluate --x` is."""
    assert _text_problems("`dokimi evaluate` `--nonexistent-1295`") == ["unknown flag: evaluate --nonexistent-1295"]
    assert _text_problems("`dokimi evaluate`, then `--nonexistent-1295`") == []
    assert _text_problems("`dokimi evaluate` `--help`") == []


def test_a_retired_command_does_not_excuse_an_invented_flag():
    """#1295: `tasks list` resolves to `eval tasks list`; its flags are checked against that."""
    assert _text_problems("`tasks list --nonexistent-1295`") == ["unknown flag: eval tasks list --nonexistent-1295"]
    assert _text_problems("`tasks list`") == []


def test_literal_blocks_in_a_docstring_are_checked(tmp_path):
    """#1295: a command in an `Example::` block of a docstring names a real command."""
    (tmp_path / "probe.py").write_text('"""Example::\n\n    dokimi catalog granularity\n\nDone.\n"""\n')
    assert _docstring_problems(tmp_path) == {"dokimi/probe.py::<module>": ["unknown command: catalog granularity"]}


def test_an_invented_flag_on_a_retired_group_is_reported():
    """#1295: `eval score` moved to `eval score pointwise`; a flag is checked against the new one."""
    assert _text_problems("`eval score --nonexistent-1295`") == ["unknown flag: eval score pointwise --nonexistent-1295"]


def test_an_unknown_command_is_not_excused_by_a_moved_flag():
    """#1295: `--output-dir` moved under many commands, but `tasks sprint` is still no command."""
    assert _text_problems("`tasks sprint`") == ["unknown command: tasks sprint"]
    assert _text_problems("`tasks sprint --output-dir x`") == ["unknown command: tasks sprint"]


def test_a_retired_spelling_without_a_replacement_is_not_a_crash():
    """#1295: `novelty routing --all-vs-all` has no replacement; the checker takes it as recorded."""
    assert _text_problems("`novelty routing --all-vs-all`") == []


def test_a_flag_span_after_a_path_span_does_not_hide_the_path():
    """#1295: only a command span takes the flag span after it."""
    assert _text_problems("`dokimi/nope_1295.py` `--x`", paths=True) == ["missing path: dokimi/nope_1295.py"]


def test_modules_in_docstrings_are_checked_and_a_fragment_may_record_a_removed_one():
    """#1295: a docstring names the modules of the tree; a fragment may name one that was removed."""
    assert _text_problems("`python -m dokimi.nope_1295`", paths=True, modules=True) == ["missing module: dokimi.nope_1295"]
    assert _text_problems("`dokimi.nope_1295`", paths=True, modules=True) == ["missing module: dokimi.nope_1295"]
    assert _text_problems("`python -m dokimi.config_check`", paths=True, modules=True) == []
    assert _text_problems("`dokimi.nope_1295`", paths=True) == []


def test_a_flag_pair_and_arithmetic_in_a_span_are_not_misread():
    """#1295: `--a/--b` names two flags; `context - baseline` is arithmetic, not `context`."""
    assert _text_problems("`eval questions generate --personas/--topics`") == []
    assert _text_problems("`eval questions generate --personas/--nonexistent-1295`") == [
        "unknown flag: eval questions generate --nonexistent-1295"]
    assert _text_problems("(`context - baseline`)") == []
    assert _text_problems("`repo scan . --nonexistent-1295 > report.json`") == [
        "unknown flag: repo scan --nonexistent-1295"]
    assert _module_exists("dokimi.records.Record.key")
    assert not _module_exists("dokimi.records.Record.nope_1295")


def test_a_path_argument_does_not_hide_an_invented_flag():
    """#1295: `.` is an argument, not arithmetic: `repo scan . --nonexistent-1295` is checked."""
    assert _text_problems("`repo scan . --nonexistent-1295`") == ["unknown flag: repo scan --nonexistent-1295"]
    assert _text_problems("`repo scan .`") == []


def test_a_bare_command_span_in_a_doc_is_checked_for_retired_spellings_and_flags(tmp_path):
    """A doc names `content novelty items` without `dokimi`; a retired spelling there exits 2 for the reader."""
    assert _bare_problems("`novelty items`") == ["retired spelling: novelty items (now content novelty items)"]
    assert _bare_problems("`arms run --arms a,b`") == ["retired spelling: arms run --arms a,b (now arms run --arm a,b)"]
    assert _bare_problems("`arms run --nonexistent-1295`") == ["unknown flag: arms run --nonexistent-1295"]
    # a live command, one word, and a quoted message after a root are not reported
    assert _bare_problems("`content novelty items` `novelty` `questions source invalid`") == []
    page = tmp_path / "x.md"
    page.write_text("Run `catalog trigger-set` first.\n")
    assert _problems(page) == ["retired spelling: catalog trigger-set (now eval triggers generate)"]
