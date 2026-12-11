# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Token-free checks for risky shell commands in a skill and its bundled text files.

Nothing is run and nothing is sent: these are regular expressions over the text. Three codes,
each a ``warn`` in :mod:`dokimi.external.validate`:

- ``pipe-to-shell``: ``curl`` or ``wget`` piped into a shell or an interpreter (``| sh``,
  ``| sudo bash``, ``| python3``), which runs a download without a look at it. ``curl | sh`` or
  ``curl -fsSL | sh`` with no operand names no download, so it is not a command.
- ``permission-bypass-flag``: ``--dangerously-skip-permissions``, ``--yolo`` or
  ``bypassPermissions``, which switch off a coding agent's permission prompts.
- ``install-unpinned``: a ``pip``, ``npm``, ``pnpm`` or ``npx`` install that names a package with no
  version. One finding per skill, with the count of distinct ``<manager> <name>`` pairs: the same install
  shown twice is one, and a command inside the quoted text of an ``echo`` or ``printf`` is not an install, nor is a
  code span that ``do not``, ``don't``, ``never`` or ``avoid`` governs directly, nor the words after an unquoted ``, ``.
  A requirements file, a local path, a URL and a ``git+`` source are not named packages, so they are not counted.
  A bare ``npx`` of a bin the skill declares, or of the skill's own package when it declares a bin, is exempt
  when the example assumes the skill's directory. Explicit package selections and version tags are still checked.

Where each check reads: ``pipe-to-shell`` and ``permission-bypass-flag`` read every line of the
text, since their tokens are distinctive. Installs are read from code only: the fenced blocks and
code spans of a prose file (Markdown, .mdx, .txt, .rst, .adoc), and the whole of any other text file
(a script, say). So "pip install to get started" in a sentence is not an install. A JSON file is read as its
strings, each ending where a sentence does, so a sentence after an install is not a list of packages. ``npx tsc``
is not counted in a file that installs ``typescript``, which provides ``tsc``. A skill at the
root of a scanned checkout reads its own ``SKILL.md`` only, since its bundled files are the rest of that
checkout.

The text is read in each of its :func:`dokimi.external.lookalikes.readings`, so a Cyrillic, Greek or fullwidth
look-alike letter does not hide a command.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import shlex
from pathlib import Path
from typing import Iterator

from dokimi.code_spans import CodeSpan
from dokimi.skills.loader import VENDORED_DIR_NAMES

from .command_dirs import cwd_at, cwds, install_dir, installs_here, join_dir, npx_provided
from .command_words import _tokens, _words
from .command_shell import BLOCK_END, PIPE_TO, SHELL_SCRIPT, SPAN_END, ShellScan, directory_changes, without_printed
from .command_json import json_command_text
from .lookalikes import readings
from .skill_folder import holds_skill_md
from .skill_markdown import code_spans
from .unlisted import recorder

BUNDLED_MAX_BYTES = 256 * 1024
BUNDLED_MAX_FILES = 200
EXAMPLES_SHOWN = 3
# Prose files: their installs are read from code (fences and spans), as in Markdown.
PROSE_SUFFIXES = (".md", ".markdown", ".mdx", ".txt", ".rst", ".adoc")

# A word that runs what it reads (exec, eval, a shell, a child process, ``code.interact()``); a word that ends a string
# literal ("eval") is data. A command substitution (``$(``, a backtick) hands the program to the shell.
_EXEC = (r"(?:(?<!\w)(?:exec|eval|system|popen|spawn|subprocess|child_process|__import__|Function|runpy"
         r"|instance_eval|instance_exec|class_eval|module_eval|qx|(?:interact|runsource|runcode)(?!\w))(?!\w*['\"])|\$\(|`)")
# The inline program after ``-c``/``-e``: one quoted string (it may span lines; a double-quoted one holds ``\"``) or one
# word, none of it running anything, and ended there: a quoted segment glued to it is part of the program.
_CLEAN_PROGRAM = (
    rf"(?:'(?:(?!{_EXEC})[^'])*'|\"(?:\\[\s\S]|(?!{_EXEC})[^\"\\])*\"|(?:(?!{_EXEC})[^\s;&|'\"])+)(?![^\s;&|])"
)
def _only_flags(takes_file: str) -> str:
    """A run of flags up to the pipe; a word with ``takes_file`` followed by more characters is no mere flag."""
    return (r"(?:(?:[ \t]|\\\r?\n)+-(?!(?!-)\w*[" + takes_file + r"][\w-])[\w-]+)*(?:[ \t]|\\\r?\n)*\|(?!\|)")


