# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``path-missing``: a code span naming a bundled file the skill does not have.

A code span that names a file under one of the bundle folders (:data:`BUNDLE_DIRS`: ``scripts/``,
``references/``, ``assets/``, ``templates/``, ``examples/``, ``resources/``), alone or as a word of
a command (``python scripts/run.py``), is a ``warn`` in :mod:`dokimi.external.validate` when that
file is not in the skill directory. Only a path with a folder and a file name is read: a folder
(``assets/``), a flat name (``run.py``), a placeholder part (``scripts/<name>.py``, ``scripts/x.py``)
and a ``#anchor`` are not files to check, nor is a user's own ``*.local.md`` file. A repo-root path such as ``src/app.py`` names no bundled
file and is not read.
"""

from __future__ import annotations

import re
import shlex
from itertools import pairwise
from pathlib import Path
from typing import Optional

from dokimi.code_spans import LINE_BREAK, CodeSpan, iter_code_spans, replace_code_spans

from .paths import _exists, _in_checkout, _resolved
from .skill_markdown import labelled_paragraphs

SKILL_DIR_VAR = "${CLAUDE_SKILL_DIR}/"
# After a file, a line or a symbol (``run.py:42``, ``run.py:main``): read as the file's name.
LOCATION_SUFFIX_RE = re.compile(r":(?:\d+(?:[-:]\d+)?|[A-Za-z_]\w*)$")
# The folders a skill bundles files in: a code span naming a file under one of them is checked (``path-missing``).
BUNDLE_DIRS = ("scripts", "references", "assets", "templates", "examples", "resources")
# A list of paths written with no space between them (``scripts/a.py,scripts/b.py``): a ``,`` or ``;``
# that comes right before the next bundle folder. Any other comma or semicolon stays in the name.
SEPARATOR_RE = re.compile(
    r"[,;](?=(?:\./|" + re.escape(SKILL_DIR_VAR) + r")?(?:" + "|".join(BUNDLE_DIRS) + r")/)"
)
# A part that stands for a name the reader fills in, not a file (``scripts/x.py``, ``assets/xxx.png``).
PLACEHOLDER_PARTS = frozenset({"x", "xx", "xxx", "n/a", "na", "foo", "bar", "your-file", "...", "…"})
# A folder a template fills in (``assets/example/``). A file named ``example.py`` is a real name, so these are not stems.
PLACEHOLDER_FOLDERS = PLACEHOLDER_PARTS | {"example", "file", "filename", "name"}
# A file the user makes for their own machine (``secrets.local.md``): the skill names it, the bundle never has it.
USER_LOCAL_SUFFIX = ".local.md"

# Only the path right after the cue is an output or absent, also on the paragraph's next line (not after a heading).
# A negated output verb (``never generates``, ``Do not write``) declares nothing (external-content.md).
_NON_INPUT = re.compile(
    r"\b(?:(?:does not|doesn't) (?:ship|include|bundle)|(?:writes?|emits?|generates?)(?: advisory)?|"
    r"(?:write|save) (?:it |the result )?to)(?:[ \t]+|[ \t]*\r?\n[ \t]*(?:>[ \t]*)*)(?=`)", re.IGNORECASE,
)
# The negation may sit before a line break of the paragraph or more than one space (``never\ngenerates``).
_NEGATED = re.compile(r"(?:not|n't|\bnever|\bno longer)[ \t]*(?:\r?\n[ \t]*(?:>[ \t]*)*)?$", re.IGNORECASE)
_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)", re.MULTILINE)
_BARE_FILE = re.compile(r"(?:\./)?(?:" + "|".join(BUNDLE_DIRS) + r")/[\w./-]+\.\w+")


def mask_non_input_paths(text: str) -> str:
    """Blank a bare bundle path directly described as absent or as an output, keeping line numbers and Markdown delimiters.
    A code span stays on one line; the cue before it may end the line above (a soft line break)."""
    # mutation-ok[take-branch]: a text without a backtick has no code span to mask; the test only skips the work
    if "`" not in text:
        return text
    starts = {m.end() for m in _NON_INPUT.finditer(text)
              if not _NEGATED.search(text, max(0, m.start() - 40), m.start())
              and ("\n" not in m.group() or not _HEADING.match(text, text.rfind("\n", 0, m.start()) + 1))}
    if not starts:
        return text

    def mask(span: CodeSpan) -> str:
        if span.start() in starts and _BARE_FILE.fullmatch(span.group(2)):
            return span.group(1) + " " * len(span.group(2)) + span.group(1)
        return span.group()

    return replace_code_spans(text, mask, stop=LINE_BREAK, not_after="\\")


def _bundle_path(word: str, anchor: bool = True) -> Optional[str]:
    """The skill-relative file a code span word names under a bundle folder, or None.

    ``word`` is one word of a code span (:func:`_words` has taken the quotes and the shell operators
    away), with a trailing ``,;:.)`` taken away; an option's value follows its last ``=``. The part
    after ``#`` is an anchor and is dropped unless ``anchor`` is false (``assets/logo#dark.svg``).
    None for a word outside :data:`BUNDLE_DIRS`, a folder (a trailing ``/`` or no file extension),
    a placeholder part, a template variable, or a user-local ``*.local.md`` file.
    """
    text = word.lstrip("(").rstrip(",;:.)").strip("'\"").rstrip(",;:.)")
    if text.startswith("-") and "=" in text:  # an option's value: --config=scripts/x.yaml
        text = text.rsplit("=", 1)[1].strip("'\"")
    if text.startswith("./"):
        text = text[2:]
    if text.startswith(SKILL_DIR_VAR):
        text = text[len(SKILL_DIR_VAR) :]
    if anchor:
        text = text.split("#", 1)[0]
    text = LOCATION_SUFFIX_RE.sub("", text)
    if not text or text.endswith("/") or any(c in text for c in "${}<>*?[]|=") or "://" in text:
        return None
    parts = text.split("/")
    if len(parts) < 2 or parts[0] not in BUNDLE_DIRS or any(not p or p in (".", "..") for p in parts):
        return None
    stem, dot, ext = parts[-1].rpartition(".")
    if not dot or not stem or not ext.isalnum():
        return None  # no file extension: read as a folder or a command name
    if any(p.lower() in PLACEHOLDER_FOLDERS for p in parts[1:-1]) or stem.lower() in PLACEHOLDER_PARTS:
        return None
    if parts[-1].lower().endswith(USER_LOCAL_SUFFIX):
        return None  # the user's own file (secrets.local.md), which the skill tells the user to create
    return text


# The shell operators a tokenizer splits off (``run.py|tee``, ``run.py>out``, ``run.py&``); a quoted one stays in its word.
_OPERATORS = ";|<>&"
# A backslash before one of these is a shell escape, swapped for a placeholder before the tokenizer so
# an escaped ``,`` or ``;`` does not split. Any other backslash is a character of the name (``scripts/a\b.py``).
_ESCAPED = {",": "\x01", ";": "\x02", '"': "\x03", "'": "\x04", " ": "\x05", "\\": "\x06"}
# A single-quoted string is literal (a backslash in it is a character), so only an escape outside one is swapped.
# A double-quoted string is matched whole too, so an apostrophe in it does not open a single-quoted one.
_ESCAPE_RE = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\([,;"' ])""")
# Inside double quotes a shell escapes only ``"`` and ``\`` of these (and ``$``, a backtick, a newline, which are no name); the rest keeps its backslash.
_INNER_ESCAPE_RE = re.compile(r"""\\(["\\])""")


