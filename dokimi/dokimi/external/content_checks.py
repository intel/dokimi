# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Token-free content checks on the text of a skill, run by :func:`dokimi.external.validate.review_skills`.

- ``legacy-model-id`` (warn): the text names a model ID its vendor has deprecated or retired. The IDs,
  their status and the vendor's replacement are in ``legacy_models.toml`` beside this module; its header
  says which page each vendor's rows were checked against and on which date.
- ``hidden-unicode`` (warn): a bidi control, a Unicode tag character, or a stray zero-width character.
  Each is reported with its line and codepoint. Exempt: a zero-width joiner (U+200C, U+200D) next to an
  emoji (U+2600 to U+27BF, U+1F000 to U+1FAFF) or in Arabic and Indic script (U+0600 to U+0DFF), and a byte
  order mark at the start of a file. A line with more than :data:`FILLERS_PER_LINE` blank fillers that are
  exempt beside Greek or Hangul reports all of them.

A hidden character that a double-quoted front matter value only holds after YAML decoding (``"\\u202e"``) is reported
too, with the key it sits at (#1334).

Scanned: ``SKILL.md`` and the text files beside it (``.md``, ``.py``, ``.json``, ``.bash``, ``.html``, ``.csv`` and the other
suffixes of :data:`TEXT_SUFFIXES`) in the skill
directory. Left out: hidden folders, the vendored and dependency folders of
:data:`dokimi.skills.loader.VENDORED_DIR_NAMES` (``site-packages``, ``node_modules``, ``.venv`` ...), folders
that hold another skill's ``SKILL.md`` (that skill is checked on its own), symlinks, and files that are not
regular (a FIFO, a socket, a device). A skill whose
``SKILL.md`` sits at the checkout root is checked on that file only: its directory is the whole repository.
"""

from __future__ import annotations

import functools
import os
import re
import tomllib
import unicodedata
from pathlib import Path

import yaml

from dokimi.skills import Skill
from dokimi.skills.loader import VENDORED_DIR_NAMES

from .lookalikes import fold, readings
from .unlisted import recorder

DATA_FILE = Path(__file__).with_name("legacy_models.toml")
TEXT_SUFFIXES = frozenset(
    {
        ".md", ".txt", ".rst", ".py", ".sh", ".js", ".ts", ".json", ".yaml", ".yml", ".toml",
        ".bash", ".zsh", ".ps1", ".mjs", ".tsx", ".html", ".xml", ".csv", ".jsonl", ".mdx", ".cfg", ".ini",
    }
)
MAX_BYTES = 1 << 20  # a bundled file over a megabyte is data, not instructions the model reads
REPORT_PER_FILE = 5  # hidden characters named per file; the rest are counted
FILLERS_PER_LINE = 3  # exempt U+034F, U+115F or U+1160 fillers a line may hold; more than that carries hidden bits (#1274)

BIDI_CONTROLS = frozenset(range(0x202A, 0x202F)) | frozenset(range(0x2066, 0x206A))
BIDI_MARKS = frozenset({0x200E, 0x200F, 0x061C})  # LRM, RLM, ALM: reported unless a right-to-left letter is beside them
TAG_CHARACTERS = frozenset(range(0xE0000, 0xE0080))
ZERO_WIDTH = frozenset({0x200B, 0x2060, 0xFEFF})  # a BOM is exempt at offset 0 (see _is_hidden)
SOFT_HYPHEN = 0x00AD
INVISIBLE_FORMAT = frozenset(range(0x2061, 0x2065)) | frozenset(range(0x206A, 0x2070))  # invisible operators, deprecated
VARIATION_SELECTORS = frozenset(range(0xFE00, 0xFE10)) | frozenset(range(0xE0100, 0xE01F0))
KEYCAP_BASES = frozenset("#*0123456789")  # an ASCII character a selector may follow (keycap sequences)
BLANK_FILLERS = frozenset({0x034F, 0x180E, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800})  # draw nothing
# Non-symbol, non-ASCII bases in Unicode emoji/emoji-variation-sequences.txt.
EMOJI_PRESENTATION_BASES = frozenset("‼⁉ℹ〰〽")
JOINERS = frozenset({0x200C, 0x200D})  # ZWNJ, ZWJ: exempt in emoji and Arabic or Indic text

Hit = tuple[str, str]  # (finding code, message)


@functools.lru_cache(maxsize=1)
def _legacy_index() -> tuple[re.Pattern, dict[str, dict], dict[str, str]]:
    """The pattern matching any listed ID as a whole token, the entry per ID, and the vendor source pages."""
    data = tomllib.loads(DATA_FILE.read_text(encoding="utf-8"))
    by_id: dict[str, dict] = {}
    for entry in data["model"]:
        for model_id in entry["ids"]:
            by_id[model_id] = entry
    # Longest first, so a listed ID that extends another (claude-sonnet-4-5-20250929) wins over its prefix.
    alternatives = "|".join(re.escape(m) for m in sorted(by_id, key=len, reverse=True))
    # Whole token, case-sensitive, ASCII neighbours only (CJK text has no spaces), not before a version step
    # ("gpt-4" in "gpt-4.1").
    pattern = re.compile(rf"(?<![A-Za-z0-9_.\-])(?:{alternatives})(?![A-Za-z0-9_\-]|\.[A-Za-z0-9])")
    return pattern, by_id, data["sources"]


def _legacy_message(where: str, line: int, model_id: str, entry: dict, sources: dict[str, str]) -> str:
    vendor, date, replacement = entry["vendor"], entry["date"], entry["replacement"]
    if entry["status"] == "retired":
        state = f"retired by {vendor}" + (f" on {date}" if date else "")
    else:
        state = f"deprecated by {vendor}" + (f", retires {date}" if date else "")
    advice = (
        f"if this text calls the model, use {replacement} (the vendor's replacement; check it is still served)"
        if replacement
        else f"the vendor names no replacement (see {sources[vendor]})"
    )
    return f"{where} line {line}: model ID {model_id!r} is {state}; {advice}"


# What a Markdown source puts inside an ID without changing what it reads as: a line break after a hyphen (with the
# quote markers and indentation of the next line) or before one, and backticks closed and reopened between two ID characters (#1298).
_ID_JOINS = re.compile(r"(?<=-)`*[ \t]*\r?\n[ \t>]*`*(?=[^\s>`])|(?<=[A-Za-z0-9_.])`*[ \t]*\r?\n[ \t>]*`*(?=-[A-Za-z0-9])|(?<=[A-Za-z0-9_.\-])`+(?=[A-Za-z0-9_.\-])")


def _joined(text: str) -> tuple[str, list[int]]:
    """``text`` with those joins removed, and for each of its characters the index in ``text`` it came from."""
    parts: list[str] = []
    origin: list[int] = []
    pos = 0
    for m in _ID_JOINS.finditer(text):
        parts.append(text[pos : m.start()])
        origin.extend(range(pos, m.start()))
        pos = m.end()
    parts.append(text[pos:])
    origin.extend(range(pos, len(text)))
    return "".join(parts), origin


def _js_bindings(where: str, text: str, matches: list[re.Match]) -> set[int]:
    """Offsets where a model-like word is a declared JS variable. Keep string literals and comments."""
    if not where.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx")):
        return set()
    # mutation-ok[drop-filter]: skips the lexer early; a declared name is an identifier, so the result is the same
    names = {m.group() for m in matches if m.group().isidentifier()}
    if not names:
        return set()

    from pygments.lexers.javascript import JavascriptLexer
    from pygments.token import Name

    declared = set(re.findall(r"\b(?:var|const|let)\s+([A-Za-z_$][\w$]*)", text)) & names
    if not declared:
        return set()
    return {i for i, token, value in JavascriptLexer().get_tokens_unprocessed(text)
            if token in Name and value in declared}


def _legacy_hits(where: str, text: str) -> list[Hit]:
    """One finding per listed ID per file, on its first line."""
    pattern, by_id, sources = _legacy_index()
    hits: list[Hit] = []
    seen: set[str] = set()
    # Every reading but the joined one has the length of the text, so the line is the line of the original.
    plain = [m for reading in readings(text) for m in pattern.finditer(reading)]
    found = [(m.start(), m.end(), m.group()) for m in plain]
    bindings = _js_bindings(where, text, plain)
    # Each reading again with the joins removed, its matches mapped back to the text; one counts only where the
    # letters-folded text (superscripts kept) ends the ID too: ``gpt-\n4.１`` is gpt-4.1, not gpt-4 (#1298).
    folded = fold(text, nfkc="letters")
    letters, letters_origin = _joined(folded)
    valid = {(letters_origin[m.start()], letters_origin[m.end() - 1] + 1) for m in pattern.finditer(letters)}
    # Where a join was removed, the ID goes on: an earlier match that ends there and is not valid is a piece
    # (``gpt-4``.1`` reads gpt-4.1, not gpt-4).
    join_at = {a + 1 for a, b in zip(letters_origin, letters_origin[1:], strict=False) if b != a + 1}
    # The pattern also looks one character past the ID (``.`` then a letter), so a join just after that dot counts.
    # Likewise where a join was removed just before it: ``prefix``gpt-4`` is one token, not gpt-4.
    join_to = {b for a, b in zip(letters_origin, letters_origin[1:], strict=False) if b != a + 1}
    # A line break that continues with a dash (``gpt-4\n-v`` reads gpt-4-v) cuts the ID short only where a different listed
    # ID overlaps it (``gpt-4\n-turbo``); any other join cuts it, as ``gpt-4``.1`` reads gpt-4.1.
    dash_at = {a + 1 for a, b in zip(letters_origin, letters_origin[1:], strict=False) if b != a + 1 and folded[b] == "-" and "\n" in text[a + 1 : b]}

    def _cut(span: tuple[int, int, str]) -> bool:
        if span[0] in join_to:
            return True
        if span[1] not in join_at and span[1] + 1 not in join_at:
            return False
        if span[1] in dash_at:
            return any(v != span[:2] and v[0] < span[1] and span[0] < v[1] for v in valid)
        return True

    found = [span for span in found if not _cut(span) or span[:2] in valid]
    for reading in readings(text):
        joined, origin = _joined(reading)
        if len(joined) != len(text):
            spans = [(origin[m.start()], origin[m.end() - 1] + 1, m.group()) for m in pattern.finditer(joined)]
            found += [span for span in spans if span[:2] in valid]
    end = 0
    # First occurrence first, whichever reading found it; of matches at one place the longest, and none inside it.
    for start, stop, model_id in sorted(found, key=lambda m: (m[0], -m[1])):
        if start < end or start in bindings:
            continue
        end = stop
        if model_id in seen:
            continue
        seen.add(model_id)
        line = text.count("\n", 0, start) + 1
        message = _legacy_message(where, line, model_id, by_id[model_id], sources)
        hits.append(("legacy-model-id", message))
    return hits


def _joiner_exempt(text: str, index: int) -> bool:
    """A ZWJ or ZWNJ is expected when a neighbour is an emoji or symbol, or Arabic or Indic script."""
    for j in (index - 1, index + 1):
        if 0 <= j < len(text):
            cp = ord(text[j])
            if 0x2600 <= cp <= 0x27BF or 0x1F000 <= cp <= 0x1FAFF or 0x0600 <= cp <= 0x0DFF:
                return True
    return False


def _bidi_mark_exempt(text: str) -> set[int]:
    """Indexes of the LRM, RLM and ALM expected next to a right-to-left letter (Hebrew, Arabic), where it orders
    the text. Two linear passes record the class of the nearest letter on each side within the line, past
    neutrals, digits and other bidi marks. A character of class R or AL that is not a letter (a Hebrew
    punctuation mark such as U+05BE) is passed over like any other neutral."""
    marks = [i for i, ch in enumerate(text) if ord(ch) in BIDI_MARKS]
    if not marks:
        return set()
    exempt: set[int] = set()
    for order in (range(len(text)), range(len(text) - 1, -1, -1)):
        nearest = ""
        for i in order:
            ch = text[i]
            if ch == "\n":
                nearest = ""
            elif ord(ch) in BIDI_MARKS:
                if nearest in ("R", "AL"):
                    exempt.add(i)
            else:
                cls = unicodedata.bidirectional(ch)
                if cls in ("L", "R", "AL") and unicodedata.category(ch).startswith("L"):
                    nearest = cls
    return exempt


def _selector_stray(text: str, index: int) -> bool:
    """A variation selector at the start, after another selector, or after a base that takes none: ASCII that is not
    a keycap base, or a non-ASCII base outside the supported symbol, ideograph and emoji sequences."""
    if index == 0 or ord(text[index - 1]) in VARIATION_SELECTORS:
        return True
    before = text[index - 1]
    if before in EMOJI_PRESENTATION_BASES:
        return text[index] not in "\ufe0e\ufe0f"
    if before.isascii():
        return before not in KEYCAP_BASES
    return not (unicodedata.category(before).startswith("S") or unicodedata.name(before, "").startswith("CJK"))


def _is_hangul(cp: int) -> bool:
    """Jamo, compatibility jamo, Extended-A jamo, syllables with Extended-B jamo, and halfwidth Hangul."""
    return 0x1100 <= cp <= 0x11FF or 0x3130 <= cp <= 0x318F or 0xA960 <= cp <= 0xA97F or 0xAC00 <= cp <= 0xD7FF or 0xFFA0 <= cp <= 0xFFDC


def _braille_runs(text: str) -> dict[int, tuple[int, int]]:
    """Index of each U+2800 -> ``(start, end)`` of the run of U+2800 it is in, found in one pass."""
    runs: dict[int, tuple[int, int]] = {}
    i = 0
    while i < len(text):
        if text[i] != "\u2800":
            i += 1
            continue
        j = i
        while j < len(text) and text[j] == "\u2800":
            j += 1
        runs.update(dict.fromkeys(range(i, j), (i, j)))
        i = j
    return runs


def _filler_exempt(text: str, index: int, runs: dict[int, tuple[int, int]] | None = None) -> bool:
    """U+034F, U+115F, U+1160 and U+2800 are text in Greek or other non-ASCII script, Hangul and Braille."""
    cp = ord(text[index])
    near = [ord(text[j]) for j in (index - 1, index + 1) if 0 <= j < len(text) and ord(text[j]) not in BLANK_FILLERS]
    if cp == 0x2800:  # a run of blank patterns is Braille when a pattern borders it
        start, end = (runs or _braille_runs(text))[index]
        near += [ord(text[j]) for j in (start - 1, end) if 0 <= j < len(text)]
    if cp in (0x115F, 0x1160):
        return any(_is_hangul(n) for n in near)
    if cp == 0x2800:
        return any(0x2800 <= n <= 0x28FF for n in near)
    if cp == 0x034F:
        return any(n > 0x7F and unicodedata.category(chr(n))[0] in "LM" for n in near)
    return False


def _is_hidden(text: str, index: int, bidi_exempt: set[int], runs: dict[int, tuple[int, int]]) -> bool:
    cp = ord(text[index])
    if cp == SOFT_HYPHEN or cp in INVISIBLE_FORMAT:
        return True
    if cp in VARIATION_SELECTORS:
        return _selector_stray(text, index)
    if cp in BLANK_FILLERS:
        return not _filler_exempt(text, index, runs)
    if cp in BIDI_MARKS:
        return index not in bidi_exempt
    if cp in BIDI_CONTROLS or cp in TAG_CHARACTERS:
        return True
    if cp == 0xFEFF:
        return index != 0  # a BOM at the start of a file is expected
    if cp in ZERO_WIDTH:
        return True
    if cp in JOINERS:
        return not _joiner_exempt(text, index)
    return False


def _hidden_indices(text: str) -> list[int]:
    """Indexes of the hidden characters of ``text``: each hidden one, and every filler of a line that holds
    more than :data:`FILLERS_PER_LINE` exempt ones."""
    bidi_exempt = _bidi_mark_exempt(text)
    runs = _braille_runs(text)
    found = [i for i in range(len(text)) if _is_hidden(text, i, bidi_exempt, runs)]
    kept: dict[int, list[int]] = {}  # line number -> fillers exempt as script text (not Braille: a run of blanks is normal)
    line_no = 0
    for i, ch in enumerate(text):
        if ch == "\n":
            line_no += 1
        elif ord(ch) in (0x034F, 0x115F, 0x1160) and _filler_exempt(text, i):
            kept.setdefault(line_no, []).append(i)
    return sorted(found + [i for run in kept.values() if len(run) > FILLERS_PER_LINE for i in run])


def _hidden_hits(where: str, text: str, decoded: list[tuple[str, str]] | None = None) -> list[Hit]:
    """The hidden characters of ``text``, then the ``(key, character)`` pairs its front matter only holds once
    decoded: five per file are named, literal ones first, and one count covers the rest (#1341)."""
    found = _hidden_indices(text)
    decoded = decoded or []
    hits: list[Hit] = []
    for index in found[:REPORT_PER_FILE]:
        ch = text[index]
        line = text.count("\n", 0, index) + 1
        name = unicodedata.name(ch, "unnamed")
        hits.append(
            (
                "hidden-unicode",
                f"{where} line {line}: U+{ord(ch):04X} {name} can hide text from a reader; remove it",
            )
        )
    for path, ch in decoded[: REPORT_PER_FILE - len(hits)]:
        name = unicodedata.name(ch, "unnamed")
        hits.append(
            (
                "hidden-unicode",
                f"SKILL.md front matter {_printable(path)}: U+{ord(ch):04X} {name} written as an escape can hide text "
                "from a reader; remove it",
            )
        )
    rest = len(found) + len(decoded) - len(hits)
    if rest:
        label = where if len(found) > REPORT_PER_FILE else "SKILL.md front matter"  # the place of what is not listed
        hits.append(("hidden-unicode", f"{label}: {rest} more hidden characters not listed"))
    return hits


def _front_matter_source(text: str) -> str:
    """The lines between the opening and closing ``---`` of ``text``, as the loader reads them."""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].rstrip() != "---":
        return ""
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            return "\n".join(lines[1:end])
    return ""


def _scalar_nodes(node: yaml.Node, path: str = "", seen: set[int] | None = None):
    """Each scalar node of a composed front matter, keys included, once, with the key path it sits at.

    An alias gives the same node again; it is visited once, so one that holds itself ends the walk.
    """
    seen = set() if seen is None else seen
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, yaml.ScalarNode):
        yield path, node
    elif isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            name = f"{path}.{key.value}" if path else str(getattr(key, "value", ""))
            yield from _scalar_nodes(key, name, seen)
            yield from _scalar_nodes(value, name, seen)
    elif isinstance(node, yaml.SequenceNode):
        for i, value in enumerate(node.value):
            yield from _scalar_nodes(value, f"{path}[{i}]", seen)