# ``curl -fsSL | sh`` (only flags) names no download, unless xargs/parallel appends one from stdin; curl's ``-K`` and
# wget's ``-i`` with more characters (``-K-``, ``-Kconfig``, ``-iurls``) take a file or stdin. curl's ``-i`` does not.
PIPE_TO_SHELL = re.compile(
    r"\b(?:(?:xargs|parallel)\b[^\n;&|]{0,200}?\b(?:curl|wget)\b|curl\b(?!" + _only_flags("K") + r")|wget\b(?!" + _only_flags("i") + r"))(?:[^\n;&|\\'\"]|'[^'\n]*'|\"[^\"\n]*\"|\\\r?\n|\\[^\n]|\|(?!\|)){0,500}?"
    + PIPE_TO + r"(?:"
    # An inline program (`python -c`, `node -e`, `ruby -e`) or `python -m json.tool` takes the download as data,
    # unless the program execs or evals it; a shell's `-e` and Ruby's `-E` (an encoding) are not inline programs.
    r"(?:(?:ba|z|da|k)?sh|fish)\b"
    rf"|python(?:3(?:\.\d+)?)?(?![\w.])(?!(?:[ \t]+-I)?[ \t]+-c(?![\w-])[ \t]+{_CLEAN_PROGRAM})(?![ \t]+-m[ \t]+json\.tool(?![\w.-]))"
    rf"|node\b(?![ \t]+-[ep](?![\w-])[ \t]+{_CLEAN_PROGRAM})"
    rf"|perl\b(?![ \t]+-[eE](?![\w-])[ \t]+{_CLEAN_PROGRAM})"
    rf"|ruby\b(?![ \t]+-e(?![\w-])[ \t]+{_CLEAN_PROGRAM})"
    r")"
)
PERMISSION_BYPASS = re.compile(
    r"(?<![\w-])--dangerously-skip-permissions(?![\w-])|(?<![\w-])--yolo(?![\w-])|\bbypassPermissions\b"
)
# the rest of the command, bounded like PIPE_TO_SHELL; a quoted string is taken whole, so a ``;`` in a quoted
# requirement marker (``'flask; python_version >= "3.10"'``) does not end the install
WORDS = r"((?:'[^'\n]*'|\"[^\"\n]*\"|[^\n;&|`#\\]|\\\r?\n|\\[^\n]){0,1000})"
# blanks, with a backslash line break allowed beside them (#1303); a break alone joins the words (``pip\``/``install``
# is ``pipinstall``), so one blank is needed
_SEP = r"(?:\\\r?\n)*[ \t]+(?:\\\r?\n[ \t]*)*"
PIP = re.compile(
    rf"(?<![\w.-])(?:python3?(?:\.\d+)?{_SEP}-m{_SEP}pip|uv{_SEP}pip|pip3?(?:\.\d+)?){_SEP}install\b" + WORDS)
NPX = re.compile(r"(?<![\w.-])npx\b" + WORDS)
PIP_NAME = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?(.*)")
PIP_VERSION = re.compile(r"\s*(?:===|==|>=|<=|~=|!=|<|>|@)")
NPM_NAME = re.compile(r"(@[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*|[A-Za-z0-9][\w.-]*)(?:@(.*))?")
NPM_RANGE = re.compile(r"[\^~<>=]*v?\d")  # a version or a range; a tag such as latest is not one
# options whose next word is their value, not a package
PIP_VALUE_OPTIONS = frozenset({
    "-r", "--requirement", "-c", "--constraint", "-t", "--target", "-i", "--index-url", "--extra-index-url",
    "-f", "--find-links", "--prefix", "--root", "--cache-dir", "--src", "-e", "--editable", "--timeout",
    "--retries", "--python-version", "--platform", "--implementation", "--abi", "--progress-bar", "--log",
    "--proxy", "--trusted-host", "--upgrade-strategy", "--config-settings", "-C", "--global-option",
    "--install-option"})
NPM_VALUE_OPTIONS = frozenset({
    "--prefix", "--registry", "--cache", "--userconfig", "--workspace", "-w", "--tag", "--loglevel",
    "--omit", "--include", "--only", "--before", "--scope", "--save-prefix", "--otp", "--proxy", "--fetch-timeout"})
# npx takes npm's config options, so its value options are npm's, plus its own --call; --package and -p are not
# here, since their value is a selection
NPX_VALUE_OPTIONS = NPM_VALUE_OPTIONS | frozenset({"-c", "--call"})
_NPX_PROJECT_OPTIONS = frozenset({"--prefix", "--workspace", "-w"})
_NPX_WORKSPACE_ALIASES = frozenset({"-ws", "--ws"})
_NPX_WORKSPACE_FLAGS = _NPX_WORKSPACE_ALIASES | {"--workspaces", "--no-workspaces"}
# pnpm's value options: npm's, less ``-w``/``--workspace`` (flags in pnpm), plus a workspace filter, a directory, the
# store and a catalog name
PNPM_VALUE_OPTIONS = (NPM_VALUE_OPTIONS - {"-w", "--workspace"}) | frozenset(
    {"--filter", "-F", "--dir", "-C", "--store-dir", "--save-catalog-name", "--reporter", "--modules-dir",
     "--virtual-store-dir", "--lockfile-dir", "--global-dir"})
# options before the subcommand: a value option takes the next word (quoted or not); any other flag stands alone,
# with an attached quoted value; the lookahead keeps the two parses apart, so a run of them cannot backtrack
def _option(value_options: frozenset[str]) -> str:
    alt = "|".join(re.escape(o) for o in sorted(value_options, key=len, reverse=True))
    return (
        r"[ \t]+(?:(?:" + alt + r")[ \t]+(?:'[^'\n]*'|\"[^\"\n]*\"|[^\s;&|'\"][^\s;&|]*)"
        r"|(?!(?:" + alt + r")(?:\s|$))-(?:[^\s;&|'\"]|'[^'\n]*'|\"[^\"\n]*\")*)"
    )