def _restore(part: str) -> str:
    for char, placeholder in _ESCAPED.items():
        part = part.replace(placeholder, char)
    return part


def _words(span: str) -> list[str]:
    """The words of a code span as a shell reads them: a quoted argument is one word, and an escaped ``,`` ``;`` quote or space is a character of it.

    The shell tokenizer runs first, with quotes (``"a\\"b,c.svg"``) and no backslash escapes of its own
    (``scripts/a\\b.py`` keeps its backslash), and a shell operator (``;``, ``|``, ``<``, ``>``, ``&``) is a separator as in the shell (``run.py;echo``), unless quoted.
    Then a word is split where a unescaped ``,`` or ``;`` comes before a bundle folder (``scripts/a.py,scripts/b.py``),
    which also splits a list inside quotes. A span whose quotes do not balance is split on whitespace.
    """
    def swap(m: re.Match) -> str:
        if m.group(1):
            return _ESCAPED[m.group(1)]
        if m.group(0).startswith('"'):
            return _INNER_ESCAPE_RE.sub(lambda i: _ESCAPED[i.group(1)], m.group(0))
        return m.group(0)

    protected = _ESCAPE_RE.sub(swap, span)
    try:
        lexer = shlex.shlex(protected, posix=True, punctuation_chars=_OPERATORS)
        lexer.whitespace_split = True
        lexer.commenters = ""
        lexer.escape = ""
        words = [word for word in lexer if not set(word) <= set(_OPERATORS)]
    except ValueError:
        words = re.sub(f"[{re.escape(_OPERATORS)}]", " ", protected).split()
    return [_restore(part) for word in words for part in SEPARATOR_RE.split(word) if part]


