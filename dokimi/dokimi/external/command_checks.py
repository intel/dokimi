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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Sequence

from dokimi.code_spans import CodeSpan
from dokimi.skills.loader import VENDORED_DIR_NAMES

from .command_dirs import cwd_at, cwds, join_dir, provided
from .lookalikes import readings
from .skill_markdown import code_spans
from .unlisted import recorder

BUNDLED_MAX_BYTES = 256 * 1024
BUNDLED_MAX_FILES = 200
EXAMPLES_SHOWN = 3
# Prose files: their installs are read from code (fences and spans), as in Markdown.
PROSE_SUFFIXES = (".md", ".markdown", ".mdx", ".txt", ".rst", ".adoc")

# A word that runs what it reads (exec, eval, a shell, a child process); a word that ends a string
# literal ("eval") is data. A command substitution (``$(``, a backtick) hands the program to the shell.
_EXEC = (r"(?:(?<!\w)(?:exec|eval|system|popen|spawn|subprocess|child_process|__import__|Function|runpy"
         r"|instance_eval|instance_exec|class_eval|module_eval|qx)(?!\w*['\"])|\$\(|`)")
# The inline program after ``-c``/``-e``: one quoted string (it may span lines; a double-quoted one holds ``\"``) or one
# word, none of it running anything, and ended there: a quoted segment glued to it is part of the program.
_CLEAN_PROGRAM = (
    rf"(?:'(?:(?!{_EXEC})[^'])*'|\"(?:\\[\s\S]|(?!{_EXEC})[^\"\\])*\"|(?:(?!{_EXEC})[^\s;&|'\"])+)(?![^\s;&|])"
)
# Bounded (500 pieces) so a long line of curl words stays linear; ``||`` is not a pipe, ``|&`` is.
# A quoted string is taken whole, so a ``&`` or ``;`` in a quoted URL does not end the command.
_PIPE_TO = (
    r"\|&?(?!\|)(?:[ \t]|\r?\n|\\\r?\n)*"
    r"(?:sudo[ \t]+(?:-[\w-]+(?:[ \t]+[\w.:][\w.:-]*)?[ \t]+)*)?(?:env[ \t]+)?(?:/(?:[\w.-]+/)*)?"
)
def _only_flags(takes_file: str) -> str:
    """A run of flags up to the pipe; a word with ``takes_file`` followed by more characters is no mere flag."""
    return (r"(?:(?:[ \t]|\\\r?\n)+-(?!(?!-)\w*[" + takes_file + r"][\w-])[\w-]+)*(?:[ \t]|\\\r?\n)*\|(?!\|)")