def _pnpm_options(value_options: frozenset[str]) -> str:
    return "(?:" + _option(value_options) + ")*"


# ``npm`` with options before the subcommand (``npm --no-audit install``)
NPM = re.compile(
    r"(?<![\w.-])npm" + _pnpm_options(NPM_VALUE_OPTIONS) + _SEP + r"(?:install|i|add)\b" + WORDS)
_REMOVE = _SEP + r"(?:uninstall|remove|rm|un|r)\b"
NPM_REMOVE = re.compile(r"(?<![\w.-])npm" + _pnpm_options(NPM_VALUE_OPTIONS) + _REMOVE + WORDS)
PNPM_REMOVE = re.compile(r"(?<![\w.-])pnpm" + _pnpm_options(PNPM_VALUE_OPTIONS) + _REMOVE + WORDS)
PNPM = re.compile(r"(?<![\w.-])pnpm" + _pnpm_options(PNPM_VALUE_OPTIONS) + _SEP + r"(?:install|i|add)\b" + WORDS)
# ``pnpm dlx`` and ``pnpx`` run a package as ``npx`` does; ``--package`` before ``dlx`` is a selection (group 1)
PNPM_DLX = re.compile(
    r"(?<![\w.-])(?:pnpm(" + _pnpm_options(PNPM_VALUE_OPTIONS | {"--package", "-p"}) + r")" + _SEP + r"dlx|pnpx)\b" + WORDS)


class _OptionScan:
    """``pattern.finditer`` in time linear in the text, with the same matches.

    ``pattern`` reads the options after its keyword to the end of their run before the subcommand fails to match,
    and ``finditer`` starts again at each later keyword: quadratic on a line of repeated options (#1841). A start
    that fails leaves the position after each option it read dead: a run that reaches one fails there too, since
    the subcommand cannot follow an option. A start inside a quoted value reads other options and is run on its own.
    """

    def __init__(self, pattern: re.Pattern[str], start: str, value_options: frozenset[str]) -> None:
        self.pattern = pattern
        self.start = re.compile(start)  # the keyword; its group ``run`` is the one followed by options
        self.option = re.compile(_option(value_options))

    def finditer(self, code: str) -> Iterator[re.Match[str]]:
        dead: set[int] = set()
        at = 0
        while (keyword := self.start.search(code, at)) is not None:
            at = end = keyword.end()
            seen = [end]
            # mutation-ok[drop-clause]: a ``pnpx`` that fails the rule is followed by a word character, so it reads no option; one that matches ignores what was read
            while keyword.group("run") and end not in dead and (option := self.option.match(code, end)):
                end = option.end()
                seen.append(end)
            if keyword.group("run") and end in dead:
                # mutation-ok[delete-statement]: positions this run read lead to a dead one; leaving them unmarked only makes a later start read on to it, with the same matches
                dead.update(seen)
            elif (found := self.pattern.match(code, keyword.start())) is not None:
                yield found
                at = found.end()
            else:
                dead.update(seen)


_NPM_START, _PNPM_START = r"(?<![\w.-])(?P<run>npm)", r"(?<![\w.-])(?P<run>pnpm)"
_NPM_SCAN = _OptionScan(NPM, _NPM_START, NPM_VALUE_OPTIONS)
_NPM_REMOVE_SCAN = _OptionScan(NPM_REMOVE, _NPM_START, NPM_VALUE_OPTIONS)
_PNPM_SCAN = _OptionScan(PNPM, _PNPM_START, PNPM_VALUE_OPTIONS)
_PNPM_REMOVE_SCAN = _OptionScan(PNPM_REMOVE, _PNPM_START, PNPM_VALUE_OPTIONS)
_PNPM_DLX_SCAN = _OptionScan(
    PNPM_DLX, r"(?<![\w.-])(?:(?P<run>pnpm)|pnpx)", PNPM_VALUE_OPTIONS | {"--package", "-p"})


# A program ``npx`` runs that an install in the same file provides: ``tsc`` is the ``typescript`` package's, so
# ``pkg@1.2.3`` applied to ``tsc`` would name another package.
BIN_PROVIDERS = {"tsc": "typescript", "tsserver": "typescript"}
NON_PACKAGE_SUFFIXES = (".txt", ".whl", ".gz", ".zip", ".tgz", ".tar", ".cfg", ".toml", ".lock")
# A prohibition governs a span directly: the negation, at most one verb, then the span (more spans after ``or``/``and``/a comma).
# ``Do not `x` `` hides it; ``Never use sudo with `x` `` does not. Read on text without emphasis marks (#1330).
PROHIBITED = re.compile(
    r"\b(?:do not|don['\u2019]t|never|(?<!\bto )(?<!\bnot )(?<!\bnever )(?<!n't )(?<!n\u2019t )avoid)\b"
    # ``to avoid X, run `y` `` is a purpose; ``do not avoid `x` `` asks for it
    # ``do not forget to run `...` `` asks for the command: a negated verb of omission is no prohibition
    r"(?! (?:forget|fail|hesitate|neglect|omit|skip|miss)\b)"
    r"(?: (?:run|use|install|execute|type|call)(?: (?:bare|interactive)){0,2})?"
    r"(?: ?(?P<tick>`+)(?:(?!(?P=tick)).)+?(?P=tick)(?!`)(?: ?,)?"
    # ``, and run `y` `` starts a clause of its own (``Never use `x`, and run `y` instead``): the verb is not negated
    r"(?: (?:or|nor)(?: (?:run|use|install|execute|type|call))?| and)?)* ?$",
    re.I,
)
NEGATION = re.compile(  # a negation that only adverbs separate from the ``avoid`` after it
    r"\b(?:do not|don['\u2019]t|never)(?: (?:ever|always|just|even|please|[a-z]+ly))* $", re.I)