_SIMPLE_ESCAPES = {
    "0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
    "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029",
}  # fmt: skip
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}


def _quoted_content(source: str, node: yaml.ScalarNode) -> str:
    """The text between the quotes of a double-quoted scalar. What stands before the opening quote (an anchor,
    a tag, a comment) is not the value's source."""
    span = source[node.start_mark.index : node.end_mark.index]
    close = len(span) - 1
    i = close - 1
    while i >= 0:
        if span[i] != '"':
            i -= 1
            continue
        j = i
        while j > 0 and span[j - 1] == "\\":  # the run of backslashes right before this quote
            j -= 1
        if (i - j) % 2 == 0:
            break
        i = j - 1
    return span[i + 1 : close]


def _decode_escape(content: str, i: int) -> tuple[str, int] | None:
    """The character the escape at ``content[i]`` writes and where the text goes on; ``None`` for an escape
    it does not read."""
    kind = content[i + 1]
    if kind in _HEX_ESCAPES:
        width = _HEX_ESCAPES[kind]
        try:
            return chr(int(content[i + 2 : i + 2 + width], 16)), i + 2 + width
        except (ValueError, OverflowError):
            return None
    return (_SIMPLE_ESCAPES[kind], i + 2) if kind in _SIMPLE_ESCAPES else None