def _missing(skill_dir: Path, text: str, real_dir: Path) -> bool:
    """Whether the skill has no file ``text``. A name that resolves outside the skill is not read, so it is not missing."""
    target = _resolved(skill_dir / text)
    return target is not None and target.is_relative_to(real_dir) and not _exists(target)


def path_missing(
    spans: list[str], skill_dir: Path, source_root: Path, real_dir: Path, linked: frozenset[str] = frozenset()
) -> list[str]:
    """The ``path-missing`` message for each code span word that names a bundled file the skill does not have.

    A note is added when the file exists from the catalog root: the skill works from a checkout of
    its repository only, not once it is installed alone. A path that is also a link target of the
    body (``linked``) is the link's finding, not a second one.
    """
    findings: list[str] = []
    seen: set[str] = set()
    for raw in spans:
        whole = raw.strip()
        if " " in whole and not any(q in whole for q in "'\""):
            text = _bundle_path(whole)
            if text is not None and not _missing(skill_dir, text, real_dir):
                continue  # a path with a space in its name that the skill has, read as one path
        for word in _words(raw):
            if "#" in word:  # a ``#`` in a quoted name is a character of it: the whole name first, then the anchor cut
                whole_name = _bundle_path(word, anchor=False)
                if whole_name is not None and not _missing(skill_dir, whole_name, real_dir):
                    continue
            text = _bundle_path(word)
            if text is None or text in seen or text in linked:
                continue
            seen.add(text)
            if not _missing(skill_dir, text, real_dir):
                continue  # an existing file is fine; a symlink out of the skill is not followed
            rooted = _in_checkout(source_root / text, source_root)
            from_root = (
                " (it exists from the catalog root: the skill works only from a checkout of its repository)"
                if rooted is not None and _exists(rooted)
                else ""
            )
            findings.append(
                f"{text!r} (in {raw!r}) names no file in the skill directory{from_root}; add the file or fix the path"
            )
    return findings


_SIBLING_OWNER = re.compile(r"\s+skill(?:[’']s|\s*,\s+its)\s+", re.I)
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _sibling_file(skill_dir: Path, root: Path, owner: str, ref: str) -> tuple[bool, Optional[Path]]:
    """Whether ``owner`` is a verified in-checkout sibling skill, and the target it holds for ``ref`` (None when the
    target leaves the sibling's folder, as a symlink out of it does: it is not followed, and it is no file there)."""
    if len(owner) > 64 or not _SKILL_NAME.fullmatch(owner) or not _BARE_FILE.fullmatch(ref) or not _bundle_path(ref):
        return False, None
    sibling = _in_checkout(skill_dir.parent / owner, root)
    if sibling is None:
        return False, None
    marker = _in_checkout(sibling / "SKILL.md", sibling)
    if marker is None or not marker.is_file():
        return False, None
    return True, _in_checkout(sibling / ref, sibling)


def sibling_input_paths(view: list[tuple[int, str]], skill_dir: Path, root: Path) -> list[tuple[int, str]]:
    """Remove explicitly sibling-owned file spans from the local check and return missing sibling files by line.

    The owner and the path may be on two lines of one paragraph. A span in the label of a link to a URL describes
    that link and names no file, so it is neither removed nor checked."""
    missing: dict[tuple[str, str], tuple[int, str]] = {}
    for first, paragraph, labels in labelled_paragraphs([line for _, line in view]):
        if "skill" not in paragraph.lower():
            # mutation-ok[delete-statement]: a fast path; an owner needs the word "skill" after it
            continue
        pieces: list[str] = []
        end = 0
        for owner, path in pairwise(iter_code_spans(paragraph, not_after="\\")):
            if not _SIBLING_OWNER.fullmatch(paragraph[owner.end():path.start()]):
                continue
            if any(a <= owner.start() < b or a <= path.start() < b for a, b in labels):
                continue
            name, ref = owner.group(2), path.group(2)
            verified, target = _sibling_file(skill_dir, root, name, ref)
            if not verified:
                continue
            pieces.append(paragraph[end:path.start()])
            # mutation-ok[delete-statement,swap-addsub]: the blank only keeps the text's length; spans are read from text, not columns
            pieces.append(" " * (path.end() - path.start()))
            end = path.end()
            if target is None or not _exists(target):
                number = view[first + paragraph.count("\n", 0, path.start())][0]
                missing.setdefault((name, ref), (number, f"{ref!r} names no file in the referenced sibling skill {name!r}; fix the path"))
        if pieces:
            blanked = ("".join(pieces) + paragraph[end:]).split("\n")
            for offset, line in enumerate(blanked):
                view[first + offset] = (view[first + offset][0], line)
    return list(missing.values())