LIST_ITEM = re.compile(r"\n[ \t]*(?:[-*+]|\d+[.)]|#+)[ \t]+")  # a list item or heading starts a new instruction
FENCE_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _lines_of(text: str, matches: Iterator[re.Match]) -> list[int]:
    newlines = [m.start() for m in re.finditer("\n", text)]  # one scan, then a bisect per match (linear, not quadratic)
    return sorted({bisect.bisect_left(newlines, m.start()) + 1 for m in matches})


_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def _prohibited(before: str) -> bool:
    """Whether the paragraph text before a code span prohibits it (see ``PROHIBITED``)."""
    before = LIST_ITEM.split(before)[-1]
    before = re.sub(r"(?m)^[ \t]*>+", "", before)  # a block quote's marker
    text = re.sub(r"\s+", " ", re.sub(r"[*_~]+", "", before))
    found = PROHIBITED.search(text)
    if found is None:
        return False
    # ``Do not ever avoid `x` `` asks for ``x``: an ``avoid`` that a negation governs through adverbs prohibits nothing
    if found.group().lower().startswith("avoid") and NEGATION.search(text[:found.start()]):
        return False
    return True


def _unprohibited_spans(para: str) -> Iterator[CodeSpan]:
    """The code spans of one paragraph that no prohibition governs, reading each stretch of text once."""
    end = 0
    carried = ""  # a prohibition that reached the previous span stands before this one as ``never `x` ``
    for m in code_spans(para):
        if _prohibited(carried + para[end:m.start()]):
            carried = "never `x`"
        else:
            carried = ""
            yield m
        end = m.end()


def _code_text(text: str, markdown: bool) -> str:
    """The text an install is read from: all of it, or for Markdown its fenced blocks and code spans."""
    if not markdown:
        return text
    code: list[str] = []
    prose: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        if fence is None:
            opened = FENCE_OPEN.match(line)
            # CommonMark: a backtick fence's info string has no backtick, so ```pip install x``` is a code span
            if opened and not (opened.group(1)[0] == "`" and "`" in line[opened.end():]):
                fence = opened.group(1)
                prose.append("")
            else:
                prose.append(line)
            continue
        stripped = line.strip()
        if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
            fence = None
            code.append(BLOCK_END)
        else:
            code.append(line)
    # a code span does not run across a paragraph break
    paragraphs = re.split(r"\n[ \t]*\n", "\n".join(prose))
    code.append(BLOCK_END)
    for para in paragraphs:
        end = 0
        for span in _unprohibited_spans(para):
            if _SENTENCE_END.search(para[end:span.start()]):
                code.append(BLOCK_END)
            code.extend((span.group(2), SPAN_END))
            end = span.end()
        code.append(BLOCK_END)
    return "\n".join(code)


def _label(name: str, was: str, lower: bool = False) -> str:
    """The package ``name`` found at the start of a folded word, as its word ``was`` written: a name written with a
    look-alike character is its own package, and an ASCII name is not changed by what follows it."""
    spelled = was[:len(name)]
    if not spelled.isascii():
        return spelled.lower() if lower else spelled  # pip lowercases a name, whichever dash it is spelled with
    return name.lower() if lower else name


def _unpinned_pip(rest: str, raw: str | None = None) -> list[str]:
    names = []
    for word, was in _words(rest, PIP_VALUE_OPTIONS, raw):
        word = word.rstrip('\'")')
        requirement = word.split(";", 1)[0].rstrip()  # an environment marker (``; os_name != "x.cfg"``) names no file
        if not word or word[0] in "-./~$<{[" or any(c in requirement for c in "/:"):
            continue  # a flag, a path, a URL or a git+ source
        if requirement.lower().endswith(NON_PACKAGE_SUFFIXES) or word.lower().startswith(("git+", "hg+", "svn+", "bzr+")):
            continue  # a local archive in a quoted example, a requirements file or a VCS source
        match = PIP_NAME.fullmatch(word)
        if match and not match.group(3).startswith("=") and not PIP_VERSION.match(match.group(3)):
            names.append(_label(match.group(1), was, lower=True))
    return names


def _npm_pinned(spec: str | None) -> bool:
    """Whether an npm version spec pins a version. An alias (``npm:<name>@<version>``) pins its target's version.
    A URL, git, ``github:``, ``file:`` or ``link:`` source, a path, or a GitHub shorthand (``user/repo``) is not a
    registry version: it is not counted, so it is treated as pinned. A registry version has neither ``:`` nor ``/``."""
    if spec is not None and spec.startswith("npm:"):
        target = spec[len("npm:"):]
        at = target.rfind("@")  # the last @: a scoped target's @scope is not its version
        spec = target[at + 1:] if at > 0 else None
    if spec is not None and (":" in spec or "/" in spec):
        return True
    return spec is not None and NPM_RANGE.match(spec) is not None


