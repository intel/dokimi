# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``bundle-file-unreferenced``: bundled scripts and documents that ``SKILL.md`` never names.

An agent reads ``SKILL.md`` and opens the files it names; a bundled file no document points it at is
not named anywhere (a script may still run it, which this check does not read). One ``warn`` per skill in :mod:`dokimi.external.validate`,
with the count and the first :data:`EXAMPLES_SHOWN` paths; a ``note`` when the search cannot see every name.

Only code and documents count (:data:`COUNTED_SUFFIXES`): data, images and fonts are read by the
scripts, not by the agent. A file is named when ``SKILL.md`` holds its path relative to the skill,
its file name, or the path of a folder above it named alone (``references/`` covers every file under
it; ``references/a.md`` covers only ``a.md``), case ignored; a named document is read too, so the
files it names count as named, unless it is a changelog, contributing or notice file, which names
nothing here. Licence, readme and changelog files, a translation of ``SKILL.md`` at the root (``SKILL.ru.md``), ``AGENTS.md``, ``__init__.py`` and other
``_``-prefixed helpers, tests, hidden and vendored folders, and a nested skill's folder are left out
of the count; a document in a test or hidden folder that ``SKILL.md`` names is still read. A skill at
the root of a scanned checkout is not checked, since its bundle is the rest of that checkout.
"""

from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Optional

from dokimi.skills.loader import VENDORED_DIR_NAMES

from .skill_folder import holds_skill_md
from .skill_markdown import outside_fences

COUNTED_SUFFIXES = frozenset(
    {".py", ".sh", ".bash", ".zsh", ".ps1", ".js", ".mjs", ".cjs", ".ts", ".rb", ".md", ".mdx", ".txt"}
)
# Files no agent is meant to open for the task: licence and project paperwork, package markers.
SKIPPED_STEMS = frozenset({"license", "licence", "readme", "changelog", "notice", "copying", "authors", "contributing"})
SKIPPED_NAMES = frozenset({"__init__.py", "conftest.py", "requirements.txt", "agents.md", "claude.md"})
# A report's first heading names it (``# Benchmark results``, ``## Evaluation summary: June``); a procedure's section
# ``## Benchmark results format`` under ``# Running the benchmarks`` does not.
ATX_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*")
REPORT_TITLE = re.compile(r"(?:evaluation|benchmark) (?:report|results|metadata|summary)(?:\s*(?:[:(\u2014\u2013-]|for\b|of\b).*)?", re.I)
SKIPPED_DIRS = frozenset({"tests", "test", "__tests__", "evals"})
TEST_STEM = re.compile(r"test_.*|.*_test|.*\.(?:test|spec)")  # test_build.py, build_test.py, build.test.js
# A root translation of SKILL.md (SKILL.ru.md, SKILL.zh-CN.md) holds the same instructions: no file to browse to.
# ``skill.<ISO 639-1 code>``, then at most two subtags (``zh-CN``, ``pt_BR``); ``SKILL.db.md`` is not one.
LANGUAGE_CODES = frozenset(
    """
    aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv cy da
    de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz
    ia id ie ig ii ik io is it iu ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln
    lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om or os pa pi
    pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw ta te tg th ti
    tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu
    """.split()
)
# A subtag is a script (Hant, Latn: Title case), a region (two letters) or a number; a lowercase word is not one.
LOCALIZED_SKILL = re.compile(r"skill\.([a-z]{2})(?:[-_](?:(?-i:[A-Z][a-z]{3})|[a-z]{2}|[0-9]{3})){0,2}\.md", re.I)


def _is_localized_skill(name: str) -> bool:
    match = LOCALIZED_SKILL.fullmatch(name)
    return match is not None and match.group(1).lower() in LANGUAGE_CODES


_SETEXT = re.compile(r" {0,3}(?:=+|-+)[ \t]*")


def _first_heading(lines: list[str]) -> str | None:
    """The text of the first heading a reader sees: ATX (``# Title``) or setext (the paragraph over ``===``, all its
    lines), outside HTML comments (CommonMark §4.2, §4.3, §4.6)."""
    comment = False
    paragraph: list[str] = []  # the lines a setext underline would make a heading
    for line in lines:
        if comment or line.lstrip().startswith("<!--"):
            comment = "-->" not in line[line.find("<!--") + 4 if not comment else 0 :]
            paragraph = []
            continue
        if atx := ATX_HEADING.fullmatch(line):
            return atx.group(2) or ""
        if paragraph and _SETEXT.fullmatch(line):
            return " ".join(part.strip() for part in paragraph)
        indented = len(line) - len(line.lstrip(" ")) >= 4 and not paragraph  # an indented code block opens no paragraph
        paragraph = paragraph + [line] if line.strip() and not indented else []
    return None


def _root_paperwork(path: Path) -> bool:
    name = path.name.lower()
    if name == "benchmark.md":
        first = _first_heading(outside_fences(_read_doc(path) or ""))
        return first is not None and REPORT_TITLE.fullmatch(first) is not None
    return name == "skill-card.md" or _is_localized_skill(path.name)


WALK_MAX_FILES = 2000  # a skill with more files is a checkout, not a bundle: it is not checked
EXAMPLES_SHOWN = 3
DOC_SUFFIXES = frozenset({".md", ".mdx", ".txt"})
DOC_MAX_BYTES = 1024 * 1024  # a named document past this is truncated: it is not read, so no claim is made
DOCS_READ_MAX = 50
# Why the search cannot see every name: the note says it, and no count is given.
SEARCH_OVER_CAP = f"the bundle has over {WALK_MAX_FILES} files"
SEARCH_READ_CAP = f"more than {DOCS_READ_MAX} named documents"
SEARCH_UNLISTED = "a folder cannot be listed"
SEARCH_UNREADABLE = "a named document is not UTF-8, a symlink or a FIFO"
# Documents whose text names no file the agent needs for the task: a changelog or a notice that mentions a script does not.
NON_REFERENCE_STEMS = frozenset({"changelog", "contributing", "notice"})
# The destination of an inline folder link (``[x](scripts/)``): its folder is in ``links``, so the text is no mention.
_FOLDER_DEST = re.compile(
    r"\]\((?:[^)\]\n/]|/(?![#?)]))*/(?:[#?][^)\]\n]*)?\)"  # ``[x](scripts/)``, ``[x](scripts/#part)``
    r"|\]\(\s*<?(?:[^)\]\s<>/]|/(?![#?)>\s]))*/(?:[#?][^)\]\s<>]*)?>?(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"  # with a title, or in <...>
    r"|^\s{0,3}\[[^\]\n]+\]:\s*<?(?:[^\s<>/]|/(?![#?\s>]|$))*/(?:[#?][^\s<>]*)?>?(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?[ \t]*$",  # a reference definition ``[x]: scripts/``
    re.MULTILINE,
)
SKILL_ROOT_LINK = "${claude_skill_dir}/"  # lowercased: a link through it names a file from the skill root
# A path prefix that names the skill root or the current folder: ``./scripts/``, ``${CLAUDE_SKILL_DIR}/scripts/``. A ``../`` leaves the skill, so it stays.
_PATH_PREFIX = re.compile(r"(?<![\w.-])(?:\$\{claude_skill_dir\}/|\./)")
# A backslash before ``_``, ``*``, ``~``, a space or ``;`` may escape it (``my\_script.py``); see :func:`_matchable`.
_ESCAPED = re.compile(r"\\([_*~ ;])")


def _walk(skill_dir: Path, *, counted: bool, failed: list[OSError]) -> list[str]:
    """The files under ``skill_dir`` an agent may open, relative and sorted, at most :data:`WALK_MAX_FILES` + 1.

    One more than the cap tells the caller the bundle is over it. Past the cap the walk goes on
    without collecting, since a stopped ``os.walk`` leaves its directory handles open.

    ``counted``: the files the warning counts. Otherwise every document, the skipped ones too (a
    readme that names a script leads the agent to it). A folder that cannot be listed is added to ``failed``.
    """
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(skill_dir, onerror=failed.append):
        here = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in VENDORED_DIR_NAMES and not holds_skill_md(here / d)
            and (not counted or (not d.startswith(".") and d.lower() not in SKIPPED_DIRS))
        )
        for name in sorted(filenames):
            if len(found) > WALK_MAX_FILES:
                continue
            stem, suffix = os.path.splitext(name)
            if (
                (counted and name.startswith("."))  # a hidden file is no counted file; a document may be one
                or suffix.lower() not in COUNTED_SUFFIXES
                or (here == skill_dir and name == "SKILL.md")
                or (counted and (
                    (here == skill_dir and _root_paperwork(here / name))
                    or name.startswith("_")  # a private helper (``_common.py``) scripts import
                    or stem.lower() in SKIPPED_STEMS
                    or name.lower() in SKIPPED_NAMES
                    or TEST_STEM.fullmatch(stem.lower())
                ))
            ):
                continue
            found.append((here / name).relative_to(skill_dir).as_posix())
    return sorted(found)  # path order: os.walk yields a folder's files before its subfolders'


_WORD = re.compile(r"\w")


def _mentions(needle: str, text: str, before: str) -> bool:
    """Whether ``needle`` occurs in ``text`` as a whole path or file name: not preceded by a word character or a
    character of ``before``, and not followed by a word character, ``-``, or a dot and a word character (so
    ``build.py`` is not a part of ``rebuild.py``, and does not name ``build.py.bak``).

    A search with ``str.find`` per occurrence, not a regex over the whole text for each candidate: a bundle's
    documents can be megabytes long.
    """
    i = text.find(needle)
    while i != -1:
        end = i + len(needle)
        after = text[end:end + 1]
        if (i == 0 or not (_WORD.match(text[i - 1]) or text[i - 1] in before)) and not (
            _WORD.match(after) or after == "-" or (after == "." and _WORD.match(text[end + 1:end + 2]))
        ):
            return True
        i = text.find(needle, i + 1)
    return False


def _target(folder: str, link: str) -> str:
    """The lowercased path, from the skill root, that a link in a document in ``folder`` names.

    A link through ``${CLAUDE_SKILL_DIR}/`` is from the skill root whatever the document's folder.
    """
    if link.lower().startswith(SKILL_ROOT_LINK):
        link, folder = link[len(SKILL_ROOT_LINK):], "."
    return posixpath.normpath(posixpath.join(folder, link)).lower()


_RUN = re.compile(r"[\w.-]+")  # a file name is a run of these, or the start of one up to a dot


class _Mentions:
    """The file names one text mentions, found in one pass over it: a search of a megabyte text per candidate is
    quadratic. ``names`` are the file names asked about; a file name that is not made of :data:`_RUN` characters
    is searched with :func:`_mentions`, and so is every folder name.
    """

    def __init__(self, text: str, names: set[str]):
        self.text = text
        self.found: set[str] = set()
        self.folders: dict[str, bool] = {}
        longest = max(map(len, names), default=0)  # a dot past it cannot end a name: a run of dots stays linear
        for run in set(_RUN.findall(text)):  # a name is a run, or a run up to a dot that no word character follows
            if run in names:
                self.found.add(run)
            dot = run.find(".")
            while dot != -1 and dot <= longest:
                if dot + 1 == len(run) or not _WORD.match(run[dot + 1]):
                    if run[:dot] in names:
                        self.found.add(run[:dot])
                dot = run.find(".", dot + 1)

    def file(self, name: str) -> bool:
        if _RUN.fullmatch(name) is None:
            return _mentions(name, self.text, ".-")
        return name in self.found

    def folder(self, needle: str) -> bool:
        if needle not in self.folders:
            self.folders[needle] = _mentions(needle, self.text, "./-")
        return self.folders[needle]


def _named(rel: str, mentions: _Mentions, links: set[str]) -> bool:
    """Whether the text names the file ``rel``: its file name, or a folder above it named alone. A link to the
    skill root (``./``) names every file.

    Case is ignored (``FORMS.md`` names ``forms.md``). ``links`` are the link destinations of
    ``SKILL.md`` and of the documents read so far, as files from the skill root (escapes and
    percent-encoding decoded), lowercased. A name that is in the path (``scripts/a.py``) is in the file name too.
    """
    parts = rel.lower().split("/")
    if "." in links or "/".join(parts) in links or any("/".join(parts[:i]) in links for i in range(1, len(parts))):
        return True  # a link to the file, or a folder link to an ancestor
    if mentions.file(parts[-1]):
        return True
    # A folder named alone (``references/``), not as the start of another file's path (``scripts/a.py``).
    return any(mentions.folder("/".join(parts[:i]) + "/") for i in range(1, len(parts)))


_RELATIVE = re.compile(r"(?<![\w./-])((?:\.\.?/)+)")


def _from_folder(text: str, folder: str) -> str:
    """``text`` with its ``./`` and ``../`` paths resolved from the skill root, for a document in ``folder``.

    In ``references/guide.md`` the words ``./scripts/`` name ``references/scripts/``, not the root's.
    """
    if folder == ".":
        return text

    def resolve(match: re.Match[str]) -> str:
        base = folder
        for part in match.group(1).split("/")[:-1]:
            if part == "..":
                if base == ".":
                    return match.group(0)  # above the skill root: outside the skill, names nothing
                base = posixpath.dirname(base) or "."
        return "" if base == "." else base + "/"

    return _RELATIVE.sub(resolve, text)


def _matchable(text: str, folder: str = ".") -> str:
    """The text the names are looked up in, for a document in ``folder``: folder link destinations and the
    ``./``-style prefixes dropped.

    A folder destination is in ``links`` as its folder, so ``[scripts](scripts/)`` in a nested document
    does not name the skill-root ``scripts/``; ``./scripts/`` and ``${CLAUDE_SKILL_DIR}/scripts/`` in
    the text name ``scripts/``. A file's name in a destination still names it, as in the text. A backslash
    is read as a path separator, as a document written on Windows has it (``scripts\\``); before ``_``, ``*``, ``~``,
    a space or ``;`` it is also read as an escape (``my\\_script.py``, ``my\\ run.py``), and a name in either reading counts. After the folder
    links are dropped: ``[x](scripts\\)`` is no link (``\\)`` escapes the parenthesis), so it is a mention.
    """
    text = _FOLDER_DEST.sub("]", text)
    escaped = _ESCAPED.sub(r"\1", text).replace("\\", "/")  # my\_script.py names my_script.py
    separated = text.replace("\\", "/")  # scripts\_helper.py names scripts/_helper.py
    both = escaped if escaped == separated else escaped + "\n" + separated  # a name in either reading counts
    return _PATH_PREFIX.sub("", _from_folder(both, folder))


def _over_cap(path: Path) -> bool:
    """A named document past :data:`DOC_MAX_BYTES`: it is truncated, so its names are not read."""
    try:
        return (
            path.suffix.lower() in DOC_SUFFIXES and not path.is_symlink() and path.is_file()
            and path.stat().st_size > DOC_MAX_BYTES
        )
    except OSError:
        return False


def _read_doc(path: Path) -> Optional[str]:
    """The text of a named document: "" for a file that is not a document, None for a document that cannot be
    read (a symlink, a FIFO or another non-file, over :data:`DOC_MAX_BYTES`, not UTF-8), whose names are unknown."""
    if path.suffix.lower() not in DOC_SUFFIXES:
        return ""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > DOC_MAX_BYTES:  # a FIFO blocks the read
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _named_closure(
    skill_dir: Path,
    files: list[str],
    docs: list[str],
    text: str,
    linked: set[str],
    doc_links: Callable[[str], Iterable[Optional[str]]],
) -> tuple[set[str], str]:
    """The bundled files that ``SKILL.md`` or a document it names mentions, followed from there, and why the
    search was incomplete ("" when it was not): the document walk was truncated, a named document was past the
    read cap, or a named document could not be read (its names are unknown).

    ``text`` holds the names of ``SKILL.md``; ``linked`` the names of its links and of each document read. Each
    pass checks the candidates against the text not yet checked (``unseen``), and each document read adds to it.
    """
    named_files: set[str] = set()
    docs_read = 0
    incomplete = SEARCH_OVER_CAP if len(docs) > WALK_MAX_FILES else ""
    candidates = list(dict.fromkeys(files + docs))
    names = {rel.lower().rsplit("/", 1)[-1] for rel in candidates}
    unseen = text  # the text no candidate has been checked against yet: a candidate is only new against it
    while True:
        mentions = _Mentions(unseen, names)
        new = [rel for rel in candidates if rel not in named_files and _named(rel, mentions, linked)]
        if not new:
            break
        unseen = ""
        for rel in new:
            named_files.add(rel)
            if PurePosixPath(rel).stem.lower() in NON_REFERENCE_STEMS:
                continue
            if docs_read >= DOCS_READ_MAX:
                if PurePosixPath(rel).suffix.lower() in DOC_SUFFIXES:
                    incomplete = incomplete or SEARCH_READ_CAP
                continue
            if _over_cap(skill_dir / rel):  # truncated: the note names the file, and nothing is claimed
                incomplete = incomplete or (
                    f"{rel} is over the {DOC_MAX_BYTES // 1024} KiB read cap, so it was truncated "
                    "and its names are not read"
                )
                continue
            more = _read_doc(skill_dir / rel)
            if more is None:  # named, but its text cannot be read: what it names is unknown
                incomplete = incomplete or SEARCH_UNREADABLE
                continue
            if more:
                docs_read += 1
                folder = PurePosixPath(rel).parent.as_posix().lower()  # the text is lowercased: its folder must be too
                unseen += "\n" + _matchable(more.lower(), folder)
                # Only a root link in SKILL.md names every file: a root link in any other document names its target.
                linked.update(t for t in (_target(folder, link) for link in doc_links(more) if link) if t != ".")
    return named_files, incomplete


def unreferenced_check(
    skill_path: Path,
    links: Iterable[Optional[str]],
    *,
    at_root: bool,
    doc_links: Callable[[str], Iterable[Optional[str]]],
) -> tuple[Optional[str], Optional[str]]:
    """``(message, note)`` for the skill whose ``SKILL.md`` is ``skill_path``: the ``bundle-file-unreferenced``
    message, or None; and the note that the check did not run, with its reason, or None.

    ``links``: the files its Markdown links name (None for a link that names no file). ``doc_links``
    gives the same for the Markdown of a document. A document ``SKILL.md`` names is read too, and so
    on from there (at most :data:`DOCS_READ_MAX`): a script that only ``forms.md`` names is still
    found by an agent that follows ``SKILL.md`` to ``forms.md``.
    """
    if at_root:
        return None, None
    try:
        text = _matchable(skill_path.read_text(encoding="utf-8").lower())
        failed: list[OSError] = []
        failed_docs: list[OSError] = []
        files = _walk(skill_path.parent, counted=True, failed=failed)
        docs = _walk(skill_path.parent, counted=False, failed=failed_docs)
    except (OSError, UnicodeDecodeError):
        return None, None
    if failed:  # a counted folder that cannot be listed: the file list is not known
        return None, _skipped(SEARCH_UNLISTED)
    if len(files) > WALK_MAX_FILES:  # a checkout, not a bundle: a partial list would be a wrong count
        return None, _skipped(SEARCH_OVER_CAP)
    linked = {_target(".", link) for link in links if link}
    named_files, incomplete = _named_closure(skill_path.parent, files, docs, text, linked, doc_links)
    if failed_docs:  # a folder that cannot be listed may hold the document that names a file
        incomplete = incomplete or SEARCH_UNLISTED
    missing = [rel for rel in files if rel not in named_files]
    if not missing:  # nothing unnamed: no count and nothing skipped
        return None, None
    if incomplete:  # a name the search cannot see may be the one a script relies on: claim nothing
        return None, _skipped(incomplete)
    shown = ", ".join(missing[:EXAMPLES_SHOWN]) + (", ..." if len(missing) > EXAMPLES_SHOWN else "")
    message = (
        f"{len(missing)} of {len(files)} bundled scripts and documents are never named in SKILL.md "
        f"or a document it names ({shown}); no document names them. Name each one "
        "where it is used, or remove it"
    )
    return message, None


def _skipped(reason: str) -> str:
    return (f"the bundled-file check did not count: {reason}; a name the search cannot see may be the one "
            "a script relies on")