def _fold(content: str, i: int, continued: bool = False) -> tuple[str, int]:
    """The text a run of white space with line breaks at ``content[i]`` folds into, and where the text goes on.
    After an escaped line break every break that follows is kept, none is a space."""
    breaks = 0
    while i < len(content) and content[i] in " \t\r\n":
        if content[i] == "\n" or (content[i] == "\r" and content[i + 1 : i + 2] != "\n"):
            breaks += 1
        i += 1
    if continued:
        return "\n" * breaks, i
    return (" " if breaks == 1 else "\n" * (breaks - 1)), i


def _decode_marked(content: str) -> tuple[str, list[bool]]:
    """Decode the content of a double-quoted scalar the way YAML does, and say for each decoded character
    whether an escape wrote it. ``("", [])`` when the escapes are not ones it reads."""
    out: list[str] = []
    escaped: list[bool] = []
    i, n = 0, len(content)
    while i < n:
        ch = content[i]
        if ch == "\\" and i + 1 < n and content[i + 1] in "\r\n":  # a line continuation writes nothing
            i += 2 + (content[i + 1] == "\r" and content[i + 2 : i + 3] == "\n")
            folded, i = _fold(content, i, continued=True)
            out.extend(folded)
            escaped.extend([False] * len(folded))
        elif ch == "\\":
            step = _decode_escape(content, i) if i + 1 < n else None
            if step is None:
                return "", []
            out.append(step[0])
            escaped.append(True)
            i = step[1]
        elif ch in "\r\n":
            while out and out[-1] in " \t" and not escaped[-1]:
                out.pop()
                escaped.pop()
            folded, i = _fold(content, i)
            out.extend(folded)
            escaped.extend([False] * len(folded))
        else:
            out.append(ch)
            escaped.append(False)
            i += 1
    return "".join(out), escaped