def _unpinned_npm(rest: str, value_options: frozenset[str] = NPM_VALUE_OPTIONS, raw: str | None = None) -> list[str]:
    names = []
    for word, was in _words(rest, value_options, raw):
        word = word.rstrip("\"')")
        match = NPM_NAME.fullmatch(word) if word and not word.startswith("-") else None
        if not match or word.lower().endswith(NON_PACKAGE_SUFFIXES):
            continue  # a flag, a path, a URL or a tarball
        if not _npm_pinned(match.group(2)):
            names.append(_label(match.group(1), was))
    return names


def _workspace_flags(words: list[str], i: int) -> tuple[bool, str, int]:
    """Return workspace selection, any positional value, and the next word index."""
    option, attached, value = words[i].partition("=")
    if option in _NPX_WORKSPACE_ALIASES:
        return True, value, i + 1  # npx expands a shorthand's attached value as a separate word
    negative = option == "--no-workspaces"
    if attached and value in {"true", "false"}:
        return (value == "true") != negative, "", i + 1
    # npx treats a word after --workspaces as positional, but forwards a value after --no-workspaces.
    if negative and not attached and i + 1 < len(words) and words[i + 1] in {"true", "false"}:
        return words[i + 1] == "false", "", i + 2
    return not negative, value, i + 1


def _unpinned_npx(
    rest: str, value_options: frozenset[str] = NPX_VALUE_OPTIONS, *,
    own: frozenset[str] = frozenset(), installed: frozenset[str] | set[str] = frozenset(), raw: str | None = None,
) -> list[str]:
    """npx runs the packages it is given: each ``--package``/``-p`` selection before the program, or else the program
    itself (the first word that is not a flag). A selection names the package, so the program is not inferred from
    it. Words after the program are its own arguments: its ``-p`` is not npx's selection. Only an inferred
    executable can use the skill's local package or bin names (``own``). ``raw`` is ``rest`` as written (#1303)."""
    project_options = value_options & _NPX_PROJECT_OPTIONS
    pairs = _words(rest, value_options, raw, project_options)
    words = [word for word, _ in pairs]
    selected: list[tuple[str, str]] = []
    executable: tuple[str, str] = ("", "")
    workspaces = False
    i = 0
    while i < len(words) and not executable[0]:
        word, was = pairs[i]
        option = word.partition("=")[0]
        if option in _NPX_WORKSPACE_FLAGS:
            workspaces, value, i = _workspace_flags(words, i)
            executable = (value, was[len(word) - len(value):] if value else "")
            continue
        if option in project_options:
            own = frozenset()
            i += 1
            continue
        if word in ("--package", "-p") and i + 1 < len(words):
            selected.append(pairs[i + 1])
            i += 2
            continue
        if word.startswith("--package="):
            selected.append((word[len("--package="):], was[len("--package="):]))
        elif word.startswith("-p") and not word.startswith("--") and len(word) > 2:
            selected.append((word[2:], was[2:]))
        elif word and not word.startswith("-"):
            executable = (word, was)
            break
        i += 1
    if selected or not executable[0]:
        return _unpinned_npx_specs(selected, frozenset())
    return _unpinned_npx_executable(executable, frozenset() if workspaces else own, installed)


def _unpinned_npx_executable(
    executable: tuple[str, str], own: frozenset[str], installed: frozenset[str] | set[str],
) -> list[str]:
    # a program an installed package provides is not a package of its own. The program is looked up as written:
    # a look-alike spelling of ``tsc`` is another program (#1303)
    provider = BIN_PROVIDERS.get(executable[1])
    if provider is not None and provider in installed:
        return []
    return _unpinned_npx_specs([executable], own)


def _unpinned_npx_specs(specs: list[tuple[str, str]], own: frozenset[str]) -> list[str]:
    names = []
    for spec, was in specs:
        match = NPM_NAME.fullmatch(spec.rstrip("\"')"))
        if match is None or spec.lower().endswith(NON_PACKAGE_SUFFIXES) or _npm_pinned(match.group(2)):
            continue
        label = _label(match.group(1), was)
        if match.group(2) is None and label in own:
            continue  # the package itself, or a bin it declares
        names.append(label)
    return names


def _installed_npm(rest: str, value_options: frozenset[str], raw: str | None = None) -> set[str]:
    """The package names an ``npm``/``pnpm`` install names, pinned or not, as written: a look-alike name provides
    no program of the package it resembles (#1303)."""
    names = set()
    for word, was in _words(rest, value_options, raw):
        match = NPM_NAME.fullmatch(word.rstrip("\"')")) if word and not word.startswith("-") else None
        if match and not (match.group(2) or "").startswith("npm:"):  # an alias installs another package
            names.add(_label(match.group(1), was))
    return names


NON_INSTALLING = frozenset({"--package-lock-only", "--lockfile-only", "--dry-run"})
DEV_ONLY = frozenset({"--save-dev", "-D", "--dev"})  # with ``--omit=dev`` the package is recorded but not put on disk