# ``curl -fsSL | sh`` (only flags) names no download, unless xargs/parallel appends one from stdin; curl's ``-K`` and
# wget's ``-i`` with more characters (``-K-``, ``-Kconfig``, ``-iurls``) take a file or stdin. curl's ``-i`` does not.
PIPE_TO_SHELL = re.compile(
    r"\b(?:(?:xargs|parallel)\b[^\n;&|]{0,200}?\b(?:curl|wget)\b|curl\b(?!" + _only_flags("K") + r")|wget\b(?!" + _only_flags("i") + r"))(?:[^\n;&|\\'\"]|'[^'\n]*'|\"[^\"\n]*\"|\\\r?\n|\\[^\n]|\|(?!\|)){0,500}?"
    + _PIPE_TO + r"(?:"
    # An inline program (`python -c`, `node -e`, `ruby -e`) or `python -m json.tool` takes the download as data,
    # unless the program execs or evals it; a shell's `-e` and Ruby's `-E` (an encoding) are not inline programs.
    r"(?:(?:ba|z|da|k)?sh|fish)\b"
    rf"|python(?:3(?:\.\d+)?)?(?![\w.])(?![ \t]+-c(?![\w-])[ \t]+{_CLEAN_PROGRAM})(?![ \t]+-m[ \t]+json\.tool(?![\w.-]))"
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
PIP = re.compile(r"(?<![\w.-])(?:python3?(?:\.\d+)?[ \t]+-m[ \t]+pip|uv[ \t]+pip|pip3?(?:\.\d+)?)[ \t]+install\b" + WORDS)
NPX = re.compile(r"(?<![\w.-])npx\b" + WORDS)
PIP_NAME = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?(.*)")
PIP_VERSION = re.compile(r"\s*(?:===|==|>=|<=|~=|!=|<|>|@)")
NPM_NAME = re.compile(r"(@[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*|[A-Za-z0-9][\w.-]*)(?:@(.*))?")
VERSION_ONLY = re.compile(r"v?\d[\d.]*")
REDIRECT = re.compile(r"(?:\d|&)?(?:>>?|<)")  # a redirection operator, with its file descriptor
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
# pnpm's value options: npm's, less ``-w``/``--workspace`` (flags in pnpm), plus a workspace filter, a directory, the
# store and a catalog name
PNPM_VALUE_OPTIONS = (NPM_VALUE_OPTIONS - {"-w", "--workspace"}) | frozenset(
    {"--filter", "-F", "--dir", "-C", "--store-dir", "--save-catalog-name", "--reporter", "--modules-dir",
     "--virtual-store-dir", "--lockfile-dir", "--global-dir"})
# options before the subcommand: a value option takes the next word (quoted or not); any other flag stands alone,
# with an attached quoted value; the lookahead keeps the two parses apart, so a run of them cannot backtrack
def _pnpm_options(value_options: frozenset[str]) -> str:
    alt = "|".join(re.escape(o) for o in sorted(value_options, key=len, reverse=True))
    return (
        r"(?:[ \t]+(?:(?:" + alt + r")[ \t]+(?:'[^'\n]*'|\"[^\"\n]*\"|[^\s;&|'\"][^\s;&|]*)"
        r"|(?!(?:" + alt + r")(?:\s|$))-(?:[^\s;&|'\"]|'[^'\n]*'|\"[^\"\n]*\")*))*"
    )


# ``npm`` with options before the subcommand (``npm --no-audit install``)
NPM = re.compile(
    r"(?<![\w.-])npm" + _pnpm_options(NPM_VALUE_OPTIONS) + r"[ \t]+(?:install|i|add)\b" + WORDS)
PNPM = re.compile(r"(?<![\w.-])pnpm" + _pnpm_options(PNPM_VALUE_OPTIONS) + r"[ \t]+(?:install|i|add)\b" + WORDS)
# ``pnpm dlx`` and ``pnpx`` run a package as ``npx`` does; ``--package`` before ``dlx`` is a selection (group 1)
PNPM_DLX = re.compile(
    r"(?<![\w.-])(?:pnpm(" + _pnpm_options(PNPM_VALUE_OPTIONS | {"--package", "-p"}) + r")[ \t]+dlx|pnpx)\b" + WORDS)
# options that install somewhere other than the directory the next ``npx`` runs in
LOCATION_OPTIONS = frozenset({"--prefix", "--dir", "-C", "--workspace", "-w", "--workspaces", "--filter", "-F"})
# A program ``npx`` runs that an install in the same file provides: ``tsc`` is the ``typescript`` package's, so
# ``pkg@1.2.3`` applied to ``tsc`` would name another package.
BIN_PROVIDERS = {"tsc": "typescript", "tsserver": "typescript"}
NON_PACKAGE_SUFFIXES = (".txt", ".whl", ".gz", ".zip", ".tgz", ".tar", ".cfg", ".toml", ".lock")
# ``echo`` or ``printf`` at the start of a command, after control keywords, ``command``/``builtin``/``exec`` and
# ``NAME=value`` assignments (``then echo "..."``, ``LC_ALL=C printf ...``)
_ASSIGNMENT = r"""[A-Za-z_]\w*=(?:'[^'\n\0\x01]*'|"(?:\\[^\n\0\x01]|[^"\\\n\0\x01])*"|[^\s;&|()'"`\0\x01])*"""
_COMMAND_WRAPPER = r"(?:command|builtin)(?:[ \t]+--)?"
ECHO_COMMAND = re.compile(
    rf"[ \t]*(?:(?:if|then|else|elif|do|while|until|time|!|\{{|{_COMMAND_WRAPPER}|exec|{_ASSIGNMENT})"
    r"[ \t]+)*(?:echo|printf)(?![\w.-])")
# ``|`` at the end of a command that feeds a shell: what the command printed is run
PIPED_SHELL = re.compile(_PIPE_TO + r"(?:(?:ba|z|da|k)?sh|fish)(?![\w.-])")
# A prohibition governs a span directly: the negation, at most one verb, then the span (more spans after ``or``/``and``/a comma).
# ``Do not `x` `` hides it; ``Never use sudo with `x` `` does not. Read on text without emphasis marks (#1330).
PROHIBITED = re.compile(
    r"\b(?:do not|don['\u2019]t|never|(?<!\bto )(?<!\bnot )(?<!\bnever )(?<!n't )(?<!n\u2019t )avoid)\b"
    # ``to avoid X, run `y` `` is a purpose; ``do not avoid `x` `` asks for it
    # ``do not forget to run `...` `` asks for the command: a negated verb of omission is no prohibition
    r"(?! (?:forget|fail|hesitate|neglect|omit|skip|miss)\b)"
    r"(?: (?:run|use|install|execute|type|call))?"
    r"(?: ?(?P<tick>`+)(?:(?!(?P=tick)).)+?(?P=tick)(?!`)(?: ?,)?"
    r"(?: (?:or|and|nor)(?: (?:run|use|install|execute|type|call))?)?)* ?$",
    re.I,
)
NEGATION = re.compile(  # a negation that only adverbs separate from the ``avoid`` after it
    r"\b(?:do not|don['\u2019]t|never)(?: (?:ever|always|just|even|please|[a-z]+ly))* $", re.I)
LIST_ITEM = re.compile(r"\n[ \t]*(?:[-*+]|\d+[.)]|#+)[ \t]+")  # a list item or heading starts a new instruction
FENCE_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _lines_of(text: str, matches: Iterator[re.Match]) -> list[int]:
    newlines = [m.start() for m in re.finditer("\n", text)]  # one scan, then a bisect per match (linear, not quadratic)
    return sorted({bisect.bisect_left(newlines, m.start()) + 1 for m in matches})


MAX_NESTING = 50  # substitutions entered inside one another; deeper ones are stepped over, so the stack stays bounded
BLOCK_END = "\0"
SPAN_END = "\x01"  # ends quote tracking but keeps the directory for the next span of the same sentence
CODE_BOUNDARIES = (BLOCK_END, SPAN_END)
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
# Skip quoted arguments, escaped characters and comments before recognising a directory-changing command.
_DIR_CHANGE = re.compile(
    r"""\\[^\0\x01]|'[^'\n\0\x01]*'|"(?:\\[^\n\0\x01]|[^"\\\n\0\x01])*"|(?:^|(?<=[\s;&|(\0\x01]))\#[^\n\0\x01]*|"""
    r"(?P<block>\0)|(?:^|(?<=[\n;&|(\0\x01]))[ \t]*"
    rf"(?:(?:{_COMMAND_WRAPPER}|if|elif|then|else|while|until|do|time|!|\{{|{_ASSIGNMENT})[ \t]+)*"
    r"(?P<change>cd|pushd|popd)(?=$|[\s;&|)\0\x01])"
)
_SHELL_QUOTED = r"""(?:'[^'\n\0\x01]*'|"(?:\\[^\n\0\x01]|[^"\\\n\0\x01])*")"""
_SHELL_OPTION_VALUE = rf"""(?:{_SHELL_QUOTED}|[^\s;&|()'"`\0\x01]+)"""
_SHELL_SCRIPT = re.compile(
    r"(?:^|(?<=[\s;&|(\0\x01/]))(?:(?:ba|z|da|k)?sh|fish)[ \t]+"
    rf"(?:(?:--(?:init-file|rcfile)|-(?![A-Za-z]*c)[A-Za-z]*[oO])[ \t]+{_SHELL_OPTION_VALUE}[ \t]+"
    r"|--(?!(?:init-file|rcfile)[ \t])[A-Za-z][A-Za-z-]*[ \t]+"
    r"|-(?![A-Za-z]*c)(?![A-Za-z]*[oO][ \t])[A-Za-z]+[ \t]+)*"
    r"""-(?=[A-Za-z]*c)[A-Za-z]+[ \t]+(?:--[ \t]+)?(?P<script>'[^'\0\x01]*'|"(?:\\[^\0\x01]|[^"\\\0\x01])*")"""
)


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


def _tokens(rest: str, discard_attached: frozenset[str]) -> list[str]:
    """The shell tokens of ``rest``, without an attached option value (``--target=build,``: its comma is the value's)."""
    rest = re.sub(r"\\\r?\n", " ", rest)  # a continued line is the same command
    try:
        # punctuation_chars: an unquoted ``>`` or ``<`` is a token of its own, so ``numpy>install.log`` is
        # ``numpy`` and a redirect; a quoted one stays inside its word
        lexer = shlex.shlex(rest, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:  # an unbalanced quote: split on whitespace, as the words are written
        tokens = rest.split()
    # a redirect's target stays: ``>--target=build flask`` writes a file of that name and installs ``flask``
    return [t for prev, t in zip([""] + tokens, tokens, strict=False)
            if not (t.startswith("-") and t.partition("=")[0] in discard_attached and "=" in t
                    and not (REDIRECT.fullmatch(prev) and prev))]


def _words(rest: str, value_options: frozenset[str], keep_options: frozenset[str] = frozenset()) -> list[str]:
    """The words of a command's rest: shell-split (quotes kept whole), without an option's value.

    A word that is only a version number (``30``, ``2.0``) is not a package name, so it is dropped here too.
    A value option itself is retained only if it appears in ``keep_options``.
    """
    tokens = _tokens(rest, value_options - keep_options)
    words: list[str] = []
    take_value = skip_target = False
    for word in tokens:
        if skip_target:  # the file a redirection writes to or reads from is not a package
            skip_target = False
        elif take_value:  # the value of an option is never a package, even a bare number
            take_value = False
        elif REDIRECT.match(word):  # ``>log``, ``2>&1``: one token; ``>`` alone takes the next word too
            skip_target = REDIRECT.fullmatch(word) is not None
        elif word.endswith(",") and re.match(r"[^@]*[<>=!~]", word):  # ``'requests>=2.30,' urllib3``: a pip specifier's comma (npm's ``pkg@~1.2,`` is prose)
            words.append(word.rstrip(","))
        elif word.startswith(",") or word.endswith(","):  # ``pip install flask, changes X`` is a sentence
            word = word.strip(",")
            if word and word not in value_options and not VERSION_ONLY.fullmatch(word):
                words.append(word)
            break
        elif word in value_options:
            take_value = True
            if word in keep_options:
                words.append(word)
        elif not VERSION_ONLY.fullmatch(word):
            words.append(word)
    return words


def _unpinned_pip(rest: str) -> list[str]:
    names = []
    for word in _words(rest, PIP_VALUE_OPTIONS):
        if not word or word[0] in "-./~$<{[" or any(c in word for c in "/:"):
            continue  # a flag, a path, a URL or a git+ source
        if word.lower().endswith(NON_PACKAGE_SUFFIXES):
            continue  # a requirements file or an archive
        match = PIP_NAME.fullmatch(word)
        if match and not PIP_VERSION.match(match.group(3)):
            names.append(match.group(1).lower())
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


def _unpinned_npm(rest: str, value_options: frozenset[str] = NPM_VALUE_OPTIONS) -> list[str]:
    names = []
    for word in _words(rest, value_options):
        word = word.rstrip("\"')")
        match = NPM_NAME.fullmatch(word) if word and not word.startswith("-") else None
        if not match or word.lower().endswith(NON_PACKAGE_SUFFIXES):
            continue  # a flag, a path, a URL or a tarball
        if not _npm_pinned(match.group(2)):
            names.append(match.group(1))
    return names


def _unpinned_npx(
    rest: str, value_options: frozenset[str] = NPX_VALUE_OPTIONS, *,
    own: frozenset[str] = frozenset(), installed: frozenset[str] | set[str] = frozenset(),
) -> list[str]:
    """npx runs the packages it is given: each ``--package``/``-p`` selection before the program, or else the program
    itself (the first word that is not a flag). A selection names the package, so the program is not inferred from
    it. Words after the program are its own arguments: its ``-p`` is not npx's selection. Only an inferred
    executable can use the skill's local package or bin names (``own``)."""
    project_options = value_options & _NPX_PROJECT_OPTIONS
    words = _words(rest, value_options, project_options)
    selected: list[str] = []
    executable = None
    i = 0
    while i < len(words):
        word = words[i]
        option, _, setting = word.partition("=")
        if option in project_options or (option in ("--workspaces", "-ws") and setting.lower() != "false"):
            own = frozenset()
            i += 1
            continue
        if word in ("--package", "-p") and i + 1 < len(words):
            selected.append(words[i + 1])
            i += 2
            continue
        if word.startswith("--package="):
            selected.append(word[len("--package="):])
        elif word.startswith("-p") and not word.startswith("--") and len(word) > 2:
            selected.append(word[2:])
        elif word and not word.startswith("-"):
            executable = word
            break
        i += 1
    names = []
    # a program an installed package provides is not a package of its own; a selection names the package itself
    skip = None if selected or executable is None else BIN_PROVIDERS.get(executable)
    for spec in selected or ([executable] if executable else []):
        if skip is not None and skip in installed:
            continue
        match = NPM_NAME.fullmatch(spec.rstrip("\"')"))
        if match is None or spec.lower().endswith(NON_PACKAGE_SUFFIXES) or _npm_pinned(match.group(2)):
            continue
        if not selected and match.group(2) is None and match.group(1) in own:
            continue  # the package itself, or a bin it declares
        names.append(match.group(1))
    return names


def _installed_npm(rest: str, value_options: frozenset[str]) -> set[str]:
    """The package names an ``npm``/``pnpm`` install names, pinned or not."""
    names = set()
    for word in _words(rest, value_options):
        match = NPM_NAME.fullmatch(word.rstrip("\"')")) if word and not word.startswith("-") else None
        if match and not (match.group(2) or "").startswith("npm:"):  # an alias installs another package
            names.add(match.group(1))
    return names


NON_INSTALLING = frozenset({"--package-lock-only", "--lockfile-only", "--dry-run"})
DEV_ONLY = frozenset({"--save-dev", "-D", "--dev"})  # with ``--omit=dev`` the package is recorded but not put on disk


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


def _installs_here(call: str, pnpm: bool = False) -> bool:
    """Whether an ``npm``/``pnpm`` install puts its packages where a later ``npx`` finds them: one aimed at another
    directory or workspace (``--prefix tools``, ``--dir``, ``-C``, ``--workspace``, ``--filter``) does not.
    pnpm's ``-w`` is a flag for the workspace root, not a target."""
    try:
        words = shlex.split(call)
    except ValueError:  # an unbalanced quote: the words as written
        words = call.split()
    targets = LOCATION_OPTIONS - ({"-w"} if pnpm else set())
    here = (".", "./")  # the current directory is where ``npx`` runs
    for i, w in enumerate(words):
        name, eq, value = w.partition("=")
        if name in targets and name.startswith("--") and eq:
            if value not in here:
                return False
        elif w in targets and (i + 1 >= len(words) or words[i + 1] not in here):
            return False
    return True


def _install_dir(call: str) -> str | None:
    """The directory a ``--prefix``/``--dir``/``-C`` install targets, or None when it names none."""
    try:
        words = shlex.split(call)
    except ValueError:  # an unbalanced quote: the words as written
        words = call.split()
    try:
        raw = shlex.split(call, posix=False)  # the words with their quotes, to tell ``'$X'`` from ``$X``
    except ValueError:
        raw = words
    for i, w in enumerate(words):
        name, eq, value = w.partition("=")
        if name in ("--prefix", "--dir") and eq:
            return _literal(value, raw[i].partition("=")[2] if len(raw) == len(words) else value)
        if w in ("--prefix", "--dir", "-C") and i + 1 < len(words):
            return _literal(words[i + 1], raw[i + 1] if len(raw) == len(words) else words[i + 1])
    return None


def _literal(value: str, written: str) -> str | None:
    """``value`` as a directory: one that was written quoted or escaped (``'$X'``, ``\\$X``) and starts with ``$`` or
    ``~`` is a literal relative name, kept apart from a variable root by a leading ``./``."""
    value = value.removeprefix("./").rstrip("/")
    if value.startswith(("~", "$")) and not written.startswith(("~", "$", '"$')):
        value = "./" + value
    return value or None


def _unpinned_dlx(head: str | None, rest: str) -> list[str]:
    """``pnpm dlx``: a ``--package``/``-p`` selection before ``dlx`` names the package, as one after it does."""
    try:
        words = shlex.split(head or "")
    except ValueError:  # an unbalanced quote: the words as written
        words = (head or "").split()
    selected: list[str] = []
    i = 0
    while i < len(words):  # a value option's value is not read: ``--dir 'a --package=x'`` selects nothing
        word, i = words[i], i + 1
        if word.startswith("--package="):
            selected.append(word[len("--package="):])
        elif word in ("--package", "-p") and i < len(words):
            selected.append(words[i])
            i += 1
        elif word in PNPM_VALUE_OPTIONS:
            i += 1
        elif word.startswith("-p") and not word.startswith("--") and len(word) > 2:
            selected.append(word[2:])
    return _unpinned_npx(" ".join(f"--package {spec}" for spec in selected) + " " + rest, PNPM_VALUE_OPTIONS)


def _blank(mask: list[str], pieces: Sequence[tuple[int, ...]]) -> None:
    for start, end, *_ in pieces:
        for k in range(start, end):
            if mask[k] != "\n" and mask[k] not in CODE_BOUNDARIES:
                mask[k] = " "


@dataclass
class _ShellScan:
    substitutions: dict[int, tuple[int, list[tuple[int, ...]]]] = field(default_factory=dict)
    piped_text: list[tuple[int, int]] = field(default_factory=list)


def _quoted(code: str, i: int, scan: _ShellScan, level: int) -> tuple[int, list[tuple[int, int]], list[tuple[int, ...]]]:
    """The index of the quote that closes the string opened at ``i``, the ``(start, end)`` of its text, less any
    command substitution in it (that runs), and the pieces that substitution's own echoes print; ``-1`` when it
    never closes in its own block or span: not a string."""
    quote, j, seg, pieces, inner = code[i], i + 1, i + 1, [], []
    while j < len(code) and code[j] != quote and code[j] not in CODE_BOUNDARIES:
        if quote == '"' and (code[j] == "`" or code.startswith("$(", j)):
            pieces.append((seg, j))
            j, printed = _substitution(code, j, scan, level)
            seg = j
            inner += printed
        else:
            j += 2 if quote == '"' and code[j] == "\\" and code[j + 1:j + 2] not in CODE_BOUNDARIES else 1
    if j >= len(code) or code[j] in CODE_BOUNDARIES:
        return -1, [], []
    return j, pieces + [(seg, j)], inner


def _substitution(code: str, i: int, scan: _ShellScan, level: int) -> tuple[int, list[tuple[int, ...]]]:
    """The index after the ``$(...)`` or backtick substitution opened at ``i``, and the text its ``echo`` and
    ``printf`` commands print; its commands are scanned too. The text is returned, not blanked: it is the output
    of the command around the substitution, which a pipe to a shell may run.

    The scan records where each substitution ended, so one that a string failing to close makes it meet again is
    not scanned again. Past :data:`MAX_NESTING` levels an opener is stepped over, not entered."""
    stop, skip = (")", 2) if code[i] == "$" else ("`", 1)
    if i in scan.substitutions:
        return scan.substitutions[i]
    if level >= MAX_NESTING:
        return i + skip, []
    printed: list[tuple[int, ...]] = []
    end = _commands(code, printed, i + skip, stop, scan, level + 1)
    result = (end + 1 if end < len(code) and code[end] == stop else end), printed
    scan.substitutions[i] = result
    return result


# marks an echo whose stdout is redirected; a piece with a third item is blanked even when the command feeds a shell
REDIRECTED = (-1, -1)
# marks an echo whose stderr already goes where its stdout goes (``2>&1``): a later ``>&2`` leaves stdout where it was
ERR_TO_OUT = (-2, -2)


def _flush(out, echo: list, piped: bool, scan: _ShellScan) -> None:
    """Add the text of a finished echo to ``out``. Piped to a shell, its text is kept (it runs), unless its stdout
    is redirected or it is already marked as printed by a command inside it."""
    pieces = [piece for piece in echo if piece not in (REDIRECTED, ERR_TO_OUT)]
    if REDIRECTED in echo:
        out += [(start, end, True) for start, end, *_ in pieces]
    elif piped:
        scan.piped_text.extend((piece[0], piece[1]) for piece in pieces if len(piece) == 2)
        out += [piece for piece in pieces if len(piece) == 3]
    else:
        out += pieces


def _dup_of(code: str, i: int, fd: str) -> bool:
    """Whether the ``>`` at ``i`` is ``>&<fd>`` for exactly that descriptor (``>&10`` is descriptor 10)."""
    return code.startswith("&" + fd, i + 1) and not code[i + 3:i + 4].isdigit()


def _stdout_redirected(code: str, i: int) -> bool:
    """Whether the ``>`` at ``i`` opens a redirection of stdout to something other than stdout: not the second ``>`` of
    ``>>``, not ``2>``/``2>>`` (a descriptor other than 1), not ``>&1``."""
    return code[i] == ">" and code[i - 1] not in ">023456789" and not _dup_of(code, i, "1")


def _other(code, i, start, echo):
    """Step over the character at ``i`` (and what it escapes), or over a comment: its quotes and substitutions are
    not shell syntax, so it runs to the end of the line, and after an ``echo`` it is text that is not run.
    Returns ``(start, index, echo)``."""
    if code[i] == "#" and (i == 0 or code[i - 1] in " \t\n;&|()"):
        end = i
        while end < len(code) and code[end] != "\n" and code[end] not in CODE_BOUNDARIES:
            end += 1
        return False, end, echo if echo is None else echo + [(i, end, True)]  # a comment never runs, even piped
    before = code[i - 2:i - 1]
    stderr = code[i] == ">" and code[i - 1] == "2" and (before == "" or before in " \t\n;&|()")  # a standalone ``2>``
    if echo is not None and stderr and _dup_of(code, i, "1"):
        echo = echo + [ERR_TO_OUT] if ERR_TO_OUT not in echo else echo
    elif echo is not None and stderr and ERR_TO_OUT in echo and not _dup_of(code, i, "2"):
        echo = [piece for piece in echo if piece != ERR_TO_OUT]  # stderr goes elsewhere now: ``2>&1 2>f >&2`` (``2>&2`` changes nothing)
    elif echo is not None and REDIRECTED not in echo and _stdout_redirected(code, i):
        if not (ERR_TO_OUT in echo and _dup_of(code, i, "2")):  # ``2>&1 >&2``: stdout is still the pipe
            echo = echo + [REDIRECTED]  # stdout goes to a file or another descriptor: nothing reaches a pipe
    escaped = code[i] == "\\" and code[i + 1:i + 2] not in CODE_BOUNDARIES
    return start and code[i] in " \t", i + (2 if escaped else 1), echo


def _in_redirection(code: str, i: int) -> bool:
    return code[i - 1:i] in (">", "<") or code[i + 1:i + 2] == ">"


def _paren_depth(depth: int, c: str) -> int:
    return depth + 1 if c == "(" else max(depth - 1, 0) if c == ")" else depth


def _collect(echo, out, text, printed) -> None:
    """The ``text`` of a string belongs to the echo being read, if any; what a substitution in it printed does too,
    and otherwise is printed outright."""
    if echo is not None:
        echo += text + printed
    else:
        out += printed


def _commands(code: str, out: list[tuple[int, ...]], i: int, stop: str, scan: _ShellScan, level: int) -> int:
    """Add to ``out`` the quoted text of each ``echo`` or ``printf`` from ``i`` to the ``stop`` that ends the list
    (or a block end): the text is printed, not run, unless the command feeds a shell. A substitution in it runs.
    Returns the index where it stopped."""
    depth, start = 0, True
    echo: list[tuple[int, int]] | None = None  # the text pieces of the echo or printf being read
    while i < len(code) and code[i] not in CODE_BOUNDARIES and not (code[i] == stop and depth == 0):
        c = code[i]
        match = ECHO_COMMAND.match(code, i) if start and echo is None else None
        if match:
            echo, start, i = [], False, match.end()
        elif c in "'\"" and (quoted := _quoted(code, i, scan, level))[0] >= 0:
            _collect(echo, out, quoted[1], quoted[2])
            start, i = False, quoted[0] + 1
        elif c == "`" or code.startswith("$(", i):
            i, printed = _substitution(code, i, scan, level)
            _collect(echo, out, [], printed)
            start = False
        elif c == "&" and _in_redirection(code, i):
            i += 1  # a redirection (``>&2``, ``&>f``), not a separator
        elif c in ";&|\n()":
            if echo:
                _flush(out, echo, c == "|" and PIPED_SHELL.match(code, i) is not None, scan)
            echo, start, i = None, True, i + 1
            depth = _paren_depth(depth, c)
        else:
            start, i, echo = _other(code, i, start, echo)
    if echo:
        _flush(out, echo, False, scan)
    return i


def _without_printed(code: str, scan: _ShellScan) -> str:
    """Blank displayed text and record executable text from shell pipelines and substitutions."""
    mask, i = list(code), 0
    printed: list[tuple[int, ...]] = []
    while i < len(code):
        i = _commands(code, printed, i, "", scan, 0) + 1
    _blank(mask, printed)
    return "".join(mask)


def _directory_changes(code: str, scan: _ShellScan) -> Iterator[tuple[int, str]]:
    """Directory changes and subshell boundaries in source order.

    The outer scan skips quoted arguments. Scan the executable text of command substitutions
    too, with the scanner's existing nesting cap. A subshell inherits and restores its parent's directory.
    """
    changes = {(match.start(match.lastgroup), match.lastgroup) for match in _DIR_CHANGE.finditer(code)
               if match.lastgroup is not None}
    for start, (end, _) in scan.substitutions.items():
        dollar = code[start] == "$"
        body_start = start + (2 if dollar else 1)
        if not (body_start + 1 < end <= len(code)) or code[end - 1] != (")" if dollar else "`"):
            continue
        changes.add((body_start, "enter"))
        changes.add((end - 1, "leave"))
        changes.update((body_start + match.start("change"), "change")
                       for match in _DIR_CHANGE.finditer(code[body_start:end - 1]) if match.lastgroup == "change")
    yield from sorted(changes, key=lambda event: (event[0], event[1] != "enter"))


def _npx_installs(
    code: str, own: frozenset[str], scan: _ShellScan, track: tuple[list[int], list[str | None]],
    installs: list[tuple[int, str | None, set[str]]],
) -> Iterator[tuple[int, str, int, list[str]]]:
    """Apply the local-bin exemption before a directory change, outside shell script input."""
    changes = _directory_changes(code, scan) if own else iter(())
    change = next(changes, None)
    scripts = _SHELL_SCRIPT.finditer(code) if own else iter(())
    script = next(scripts, None)
    piped_text = iter(sorted(scan.piped_text)) if own else iter(())
    piped = next(piped_text, None)
    directories = [own]
    for m in NPX.finditer(code):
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
        packages = provided(track, m, installs)
        unpinned = _unpinned_npx(m.group(1), own=names, installed=packages)
        yield m.start(1), "npx", m.end(1), [f"npx {n}" for n in unpinned]


def _unpinned_at(code: str, own: frozenset[str] = frozenset()) -> list[tuple[int, str, int, list[str]]]:
    """``(offset in code, command, end of its arguments, ["pip name", ...])`` of each install command, with an empty
    list when all its packages are pinned. The offset is where the arguments begin, which folding a prefix
    (``ｕｖ pip``) does not move. The quoted text of an ``echo`` or ``printf`` is blanked first, in place, so no
    offset moves."""
    scan = _ShellScan()
    code = _without_printed(code, scan)
    installers = [(NPM, NPM_VALUE_OPTIONS, False), (PNPM, PNPM_VALUE_OPTIONS, True)]
    track = cwds(code)
    installs = []  # (offset, directory the packages land in or None, names)
    for pattern, options, pnpm in installers:
        for m in pattern.finditer(code):
            if not _installs(m.group(0)):
                continue
            base, here = cwd_at(track, m.start()), _installs_here(m.group(0), pnpm)
            target = None if here else _install_dir(m.group(0))
            root = target if target and target.startswith(("~", "$")) else None  # a root, as ``cd $P`` records it
            where = base if here else (root or (join_dir(base, target) if base and target else None))
            installs.append((m.end(), where, _installed_npm(m.group(1), options)))
    found = [(m.start(1), "pip", m.end(1), [f"pip {n}" for n in _unpinned_pip(m.group(1))]) for m in PIP.finditer(code)]
    found += [(m.start(1), "npm", m.end(1), [f"npm {n}" for n in _unpinned_npm(m.group(1))]) for m in NPM.finditer(code)]
    found += [(m.start(1), "pnpm", m.end(1), [f"pnpm {n}" for n in _unpinned_npm(m.group(1), PNPM_VALUE_OPTIONS)])
              for m in PNPM.finditer(code)]
    found += [(m.start(2), "pnpm", m.end(2), [f"pnpm {n}" for n in _unpinned_dlx(*m.groups())])
              for m in PNPM_DLX.finditer(code)]
    found.extend(_npx_installs(code, own, scan, track, installs))
    return found


def _ends_inside_url(reading: str, end: int) -> bool:
    """Whether the whitespace-delimited word of ``reading`` that holds index ``end`` is a URL: a fullwidth ``；``
    there is a URL character, not a separator."""
    start = max(reading.rfind(" ", 0, end), reading.rfind("\n", 0, end), reading.rfind("\t", 0, end)) + 1
    stop = min((i for i in (reading.find(c, end) for c in " \n\t") if i >= 0), default=len(reading))
    return "://" in reading[start:stop]


def _cut_sentences(item: str) -> str:
    """``item`` with a newline for each ``,``, ``.``, ``!`` or ``?`` that ends a word and is outside quotes: a comma
    in a quoted requirement (``'a>=2, <3'``) does not end the command. A quote opens after whitespace or ``=``
    only, so the apostrophe of ``isn't`` opens none."""
    out: list[str] = []
    quote = ""
    for i, c in enumerate(item):
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"" and (i == 0 or item[i - 1] in " \t\n="):
            quote = c
        elif (c in ",.!?" and i > 0 and not item[i - 1].isspace() and item[i + 1:i + 2] in ("", " ", "\t", "\n", "\r")
              and not (c == "." and item[i - 1] in "./")):  # the dot of a path (``..``, ``../..``) ends nothing
            c = "\n"
        out.append(c)
    return "".join(out)


def _json_text(text: str) -> str:
    """The strings of a JSON file, one per line, each cut where a sentence ends (``, `` or ``. ``): the commands
    in them end there, so a sentence after ``pip install pkg,`` is not read as packages (#969). Text that is not
    JSON is returned as it is."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):  # a file nested deeper than the parser's limit is read as text
        return text
    lines: list[str] = []
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            lines += [_cut_sentences(item), BLOCK_END]  # a quote one string opens never closes in the next
        elif isinstance(item, dict):
            stack += [*item.values(), *item.keys()]
        elif isinstance(item, list):
            stack += item
    return "\n".join(reversed(lines))


def _unpinned_in_readings(text: str, markdown: bool, *, is_json: bool = False, own: frozenset[str] = frozenset()) -> list[str]:
    """The unpinned installs of a text, read as written and folded. The code is taken from the text as written,
    once, so folding cannot turn a character into a Markdown delimiter. A command found in several readings at the
    same place is counted once, with the packages of the most folded reading that finds it, even when that reading
    reads fewer arguments: it has ended the command at a fullwidth separator (a fullwidth ``＝＝`` that pins a package
    may be followed by one). The exception is a separator inside a URL word, which the earlier reading keeps. A command at another place is another install."""
    best: dict[tuple[int, str], tuple[int, list[str], str]] = {}
    for reading in readings(_code_text(_json_text(text) if is_json else text, markdown)):
        for offset, command, end, labels in _unpinned_at(reading, own):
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


def _is_skill_dir(path: Path) -> bool:
    """Whether a directory holds a SKILL.md of its own. One it cannot read is not one: the walk skips it."""
    try:
        return (path / "SKILL.md").is_file()
    except OSError:  # e.g. EACCES: is_file re-raises it, and the scan must not stop on a directory it cannot read
        return False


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
            if not d.startswith(".") and d not in VENDORED_DIR_NAMES and not _is_skill_dir(here / d)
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