def _escaped_hidden_chars(source: str, node: yaml.ScalarNode) -> list[str]:
    """The hidden characters of a double-quoted scalar that an escape wrote. A literal one is not among them:
    :func:`_hidden_hits` reports it."""
    decoded, escaped = _decode_marked(_quoted_content(source, node))
    if decoded != node.value:  # an escape or a fold it does not read: nothing to say about this value
        return []
    text = "\n" + decoded  # a byte order mark or a selector at the start of a value is not at the start of a file
    return [decoded[i - 1] for i in _hidden_indices(text) if i > 0 and escaped[i - 1]]


def _printable(text: str) -> str:
    """``text`` with every control and non-ASCII character written as an escape, for a terminal."""
    return "".join(c if c.isascii() and c.isprintable() else f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}" for c in text)


def _front_matter_found(text: str) -> list[tuple[str, str]]:
    """``(key, character)`` for each hidden character a front matter string holds only once YAML has decoded it
    (``"\\u202e"``, #1334).

    Each double-quoted scalar is decoded again with its escapes marked, and only a hidden character an escape
    wrote is reported: :func:`_hidden_hits` reports a literal one. Front matter that is not valid YAML adds
    nothing: the loader names that error.
    """
    source = _front_matter_source(text)
    if not source:
        return []
    try:
        root = yaml.compose(source, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, ValueError, RecursionError):
        return []
    found: list[tuple[str, str]] = []
    if root is not None:
        for path, node in _scalar_nodes(root):
            if node.style == '"':  # only a double-quoted scalar decodes escapes; the raw scan reads the rest
                found += [(path, ch) for ch in _escaped_hidden_chars(source, node)]
    return found