def _removes(call: str) -> bool:
    """Whether an ``npm uninstall``/``pnpm remove`` takes a package out of the local ``node_modules``: a ``--dry-run``
    or ``--package-lock-only``/``--lockfile-only`` run removes nothing and a global one (``-g``, ``--global``, ``--location=global``, ``--location global``) leaves the local install."""
    try:
        words = shlex.split(call)
    except ValueError:  # an unbalanced quote: the words as written
        words = call.split()
    flags = {name: value for name, _, value in (w.partition("=") for w in words)}
    off = lambda name: flags.get(name, "false") == "false"  # noqa: E731
    split = any(w == "--location" and words[i + 1] == "global" for i, w in enumerate(words[:-1]))  # ``--location global``
    local = all(off(name) for name in NON_INSTALLING | {"--global"})  # a lockfile-only run leaves ``node_modules``
    return local and "-g" not in words and flags.get("--location") != "global" and not split


def _installs(call: str) -> bool:
    """Whether an ``npm``/``pnpm`` install puts a runnable executable on disk: ``--package-lock-only``,
    ``--lockfile-only`` and ``--dry-run`` write nothing, ``--no-bin-links`` / ``--bin-links=false`` leave no ``.bin``
    link for ``npx`` to find, and a ``--save-dev`` install with ``--omit=dev`` / ``--production`` skips the package.
    ``=false`` turns a flag off."""
    try:
        words = shlex.split(call)
    except ValueError:  # an unbalanced quote: the words as written
        words = call.split()
    flags = {name: value for name, _, value in (w.partition("=") for w in words)}
    on = lambda name: name in flags and flags[name] != "false"  # noqa: E731
    def values(name: str) -> set[str]:  # ``--name=a,b`` and ``--name a,b`` alike
        found = [w[len(name) + 1:] for w in words if w.startswith(name + "=")]
        found += [words[i + 1] for i, w in enumerate(words[:-1]) if w == name]
        return {v for item in found for v in item.split(",")}
    omits_dev = ("dev" in values("--omit") or on("--production") or bool(values("--only") & {"prod", "production"}))
    omits_dev = omits_dev and "dev" not in values("--include")  # npm keeps a type both included and omitted
    return not (any(on(name) for name in NON_INSTALLING) or "--no-bin-links" in flags
                or flags.get("--bin-links") == "false" or (omits_dev and any(on(name) for name in DEV_ONLY)))


def _unpinned_dlx(head: str | None, rest: str, raw_head: str | None = None, raw_rest: str | None = None) -> list[str]:
    """``pnpm dlx``: a ``--package``/``-p`` selection before ``dlx`` names the package, as one after it does.
    ``raw_head`` and ``raw_rest`` are the two texts as written, so a package is labelled as written (#1303)."""
    head = head or ""
    words = _tokens(head, frozenset(), raw_head if raw_head is not None and len(raw_head) == len(head) else None)
    selected: list[tuple[str, str]] = []
    i = 0
    while i < len(words):  # a value option's value is not read: ``--dir 'a --package=x'`` selects nothing
        (word, was), i = words[i], i + 1
        if word.startswith("--package="):
            selected.append((word[len("--package="):], was[len("--package="):]))
        elif word in ("--package", "-p") and i < len(words):
            selected.append(words[i])
            i += 1
        elif word in PNPM_VALUE_OPTIONS:
            i += 1
        elif word.startswith("-p") and not word.startswith("--") and len(word) > 2:
            selected.append((word[2:], was[2:]))
    # the two texts are built alike, so each character keeps its place
    folded = "".join(f"--package {spec} " for spec, _ in selected) + rest
    written = "".join(f"--package {was} " for _, was in selected) + (raw_rest if raw_rest is not None else rest)
    return _unpinned_npx(folded, PNPM_VALUE_OPTIONS, raw=written if len(written) == len(folded) else None)


def _npx_installs(
    code: str, own: frozenset[str], scan: ShellScan, track: tuple[list[int], list[str | None]],
    installs: list[tuple[int, str | None, set[str]]], removals: list[tuple[int, str | None, set[str]]],
    raw: str | None = None,
) -> Iterator[tuple[int, str, int, list[str]]]:
    """Apply the local-bin exemption before a directory change, outside shell script input."""
    changes = directory_changes(code, scan) if own else iter(())
    change = next(changes, None)
    scripts = SHELL_SCRIPT.finditer(code) if own else iter(())
    script = next(scripts, None)
    piped_text = iter(sorted(scan.piped_text)) if own else iter(())
    piped = next(piped_text, None)
    directories = [own]
    npxs = list(NPX.finditer(code))
    for m, packages in zip(npxs, npx_provided(track, npxs, installs, removals), strict=True):
        while change is not None and change[0] <= m.start():
            event = change[1]
            if event == "enter":
                directories.append(directories[-1])
            elif event == "leave":
                directories.pop()
            elif event == "block":
                directories[-1] = own
            else:
                directories[-1] = frozenset()
            change = next(changes, None)
        while script is not None and script.end("script") <= m.start():
            script = next(scripts, None)
        while piped is not None and piped[1] <= m.start():
            piped = next(piped_text, None)
        shell_input = (script is not None and script.start("script") < m.start()) or (
            piped is not None and piped[0] <= m.start())
        names = frozenset() if shell_input else directories[-1]
        written = raw[m.start(1):m.end(1)] if raw is not None else None
        unpinned = _unpinned_npx(m.group(1), own=names, installed=packages, raw=written)
        yield m.start(1), "npx", m.end(1), [f"npx {n}" for n in unpinned]


def _command_dir(track: tuple[list[int], list[str | None]], m: re.Match, pnpm: bool) -> str | None:
    """The directory an ``npm``/``pnpm`` call at ``m`` works on: the one in force there, or its ``--prefix``/``--dir``/
    ``-C`` target; None where that cannot be followed or a ``--workspace``/``--filter`` names another place."""
    base, here = cwd_at(track, m.start()), installs_here(m.group(0), pnpm)
    target = None if here else install_dir(m.group(0))
    root = target if target and target.startswith(("~", "$")) else None  # a root, as ``cd $P`` records it
    return base if here else (root or (join_dir(base, target) if base and target else None))


def _unpinned_at(
    code: str, own: frozenset[str] = frozenset(), raw: str | None = None,
) -> list[tuple[int, str, int, list[str]]]:
    """``(offset in code, command, end of its arguments, ["pip name", ...])`` of each install command, with an empty
    list when all its packages are pinned. The offset is where the arguments begin, which folding a prefix
    (``ｕｖ pip``) does not move. The quoted text of an ``echo`` or ``printf`` is blanked first, in place, so no
    offset moves. ``raw`` is ``code`` as written, before folding: a package name is then labelled as written (#1303)."""
    scan = ShellScan()
    code = without_printed(code, scan)

    def written(m: re.Match, group: int = 1) -> str | None:
        return raw[m.start(group):m.end(group)] if raw is not None else None

    installers = [(_NPM_SCAN, NPM_VALUE_OPTIONS, False), (_PNPM_SCAN, PNPM_VALUE_OPTIONS, True)]
    track = cwds(code)
    installs = []  # (offset, directory the packages land in or None, names)
    for pattern, options, pnpm in installers:
        for m in pattern.finditer(code):
            if not _installs(m.group(0)):
                continue
            installs.append((m.end(), _command_dir(track, m, pnpm), _installed_npm(m.group(1), options, written(m))))
    removals = [(m.end(), _command_dir(track, m, pnpm), _installed_npm(m.group(1), options))
                for pattern, options, pnpm in ((_NPM_REMOVE_SCAN, NPM_VALUE_OPTIONS, False), (_PNPM_REMOVE_SCAN, PNPM_VALUE_OPTIONS, True))
                for m in pattern.finditer(code) if _removes(m.group(0))]
    found = [(m.start(1), "pip", m.end(1), [f"pip {n}" for n in _unpinned_pip(m.group(1), written(m))])
             for m in PIP.finditer(code)]
    found += [(m.start(1), "npm", m.end(1), [f"npm {n}" for n in _unpinned_npm(m.group(1), raw=written(m))])
              for m in _NPM_SCAN.finditer(code)]
    found += [(m.start(1), "pnpm", m.end(1),
               [f"pnpm {n}" for n in _unpinned_npm(m.group(1), PNPM_VALUE_OPTIONS, written(m))])
              for m in _PNPM_SCAN.finditer(code)]
    found += [(m.start(2), "pnpm", m.end(2),
               [f"pnpm {n}" for n in _unpinned_dlx(m.group(1), m.group(2), written(m) if m.group(1) else None,
                                                   written(m, 2))])
              for m in _PNPM_DLX_SCAN.finditer(code)]
    found.extend(_npx_installs(code, own, scan, track, installs, removals, raw))
    return found


def _ends_inside_url(reading: str, end: int) -> bool:
    """Whether the whitespace-delimited word of ``reading`` that holds index ``end`` is a URL: a fullwidth ``；``
    there is a URL character, not a separator."""
    start = max(reading.rfind(" ", 0, end), reading.rfind("\n", 0, end), reading.rfind("\t", 0, end)) + 1
    stop = min((i for i in (reading.find(c, end) for c in " \n\t") if i >= 0), default=len(reading))
    return "://" in reading[start:stop]


def _unpinned_in_readings(text: str, markdown: bool, *, is_json: bool = False, own: frozenset[str] = frozenset()) -> list[str]:
    """The unpinned installs of a text, read as written and folded. The code is taken from the text as written,
    once, so folding cannot turn a character into a Markdown delimiter. A command found in several readings at the
    same place is counted once, with the packages of the most folded reading that finds it, even when that reading
    reads fewer arguments: it has ended the command at a fullwidth separator (a fullwidth ``＝＝`` that pins a package
    may be followed by one). The exception is a separator inside a URL word, which the earlier reading keeps. A command at another place is another install."""
    best: dict[tuple[int, str], tuple[int, list[str], str]] = {}
    all_readings = readings(_code_text(json_command_text(text, BLOCK_END) if is_json else text, markdown))
    for reading in all_readings:
        for offset, command, end, labels in _unpinned_at(reading, own, all_readings[0]):
            key = (offset, command)
            if key in best and best[key][0] != end and _ends_inside_url(best[key][2], end):
                continue  # the earlier reading reads a URL character where this one sees a separator
            best[key] = (end, labels, reading)
    return [label for key in sorted(best) for label in best[key][1]]