def _holds_skill(folder: Path) -> bool:
    """Whether ``folder`` holds another skill's ``SKILL.md``. A folder the walk cannot stat holds none."""
    try:
        return (folder / "SKILL.md").exists()
    except OSError:  # e.g. EACCES on a folder without search permission: the walk must not stop on it
        return False


def _text_files(skill_dir: Path, unlisted: list[str] | None = None) -> list[Path]:
    """The text files under ``skill_dir``, in walk order; hidden folders, symlinks, non-regular files and
    oversize files are left out. A folder that cannot be listed is left out too, and added to *unlisted* (#1209)."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(skill_dir, onerror=recorder(skill_dir, unlisted)):  # not into symlinked folders
        here = Path(dirpath)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in VENDORED_DIR_NAMES and not d.startswith(".") and not _holds_skill(here / d)
        )
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            try:
                # A FIFO, socket or device is not a file to read: reading a FIFO blocks until a writer opens it.
                if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
                    continue
            except OSError:  # lstat/stat on a listed file in a folder without search permission
                continue
            found.append(path)
    return found


def content_findings(skill: Skill, *, at_root: bool = False, unlisted: list[str] | None = None) -> list[Hit]:
    """``(code, message)`` for each content check that fails on ``skill``'s ``SKILL.md`` and bundled text files.

    ``at_root``: the ``SKILL.md`` sits at the checkout root, so only that file is read (see the module docstring).
    *unlisted* gets each folder that cannot be listed.
    """
    return skill_md_content_findings(skill.path, at_root=at_root, unlisted=unlisted)


def skill_md_content_findings(skill_md: Path, *, at_root: bool = False, unlisted: list[str] | None = None) -> list[Hit]:
    """:func:`content_findings` for a ``SKILL.md`` path, so a skill that did not load is checked too (#1089)."""
    skill_dir = skill_md.parent
    paths = [skill_md]
    if not at_root:
        paths += [p for p in _text_files(skill_dir, unlisted) if p != skill_md]
    hits: list[Hit] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # unreadable or not UTF-8: a bundled file is skipped unread, SKILL.md is the loader's
        where = path.relative_to(skill_dir).as_posix()
        hits += _legacy_hits(where, text)
        hits += _hidden_hits(where, text, _front_matter_found(text) if path == skill_md else None)
    return hits