def _own_names(skill_dir: Path) -> frozenset[str]:
    """The package name and case-sensitive bin names in the ``package.json`` at the skill's root.
    One that is missing, a link, too big, not JSON or not an object names nothing."""
    path = skill_dir / "package.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > BUNDLED_MAX_BYTES:
            return frozenset()
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):  # a deeply nested file: json raises RecursionError
        return frozenset()
    if not isinstance(data, dict):
        return frozenset()
    name = data.get("name") if isinstance(data.get("name"), str) else ""
    bins = data.get("bin")
    if isinstance(bins, str) and bins and name:
        return frozenset({name, name.rsplit("/", 1)[-1]})  # a string bin uses the unscoped package name
    if not isinstance(bins, dict):
        return frozenset()
    names = {key for key, executable in bins.items() if key and isinstance(executable, str) and executable}
    if names and name:
        names.add(name)
    return frozenset(names)


def _bundled_texts(skill_dir: Path, unlisted: list[str] | None = None) -> Iterator[tuple[str, str]]:
    """(path relative to the skill, text) of each bundled text file, sorted; SKILL.md is not one of them.

    Symlinks, hidden directories, :data:`VENDORED_DIR_NAMES`, another skill's directory, files over
    :data:`BUNDLED_MAX_BYTES` are not read; a binary file (a NUL byte in the first 8 KiB) is read but not yielded.
    Every file read counts toward :data:`BUNDLED_MAX_FILES`, text or not, so the limit bounds the I/O.
    A folder that cannot be listed is not read; its path relative to the skill is added to *unlisted* (#1209).
    """
    read = 0
    for dirpath, dirnames, filenames in os.walk(skill_dir, onerror=recorder(skill_dir, unlisted)):
        here = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d not in VENDORED_DIR_NAMES and not holds_skill_md(here / d)
        )
        for name in sorted(filenames):
            path = here / name
            if here == skill_dir and name == "SKILL.md":
                continue
            if read >= BUNDLED_MAX_FILES:
                continue  # keep walking: a stopped os.walk leaves its directory handles open
            try:  # lstat (is_symlink) too: a listed file in a directory without x raises EACCES here
                if path.is_symlink() or not path.is_file() or path.stat().st_size > BUNDLED_MAX_BYTES:
                    continue
                read += 1  # charged before the read: a binary file uses the budget too
                data = path.read_bytes()
                if b"\0" in data[:8192]:
                    continue
                text = data.decode("utf-8-sig")  # a byte order mark is not text
            except (OSError, UnicodeDecodeError):
                continue
            yield path.relative_to(skill_dir).as_posix(), text


def command_findings(skill_path: Path, *, at_root: bool, unlisted: list[str] | None = None) -> list[tuple[str, str]]:
    """``(code, message)`` for each command check that fires on the skill whose ``SKILL.md`` is ``skill_path``.

    The whole file is read, so a line number is the line in the file. ``at_root``: the ``SKILL.md``
    sits in the scanned root, so no bundled file, including ``package.json``, is read.
    For a bundled skill, an example starts in the skill's folder for the bare ``npx`` exemption.
    A directory change disables the exemption for later commands in that example, including code spans
    in the same sentence. Quoted shell scripts and text piped into a shell are always checked.
    The audit also checks ``npx`` when options select a project or workspace.
    *unlisted* gets each folder that cannot be listed.
    """
    sources = [("SKILL.md", skill_path.read_text(encoding="utf-8-sig"))]
    own: frozenset[str] = frozenset()
    if not at_root:
        sources += list(_bundled_texts(skill_path.parent, unlisted))
        own = _own_names(skill_path.parent)
    return _findings_in(sources, own)


def skill_md_findings(text: str) -> list[tuple[str, str]]:
    """:func:`command_findings` for one ``SKILL.md`` text alone, with no bundled file: an upstream version's bytes."""
    return _findings_in([("SKILL.md", text)])


def _findings_in(sources: list[tuple[str, str]], own: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    unpinned: list[str] = []
    for rel, raw in sources:
        # Each reading of the text: folding a character that is not a letter can also end a match the raw text has.
        pipes = _lines_of(raw, (m for r in readings(raw) for m in PIPE_TO_SHELL.finditer(r)))
        if pipes:
            where = ", ".join(str(n) for n in pipes)
            findings.append((
                "pipe-to-shell",
                f"a download is piped into a shell or interpreter in {rel} (line {where}); "
                "save the file, read it, then run it",
            ))
        bypass = _lines_of(raw, (m for r in readings(raw) for m in PERMISSION_BYPASS.finditer(r)))
        if bypass:
            where = ", ".join(str(n) for n in bypass)
            findings.append((
                "permission-bypass-flag",
                f"{rel} names a flag or mode that turns off the agent's permission prompts (line {where}); "
                "say what it may run unprompted, or drop it",
            ))
        unpinned += _unpinned_in_readings(raw, rel.lower().endswith(PROSE_SUFFIXES), is_json=rel.lower().endswith(".json"), own=own)

    unpinned = list(dict.fromkeys(unpinned))  # one per package across SKILL.md and the bundled files
    if unpinned:
        shown = ", ".join(unpinned[:EXAMPLES_SHOWN]) + (", ..." if len(unpinned) > EXAMPLES_SHOWN else "")
        s = "" if len(unpinned) == 1 else "s"
        findings.append((
            "install-unpinned",
            f"{len(unpinned)} install{s} name no version ({shown}); pin each as `pkg==1.2.3` (pip) "
            "or `pkg@1.2.3` (npm)",
        ))
    return findings
