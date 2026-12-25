# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The generic L0 claim checks: links, paths, identifiers and pasted shell (contract §8).

A scan reads one snapshot through :class:`~dokimi.repos.source.RepoTree`."""

from __future__ import annotations

import fnmatch
import posixpath
import re
import shlex
import textwrap
from urllib.parse import unquote
from dataclasses import dataclass, field
from typing import Any

from ...markdown_escapes import decoded
from ...text_spans import HEREDOC_WORD, dequote_word
from ..project_markers import MAKEFILE_NAMES, PYTHON_MANIFESTS
from ..shell_split import substitution_end
from ..source import GitTree, RepoTree, SourceError
from . import bare_names, branches, braces, dotted_names, generated, named_elements, own_repo, workflows
from .config_paths import config_fail
from .claim import Claim
from .dependencies import note_of, noted, recorded
from .doc_files import is_doc
from .generated import GENERATES_IT
from .gitignore import IGNORES_IT, GitIgnore, Rule, literal_dir, rule_of
from .held import held_dirs
from .identifier_claims import call_head, check_identifier, check_suffix_pair
from .markdown import PYTHON_LANGS, SHELL_LANGS, STARLARK_LANGS, Fence, split
from .own_files import CorpusWords, corpus_words, is_own_file, lexical
from .references import check_references, links_outside_text, read_references, reference_hint
from .rule_links import loaded_text, rule_link_targets
from ..instruction_rules import paths_from_root

ROOT_FILES = frozenset({
    *MAKEFILE_NAMES, "CMakeLists.txt", "MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel",
    "BUILD", "BUILD.bazel", "meson.build", "meson.options", ".bazelrc", ".bazelversion", *PYTHON_MANIFESTS,
    "conftest.py", "pytest.ini", "tox.ini", "requirements.txt", ".pre-commit-config.yaml", ".clang-format",
    ".editorconfig", ".gitignore", "Dockerfile",
})
_ENV_ASSIGN = re.compile(r"^[A-Za-z_]\w*\+?=")
_PROMPT = re.compile(r"^\s*(?:\$|>|#\s*\$)\s+")
_DOLLAR = re.compile(r"^\s*\$\s+")  # the prompt after which the lines with none are pasted output: a line that starts with `> ` may be the output of `npm run build`
_PLACEHOLDER = re.compile(r"^(?:<[^>]+>|\{[^}]+\}|\$\w+|\$\{[^}]+\}|\.\.\.)$")
# `actions/checkout@v6`, `owner/repo/sub@<sha>…`: a GitHub Action reference, not a path in the tree; without the ref,
# an Action a workflow step uses is `ok`. A ref ending in a file extension (`assets/icon@2x.png`) is a file name.
_ACTION_REF = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@(?![\w.-]*\.[A-Za-z][A-Za-z0-9]{0,4}$)"
                         r"[\w.-]+?(?:\.\.\.|…)?$")
_TRAILING_COMMENT = re.compile(r"(?<!\s)\s+#.*$")  # from the start of the whitespace run before the first `#`; no start inside a run
_WRAPPED = re.compile(r"^`([^`]+)`(\s+#.*)?$")  # a whole command in backticks, maybe with a comment
# `2>&1`, `> log`, `>>log`, `&>/dev/null`, `< in`: a redirection and its target, not arguments.
_REDIRECT = re.compile(r"(?:(?<=\s)|^)[0-9]?(?:&>>?|>>?|<)(?:&[0-9]+|\s*[^\s|;&<>]+)")
_HEREDOC = re.compile(r"<<-?\s*" + HEREDOC_WORD)
# `<name>`, `<path/to/src>` or `<source dir>`: a placeholder to fill in, not redirections. Its first word is a name
# (`<in.txt scripts/x.py 2>` is an input redirection: a dot ends the first word), and it does not end in a space, in a
# file descriptor (`2>`) or before `&` (`2>&1`); a heredoc `<<EOF>` is not a placeholder either.
_FILL_IN = re.compile(r"(?<!<)<[A-Za-z_][\w/-]*(?:[ \t][^<>\n;&|]*[^\s<>;&|])?(?<!\s\d)>(?!&)")
_CONTROL = frozenset({"&&", "||", "|", ";", "&", "|&", ";;", "(", ")"})
_CONTROL_RUN = re.compile(r"&&|\|\||\|&|;;|[;&|()]")
# A ref that is one path segment: a default branch, a commit or a version tag. Any other ref may hold slashes.
_PLAIN_REF = re.compile(r"^(?:main|master|trunk|HEAD|[0-9a-f]{7,40}|v?\d+(?:\.\d+)+[\w.+-]*)$")


def dynamic(word: str) -> bool:
    """A shell word holding an expansion (``$X``, ``${X}``, ``$(cmd)``, a backtick substitution): its value is not in the text."""
    return "$" in word or "`" in word


def glob_regex(pat: str) -> re.Pattern[str]:
    """``**/`` spans zero or more directories; ``*`` may also cross ``/``, since guidance writes ``tests/*.py`` loosely."""
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat[i] == "*":
            out.append(".*")
            i += 2 if pat.startswith("**", i) else 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


_FILLS = ("x", "dokimi-probe")  # what a `*` becomes in a probe of the files a glob names


def _fill(pat: str, fill: str) -> str:
    """``pat`` with its wildcards filled in: ``**/`` as nothing, ``*`` as ``fill``, ``?`` as its first letter."""
    return re.sub(r"\?", fill[0], re.sub(r"\*+", fill, pat.replace("**/", "")))


@dataclass
class Scan:
    """One L0 scan of one snapshot: the facts it reads lazily, and the claims it found."""

    tree: RepoTree
    adapters: frozenset[str]
    repo_url: str | None = None
    guidance: tuple[str, ...] = ()
    guidance_globs: tuple[str, ...] = ()
    manifest_paths: tuple[str, ...] = ()
    claims: list[Claim] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.files = self.tree.files()
        self.file_set = set(self.files)
        self._rule_targets = rule_link_targets(self.tree, self.files, self.guidance_globs)
        self._texts: dict[str, str] = {}
        self.unread: dict[str, str] = {}  # path -> why it was not read (binary, too big, dangling link)
        # a gitlink is a submodule whether or not `.gitmodules` declares it: its content is not held
        self.submodules = self._submodules() + (sorted(self.tree.gitlinks()) if isinstance(self.tree, GitTree) else [])
        self.dir_set = {"."} | {posixpath.dirname(f) or "." for f in self.files} | held_dirs(self.tree, self.submodules)
        for d in list(self.dir_set):
            while d not in (".", ""):
                d = posixpath.dirname(d) or "."
                self.dir_set.add(d)
        self.by_name: dict[str, list[str]] = {}  # basename -> files and directories
        for x in sorted(self.file_set | (self.dir_set - {"."})):
            self.by_name.setdefault(posixpath.basename(x), []).append(x)
        self._words: CorpusWords | None = None
        self._cache: dict[str, Any] = {}  # adapter facts
        self._own_slug, self._own_link = own_repo.patterns(self.repo_url)
        self._cd: list[str] | None = None  # directories a shell fence has `cd`-ed to; [] when not in the tree
        self._cd_stack: list[list[str] | None] = []  # saved at `(`

    # ---------- reading ----------
    def preload(self, paths: list[str], skipped: dict[str, str] | None = None) -> None:
        # a path already found unreadable (by detect, say) is not read again, but the caller still learns why
        if skipped is not None:
            skipped.update({p: self.unread[p] for p in paths if p in self.unread})
        missing = [p for p in paths if p not in self._texts and p not in self.unread and p in self.file_set]
        if missing:
            skip = {} if skipped is None else skipped
            self._texts.update({p: loaded_text(p, t, self._rule_targets)
                                for p, t in self.tree.read_many(missing, skipped=skip).items()})
            self.unread.update(skip)

    def text(self, path: str) -> str:
        if path not in self._texts and path in self.file_set:
            self.preload([path])
        return self._texts.get(path, "")

    def unread_reason(self, path: str) -> str | None:
        """Why ``path`` is in the tree but its text was not read; None when it was read (or never was)."""
        self.text(path)
        return self.unread.get(path)

    def corpus(self) -> CorpusWords:
        """Every word in tracked non-doc text files (``every``, comments included) and where a word only a comment holds is (#1863)."""
        if self._words is None:
            own = frozenset(lexical(p) for p in self.manifest_paths)
            corpus = [f for f in self.files if not is_doc(f) and f not in self.guidance and not is_own_file(f, own)]
            self.preload(corpus)
            self._words = corpus_words((f, self._texts.get(f, "")) for f in corpus)
        return self._words

    def cached(self, key: str, make: Any = None) -> Any:
        if key not in self._cache:
            if make is None:  # a read only: no placeholder goes in for a later user of the facts to take
                return None
            self._cache[key] = make()
        return self._cache[key]

    def exists(self, path: str) -> bool:
        """``path`` is in the tree, following a link to a directory on the way, as a checkout does."""
        p = posixpath.normpath(path.lstrip("/")) if path.strip("/") else "."
        return p in self.file_set or p in self.dir_set or self._through_link(p) is not None

    def _through_link(self, path: str, depth: int = 0) -> str | None:
        """``path`` with a leading link to a directory replaced by that directory, if the result exists."""
        parts = path.split("/")
        for i in range(1, len(parts)):
            head = "/".join(parts[:i])
            if head in self.dir_set:
                continue
            if head not in self.file_set or depth > 8:
                return None
            try:
                target = self.tree.resolve(head, dirs=True)
            except SourceError:
                return None
            if target not in self.dir_set:  # a plain file, or a link to one
                return None
            p = posixpath.normpath(posixpath.join(target, *parts[i:]))
            if p in self.file_set or p in self.dir_set:
                return p
            return self._through_link(p, depth + 1)
        return None

    def is_file(self, path: str) -> bool:
        """A file, not a directory (a link to a directory counts as the directory), also through a link above it."""
        p = posixpath.normpath(path)
        p = self._through_link(p) or p
        return p in self.file_set and p not in self.dir_set and self._dir_link(p) is None

    def _dir_link(self, path: str) -> str | None:
        try:
            target = self.tree.resolve(path, dirs=True)
        except SourceError:
            return None
        return target if target in self.dir_set else None

    def submodule_of(self, cands: list[str]) -> str | None:
        return next((m for m in self.submodules for c in cands if c == m or c.startswith(m + "/")), None)

    def _submodules(self) -> list[str]:
        if ".gitmodules" not in self.file_set:
            return []
        return [m.strip().strip("/") for m in re.findall(r"^\s*path\s*=\s*(.+)$", self.text(".gitmodules"), re.M)]

    def own_link(self, url: str) -> tuple[str, bool, int] | None:
        """``(/path, guessed, splits)`` for a blob or tree link to this repository, else ``None``.

        The URL holds ``<ref>/<path>`` and a ref may contain slashes (``release/1.0``), so the
        split is tried after each segment, shortest ref first, and the first remainder that is in
        the tree wins. ``refs/heads/`` and ``refs/tags/`` belong to the ref. A default branch, a
        commit or a version tag is one segment and is not tried any other way. When no split is in
        the tree the path is the one after the first segment (``splits`` were tried), and ``guessed`` is true for a tree
        link whose ref may be longer (``tree/release/1.0`` names a branch, not a directory).
        A link to a ref alone is not a path claim.
        """
        m = self._own_link.match(url) if self._own_link else None
        if not m:
            return None
        raw = unquote(re.split(r"[?#]", m.group(2))[0])
        segs = [s for s in raw.split("/") if s]
        first = 3 if segs[:2] in (["refs", "heads"], ["refs", "tags"]) else 1
        if len(segs) <= first:
            return None
        plain = _PLAIN_REF.match(segs[first - 1]) is not None
        rests = ["/".join(segs[i:]) for i in range(first, first + 1 if plain else len(segs))]
        tail = "/" if raw.endswith("/") else ""
        for r in rests:
            if self.exists(r):
                return "/" + r + tail, False, len(rests)
        return "/" + rests[0] + tail, m.group(1) == "tree" and not plain, len(rests)

    def own_path(self, url: str) -> str | None:
        """``/path`` for a blob or tree link to this repository, else ``None``."""
        link = self.own_link(url)
        return link[0] if link else None

    def add(self, file: str, line: int, kind: str, claim: str, status: str, why: str, ctx: str = "", reaches: str = "", match: str = "") -> None:
        mixed = braces.MIXED in why
        dep = None if mixed else recorded(self.cached("dependencied", dict), status, why)  # the dependency `_unplaced` found for this reason
        if dep:
            why = f"{why}; {note_of(dep, kind)}"
        ignored, built = ("" if mixed else rule_of(self.cached(k, dict), why, m) for k, m in (("gitignored", IGNORES_IT), ("generated", GENERATES_IT)))
        self.claims.append(Claim(file, line, kind, claim, status, why, ctx.strip(), ignored, built, dep, reaches, match))

    def explanation(self, status: str, why: str) -> frozenset[str]:
        """What explains an ``unresolved`` reason: ``dependency``, or ``gitignore`` and ``generated`` (each that applies); empty when nothing does."""
        if recorded(self.cached("dependencied", dict), status, why):
            return frozenset({"dependency"})
        if status != "unresolved":
            return frozenset()
        return frozenset(k for k, seen, m in (("gitignore", "gitignored", IGNORES_IT), ("generated", "generated", GENERATES_IT)) if rule_of(self.cached(seen, dict), why, m))

    # ---------- generic checks ----------
    def resolve_path(self, file: str, raw: str, *, prose: bool = False, alt: bool = False,
                     under: str | None = None, near: tuple[str, ...] = ()) -> tuple[str, str] | None:
        """(status, why) for a path claim made in ``file``, or ``None`` if it is not a path claim.

        A bare name in a list item nested under one that names the directory ``under`` is read in it: ``ok`` or ``fail``.
        Otherwise it is tried at the file's directory and each ancestor. Not found there, a path is ``fail``
        when its parent directory exists at one of those bases (a rename or a deleted file),
        ``ok_suffix`` when it ends some path in the tree (a root file naming paths inside a
        subproject), and ``unresolved`` otherwise (a build output, say). Only a ``prose`` span can be
        this repository's ``owner/name``. An ``alt`` is one alternative of a brace, a path whatever it starts with.
        """
        self.matched = self.glob_hit = ""
        p = raw.strip().rstrip(".,:;")
        if not p or not alt and (own_repo.is_url_start(p, self._own_slug, prose) or p.startswith(("~", "-", "%")) or dynamic(p) or "=" in p or " " in p):
            return None
        if not alt and (alts := braces.expand(p)):  # `src/a.{h,cpp}`: each alternative is a path, whatever its first character
            return braces.judge(alts, lambda a: (config_fail if prose else lambda _s, r, _e: r)(a, self.resolve_path(file, a, prose=prose, alt=True, under=under, near=near), self.exists),
                                self.explanation)
        self.bases = bases = ancestors(file)  # the directories this path claim is tried from, read by generated.rule_for
        head, _, rest = p.partition("/")
        if rest and _PLACEHOLDER.match(head):
            return self._under_placeholder(head, rest)
        if p.startswith("/"):  # root-relative, as GitHub renders it
            self.bases = bases = [""]
        elif self._cd is not None:  # in a shell fence after `cd`: relative to that directory only
            if not self._cd:
                return "unresolved", "after a `cd` to a directory this tree does not hold (or not a literal one)"
            self.bases = bases = self._cd
        rel = re.sub(r"(^|/)\.\.\.(?=/|$)", r"\1**", p.lstrip("/"))  # `a/.../b` elides directories
        cands = list(dict.fromkeys(posixpath.normpath(posixpath.join(b, rel)) for b in bases))
        if _ACTION_REF.match(p) and not any(self.exists(c) for c in cands):
            return None
        if any(c.startswith("..") for c in cands) and all(c.startswith("..") for c in cands):
            return "fail", f"resolves to {cands[0]}, outside the repository"
        held = (own_repo.verdict(self._own_slug, p, cands, self.exists) if prose else None) or self._submodule_or_action(p, cands) or bare_names.under_verdict(self, under, p)
        if held:
            return held
        verdict = self._glob(bases, rel, file, near) if any(c in rel for c in "*<>{") else self._lookup(file, p, rel, cands, near)
        return self._as_branch(p, verdict)

    def _lookup(self, file: str, p: str, rel: str, cands: list[str], near: tuple[str, ...] = ()) -> tuple[str, str]:
        """The verdict of a path that is not a glob, tried at each of ``cands`` (see :meth:`resolve_path`)."""
        is_dir, tried = rel.endswith("/"), "tried " + ", ".join(cands)
        for c in cands:
            if self.exists(c):
                self.matched = c
                return ("fail", f"{c} is a file, not a directory") if is_dir and self.is_file(c) else ("ok", c)
        target = posixpath.normpath(rel).strip("/")
        if "/" not in target:
            return bare_names.bare(self, file, target, is_dir, cands, tried, "/" not in p, near)
        parent_relative = target.startswith("../")
        paths = [c for c in cands if c != ".." and not c.startswith("../")]
        for c in paths:
            parent = posixpath.dirname(c)
            if parent and (real := self._dir_of(parent)):  # a `.gitignore` may name it below the link's target
                below = posixpath.normpath(posixpath.join(real, posixpath.basename(c)))
                why = tried if parent_relative else f"{parent}/ exists but {c} does not" + self._unread_note(p, cands)
                return self._missing([c, below], is_dir, why, "unresolved" if parent_relative else "fail", built=[*paths, below])
        hits = [] if parent_relative else [x for x in self._named(posixpath.basename(target), is_dir)
                                          if x.endswith("/" + target)]
        if hits:
            self.matched = hits[0]
            return "ok_suffix", f"below a directory the text does not name; {len(hits)} match(es), e.g. {hits[0]}"
        return self._unplaced(target, paths, is_dir, tried + self._unread_note(p, cands))

    def _unplaced(self, target: str, paths: list[str], is_dir: bool, why: str) -> tuple[str, str]:
        """``unresolved`` for a path the tree lacks; :meth:`add` names the declared dependency its first part is, if no ``.gitignore`` rule does (:func:`.dependencies.noted`)."""
        # mutation-ok[take-branch]: generated.outputs keys by_name by Output.name, a basename (generated._output), so a target with a / is never in it
        return noted(self, target, paths, why, self._missing(paths, is_dir, why, "unresolved", bare=target if "/" not in target else ""))

    def _named(self, name: str, is_dir: bool) -> list[str]:
        """The files and directories called ``name``; only the directories (or links to one) if ``is_dir``."""
        return [x for x in self.by_name.get(name, []) if not is_dir or self._is_dir(x)]

    def _submodule_or_action(self, name: str, cands: list[str]) -> tuple[str, str] | None:
        """``unresolved`` for a submodule path, else ``ok`` for a used Action, else :func:`.workflows.github_own` read by :meth:`_as_branch`.

        The Action is one a workflow step uses as ``uses: <name>@<ref>``, named here without the ref, or as a
        local ``uses: ./<name>`` (a claim ``./<name>`` finds only a local use, ``<name>`` either, see :func:`.workflows.local_key`); the
        submodule verdict comes first, as the snapshot does not hold what the name may be there. A name
        whose directory the tree holds at the root (``tools/gone`` beside ``tools/`` or a link ``tools`` to one) is a path.
        """
        if sub := self.submodule_of(cands):
            return "unresolved", f"inside the submodule {sub}, which this snapshot does not hold"
        used, as_action = None, self._reads_as_action(name, cands)
        if as_action:
            users = workflows.action_users(self)
            used = users.get(workflows.local_key(name)) if name.startswith("./") else users.get(name) or users.get(workflows.local_key(name))
        own = None if used else workflows.github_own(name, as_action, self._unread_note(name, cands))
        return ("ok", f"used by {used}") if used else own and self._as_branch(name, own)

    def _as_branch(self, name: str, verdict: tuple[str, str]) -> tuple[str, str]:
        """``ok`` for an ``unresolved`` or ``ok_suffix`` path a name or pattern of :mod:`.branches` names, else ``verdict``.

        A ``fail`` found the path's directory or the path itself at a base; an ``ok_suffix`` only a directory of that name
        below one the text does not name (``docs/release/`` for ``release/*``), which the branch reading comes before (#2087).
        A name whose first directory the tree holds at the root (``tools/old/x`` beside ``tools/``, or a link ``tools`` to a
        directory) is a path. Left ``unresolved``, its reason also names each file the branch reading skipped, once.
        """
        if verdict[0] not in ("unresolved", "ok_suffix") or self._is_dir(name.split("/")[0]):
            return verdict
        branch = branches.branch_of(self, name, [_fill(name, f) for f in _FILLS])
        if branch:
            self.matched = self.glob_hit = ""  # a branch is no file of the tree: the suffix match is not the claim's
            return "ok", branch
        notes = [f"; {f} was not read ({why})" for f, why in branches.unread_files(self).items()] if verdict[0] == "unresolved" else []
        return verdict[0], verdict[1] + "".join(n for n in notes if n not in verdict[1])  # the Action note may have it

    def _reads_as_action(self, name: str, cands: list[str]) -> bool:
        """``name`` has an Action's shape, no candidate holds it and its directory is no root one (or link to one)."""
        return (workflows.ACTION.match(name) is not None and not any(self.exists(c) for c in cands)
                and not self._is_dir(posixpath.dirname(workflows.local_key(name)[2:])))

    def _is_dir(self, path: str) -> bool:
        """``path`` is a directory of the tree or a link to one, also through a link above it (as a checkout makes it)."""
        return self._dir_of(path) is not None

    def _dir_of(self, path: str) -> str | None:
        """The directory of the tree that ``path`` names (see :meth:`_is_dir`), or ``None``."""
        p = self._through_link(path) or path
        return p if p in self.dir_set else self._dir_link(p) if p in self.file_set else None

    def _unread_note(self, name: str, cands: list[str]) -> str:
        """``; <file> was not read (<why>)`` for each workflow or local action the Action reading of ``name`` skipped."""
        if not self._reads_as_action(name, cands):
            return ""
        return "".join(f"; {f} was not read ({why})" for f, why in workflows.unread_action_files(self).items())

    def _glob(self, bases: list[str], rel: str, file: str, near: tuple[str, ...]) -> tuple[str, str]:
        """A glob is judged like the plain path it generalises (see :meth:`resolve_path`); a glob of a name alone in ``file`` like a bare name."""
        template = re.search(r"<[^>]+>|\{[^},]*\}", rel) is not None  # `<run>`: a name to fill in, maybe no instance yet
        pat = posixpath.normpath(braces.starred(re.sub(r"<[^>]+>", "*", rel)).rstrip("/"))
        is_dir = rel.endswith("/")
        for b in bases:
            full = posixpath.normpath(posixpath.join(b, pat))
            hit = self._match(glob_regex(full), is_dir)
            if hit:
                self.glob_hit = hit
                return "ok", f"glob {full} -> e.g. {hit}"
        parent = posixpath.dirname(pat)
        if parent and not template and not any(c in parent for c in "*?["):  # a literal parent directory
            if found := self._in_parent(bases, pat, is_dir):
                return found
        if parent:
            hit = self._match(glob_regex("*/" + pat), is_dir)
            if hit:
                self.glob_hit = hit
                return "ok_suffix", f"below a directory the text does not name; e.g. {hit}"
        elif bare := self._bare_glob(pat, is_dir, file, near):
            return bare
        prefix_ok: dict[str, bool] = {}  # each probe: the literal directory prefix exists at the base it was made for
        for b in bases:
            ok = self._dir_or_root(posixpath.normpath(posixpath.join(b, literal_dir(pat))))
            for p in self._probes(posixpath.normpath(posixpath.join(b, pat))):
                # mutation-ok[drop-clause]: two bases make the same probe only from one directory prefix, so `ok` agrees
                prefix_ok[p] = prefix_ok.get(p, False) or ok
        why = f"glob {pat} matches nothing in the tree; a build may create it"
        return noted(self, pat, [posixpath.normpath(posixpath.join(b, pat)) for b in bases], why, self._missing(list(prefix_ok), is_dir, why, "unresolved", prefix_ok))

    def _in_parent(self, bases: list[str], pat: str, is_dir: bool) -> tuple[str, str] | None:
        """``fail`` for a glob no base matches whose literal parent is a directory at a base, or a link to one.

        Through a link (``owner -> src/pkg``) the glob is matched in the directory it names first, as a
        checkout lists it, and is ``ok`` with the match named below the link (``owner/x``).
        """
        name = posixpath.basename(pat)
        failed = None  # the first base's verdict, kept until every base has been tried for a match through a link
        for b in bases:
            d, full = (posixpath.normpath(posixpath.join(b, p)) for p in (posixpath.dirname(pat), pat))
            real = self._dir_of(d)
            if real is None:
                continue
            if real != d:  # a checkout lists `real` under `d`
                rx, pre = glob_regex(name), "" if real in ("", ".") else real + "/"  # `real` is literal, no glob
                hit = self._match(rx, is_dir, pre)
                if hit:
                    self.glob_hit = posixpath.join(d, posixpath.relpath(hit, real))
                    return "ok", f"glob {full} -> e.g. {self.glob_hit}"
            below = [posixpath.normpath(posixpath.join(real, n)) for n in self._probes(name)]  # only the name is filled
            probes = self._probes(full) + below
            failed = failed or self._missing(probes, is_dir, f"{d}/ exists but nothing in it matches {name}")
        return failed

    def _match(self, rx: re.Pattern[str], is_dir: bool, pre: str = "") -> str | None:
        """The first path below ``pre`` whose rest ``rx`` matches; a directory (or link to one) if ``is_dir``."""
        return next((x for x in self._every() if x.startswith(pre) and rx.match(x[len(pre):])
                     and (not is_dir or self._is_dir(x))), None)

    def _glob_hit(self, pat: str, real: str) -> str | None:
        """The first file or directory below the directory ``real``, taken literally, whose rest the glob ``pat`` matches (see :func:`glob_regex`)."""
        return self._match(glob_regex(pat), False, "" if real == "." else real + "/")  # the root is "." in `dir_set`

    def _bare_glob(self, pat: str, is_dir: bool, file: str, near: tuple[str, ...]) -> tuple[str, str] | None:
        """``ok_basename`` for a glob of a name alone (``type_dispatch*.hpp``) that names some file or directory (a directory if ``is_dir``), naming the match nearest ``file`` (:func:`.bare_names.nearest`)."""
        rx = glob_regex(pat)
        if not (hits := bare_names.nearest(self, [x for n in sorted(n for n in self.by_name if rx.match(n)) for x in self.by_name[n] if not is_dir or self._is_dir(x)], file, near)):
            return None
        self.glob_hit = hits[0]
        dirs = len({posixpath.dirname(x) for x in hits})
        return "ok_basename", f"bare glob; {len(hits)} match(es) in {dirs} director{'y' if dirs == 1 else 'ies'}, e.g. {hits[0]}"

    def _probes(self, full: str) -> list[str]:
        """Files the glob ``full`` names, to ask the ``.gitignore`` about: a probe of a few names, not every one.

        Its wildcards filled in, and each name an ignoring rule matches that the glob matches too
        (``gen.h`` for ``g*.h``); two fillings, so one re-included (``!x.cxx``) leaves the other.
        Rule names count only for a last segment a literal starts or ends: ``*`` or ``*_*`` matches
        the name of an unrelated rule (``_skbuild``), which is no evidence the glob is ignored.
        """
        folder, name = posixpath.split(full)
        rx = glob_regex(full)
        named = name[:1] not in "*?[" or name[-1:] not in "*?]"
        paths = [posixpath.join(_fill(folder, fill), n) for fill in _FILLS
                 for n in (_fill(name, fill), *(self.gitignore().names(fill) if named else ()))]
        return [p for p in dict.fromkeys(paths) if rx.match(p)]

    def _missing(self, paths: list[str], is_dir: bool, why: str, status: str = "fail",
                 prefix_ok: dict[str, bool] | None = None, bare: str = "", built: list[str] | None = None) -> tuple[str, str]:
        """``status`` for a path the tree lacks, unless a ``.gitignore`` ignores it or a build file declares it (``bare``: a name alone).

        ``paths`` are the files a glob names, or the path at each base it is tried from; any being ignored is enough.
        An unanchored rule counts only above a directory the tree has (see :meth:`_explains`). A build file is asked
        about ``built`` when given, else ``paths``.
        """
        from .adapters import _build_names  # adapters imports core: a lazy import, as the others here

        rule = next(filter(None, (self._ignored_by(p, is_dir, prefix_ok is not None and prefix_ok[p]) for p in paths)), None)
        return generated.settle(self, _build_names, paths if built is None else built, bare, why, status,
                                f"{rule.source}:{rule.line} (`{rule.pattern}`)" if rule else "", is_dir)

    def _ignored_by(self, path: str, is_dir: bool, prefix_ok: bool) -> Rule | None:
        """The rule that ignores ``path`` and explains its miss (:meth:`.GitIgnore.explained_by`, :meth:`_explains`)."""
        return self.gitignore().explained_by(path, is_dir, lambda rule, at: self._explains(rule, at, prefix_ok))

    def _explains(self, rule: Rule, matched: str, prefix_ok: bool) -> bool:
        """An anchored rule names its base directory; any other (``*.cxx``, ``build/``) matches the last segment
        whatever is above, so it explains a miss only above a directory of the tree: the one above the segment it
        matched, or (``prefix_ok``) the literal prefix of the glob at the base the probe was made for (see :meth:`_glob`)."""
        return rule.anchored or prefix_ok or self._dir_or_root(posixpath.dirname(matched))

    def _dir_or_root(self, path: str) -> bool:
        return path == "" or self._is_dir(path)  # the tree's root is "." in ``dir_set``; "" is what ``dirname`` gives it

    def gitignore(self) -> GitIgnore:
        def load() -> GitIgnore:
            self.preload([f for f in self.files if posixpath.basename(f) == ".gitignore"])
            return GitIgnore(self.files, self.text)
        return self.cached("gitignore", load)

    def _every(self) -> list[str]:
        return self.cached("every", lambda: sorted(self.file_set | self.dir_set))

    def _under_placeholder(self, head: str, rest: str) -> tuple[str, str]:
        """A path such as ``<out>/reach.json`` or ``{run_dir}/grade.json``: its root is not in the tree."""
        pat = re.sub(r"\{[^}]*\}", "*", re.sub(r"<[^>]+>", "*", rest.rstrip("/")))
        rx = re.compile(fnmatch.translate(pat))
        sub = re.compile(fnmatch.translate("*/" + pat))
        hit = next((x for x in self._every() if (rx.match(x) or sub.match(x))
                    and (not rest.endswith("/") or self._is_dir(x))), None)
        if hit:
            return "ok", f"{head} stands for a directory; {pat} matches {hit}"
        return "unresolved", f"{head} stands for a directory outside the tree; nothing to check {pat} against"

    def check_link(self, file: str, line: int, target: str, ctx: str, labels: dict[str, str]) -> None:
        tgt = decoded(target.strip("<>"))  # as CommonMark reads it: `https\://x` is a URL (#2278)
        if tgt.startswith(("#", "mailto:")):
            return
        guessed, splits = False, 1
        if own := self.own_link(tgt):
            tgt, guessed, splits = own
        elif re.match(r"^[a-z][a-z0-9+.-]*:", tgt):
            return  # another site; not checked offline
        tgt = unquote(tgt.split("#")[0].split("?")[0])
        if not tgt:
            return
        path = tgt.lstrip("/") if tgt.startswith("/") else posixpath.join(posixpath.dirname(file), tgt)
        path = posixpath.normpath(path)
        sub = self.submodule_of([path])
        if path.startswith(".."):
            self.add(file, line, "link", target, "fail", f"resolves to {path}, outside the repository", ctx)
        elif sub:
            self.add(file, line, "link", target, "unresolved",
                     f"inside the submodule {sub}, which this snapshot does not hold", ctx)
        elif tgt.endswith("/") and self.is_file(path):
            self.add(file, line, "link", target, "fail", f"{path} is a file, not a directory", ctx)
        else:
            found = self.exists(path)
            if not found and guessed:
                self.add(file, line, "link", target, "unresolved",
                         f"{path} is not in the tree; the ref may hold slashes, so this may name a branch", ctx)
            else:
                more = f"; none of the {splits} splits of ref and path is in the tree" if splits > 1 and not found else ""
                why = f"resolves to {path}" if found else f"{path} does not exist"
                hint = "" if found else reference_hint(labels, target.strip("<>"))
                self.add(file, line, "link", target, "ok" if found else "fail", why + more + hint, ctx, reaches=path)

    def check_span(self, file: str, line: int, span: str, ctx: str, under: str | None = None, near: tuple[str, ...] = (), strong: bool = False) -> None:
        from . import adapters, command_claims, strong_names
        if strong:  # a bold name at the head of a list item: a path, never a command or an identifier
            strong_names.path_claim(self, file, line, span, ctx, under, near)
            return
        toks = tokens(span)
        if toks and (toks[0] in adapters.COMMANDS or command_claims.reads(toks)):
            self.check_command(file, line, span, ctx)
            self._cd, self._cd_stack = None, []
            return
        if "//" in span and adapters.label_claims(self, file, line, span) and call_head(span) == span:
            return
        if check_suffix_pair(self, self._is_dir, ancestors(file) if self._cd is None else self._cd, file, line, span, ctx):
            return
        if braces.pathlike(span) or span in ROOT_FILES:
            strong_names.path_claim(self, file, line, span, ctx, under, near)
        elif not dotted_names.check(self, file, line, span, ctx):
            check_identifier(self, file, line, span, ctx)

    def check_command(self, file: str, line: int, text: str, ctx: str, listed: bool = False) -> None:
        from . import adapters, command_claims
        items = shell_items(text)
        ops = [x if isinstance(x, str) else "" for x in items]  # the operator at each position, if it is one
        for i, toks in enumerate(items):
            if isinstance(toks, str):
                self._scope(toks)
                continue
            if toks[0] in ("cd", "pushd", "popd"):
                self._chdir(file, toks, ops[i - 1] if i else "", ops[i + 1] if i + 1 < len(ops) else "")
                continue
            command_claims.check(self, file, line, toks, text, ancestors(file), listed)  # `ancestors` is given: that module cannot import this one
            adapters.run_command(self, file, line, toks, text)

    @property
    def cd_dirs(self) -> list[str] | None:
        """Where a literal ``cd`` in this fence or span moved to (``""`` is the root); ``[]`` after a ``cd`` that
        cannot be followed, ``None`` when there was no ``cd``."""
        return None if self._cd is None else list(self._cd)

    def _scope(self, control: str) -> None:
        """A `(` saves the directory a subshell starts in, a `)` restores it."""
        if control == "(":
            self._cd_stack.append(self._cd)
        elif control == ")" and self._cd_stack:
            self._cd = self._cd_stack.pop()

    def _chdir(self, file: str, toks: list[str], before: str, after: str) -> None:
        """Follow a literal `cd dir` that really changes the directory; anything else leaves it unknown (``[]``).

        Unknown: `pushd`/`popd`, no argument, `-`, `~`, `$VAR`, an absolute path, a directory this tree
        lacks (a build directory), and a `cd` after `||` or `|` or before `|` or `&`, where it may not run
        or runs in a subshell.
        """
        args = [a for a in toks[1:] if a not in ("-L", "-P", "-e", "-@", "--")]
        target = args[0] if toks[0] == "cd" and len(args) == 1 else ""
        if (not target or target.startswith(("/", "~", "-")) or re.search(r"[$`*?]", target)
                or before in ("||", "|", "|&", "&") or after in ("|", "|&", "&")):
            self._cd = []
            return
        bases = ancestors(file) if self._cd is None else self._cd
        dirs = dict.fromkeys(posixpath.normpath(posixpath.join(b, target)) for b in bases)
        self._cd = ["" if d == "." else d for d in dirs
                    if not d.startswith("..") and self.exists(d) and not self.is_file(d)]

    def check_fence(self, file: str, fence: Fence) -> None:
        from . import adapters, command_claims
        if fence.lines and (fence.lang in STARLARK_LANGS or fence.lang in PYTHON_LANGS):
            code = textwrap.dedent("\n".join(text for _, text in fence.lines)).split("\n")
            fence = Fence(fence.line, fence.lang, [(n, t) for (n, _), t in zip(fence.lines, code, strict=True)])  # in a list item
            if fence.lang in STARLARK_LANGS or adapters.reads_as_build(self, fence):  # with bazel off, a place of #1750
                adapters.check_starlark(self, file, fence)
            return
        if fence.lang not in SHELL_LANGS:
            return
        for n, raw in command_claims.prompted(logical_lines(fence.lines, _PROMPT, _DOLLAR), _PROMPT, _DOLLAR):
            s = raw.strip()
            wrapped = _WRAPPED.match(s)
            if wrapped:
                self.add(file, n, "shell_fence", s, "fail",
                         "command wrapped in backticks inside a code fence: pasted, it runs as command substitution",
                         raw)
                s = wrapped.group(1)
            s = _TRAILING_COMMENT.sub("", _PROMPT.sub("", s))
            if s and not s.startswith("#"):
                self.check_command(file, n, s, raw, listed=fence.lang == "")
        self._cd, self._cd_stack = None, []

    def check_file(self, file: str) -> None:
        from . import ci_claims

        text = self.text(file)
        pieces, found = split(text, ROOT_FILES), read_references(text)
        pieces.links = links_outside_text(pieces.links, found.literal)  # every check below reads these, not the parentheses that are text
        for n, target, ctx in pieces.links:
            self.check_link(file, n, target, ctx, found.labels)
        check_references(self, file, found)
        under = bare_names.list_dirs(self, pieces, ancestors(file))
        near = bare_names.item_dirs(self, pieces, ancestors(file))
        for i, (n, span, ctx) in enumerate(pieces.spans):
            self.check_span(file, n, span, ctx, under.get(i), near.get(i, ()), i in pieces.strong)
        named_elements.check(self, file, pieces, ancestors(file))
        for fence in pieces.fences:
            self.check_fence(file, fence)
        ci_claims.check(self, file, pieces)


def ancestors(file: str) -> list[str]:
    """The directory of ``file``, each directory above it, then the root (nearest first): where a relative path in it is tried.
    The root only for a file whose paths the harness reads from the root (:func:`~dokimi.repos.instruction_rules.paths_from_root`, #2073)."""
    parts = [] if paths_from_root(file) else file.split("/")[:-1]
    return [*("/".join(parts[:i]) for i in range(len(parts), 0, -1)), ""]


def _heredoc_tag(text: str) -> tuple[str, bool]:
    """The delimiter of a heredoc opened on this line, or "", and whether it is ``<<-``, which lets tabs indent its closing line. A here-string (<<<), a shift in ``((...))`` and a ``<<`` inside quotes open nothing."""
    i, quote = 0, ""
    while i < len(text):
        c = text[i]
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif text.startswith(("$((", "(("), i):
            end = text.find("))", i)
            i = len(text) if end < 0 else end + 1
        elif text.startswith("<<<", i):
            i += 2
        elif text.startswith("<<", i):
            m = _HEREDOC.match(text, i)
            return ((m.group(2) if m.group(1) else dequote_word(m.group(2))), text.startswith("<<-", i)) if m else ("", False)
        i += 1
    return "", False


def logical_lines(lines: list[tuple[int, str]], prompt: re.Pattern[str] = re.compile(r"(?!)"), start: re.Pattern[str] | None = None) -> list[tuple[int, str]]:
    """Physical fence lines -> shell lines: backslash continuations joined and heredoc bodies dropped. A joined line keeps the number of its first line,
    and a comment line ends a continuation. After the first line ``start`` (``prompt``, when none) matches, a line with no ``prompt`` that no command
    continues is pasted output: kept alone, it joins nothing."""
    out: list[tuple[int, str]] = []
    first, joined, heredoc, dash, seen = 0, "", "", False, False
    for n, raw in lines:
        if heredoc:
            heredoc = "" if heredoc in (raw, raw.strip(), raw.lstrip("\t") if dash else raw) else heredoc
            continue
        seen = seen or bool((start or prompt).match(raw))
        if seen and not joined and not prompt.match(raw):
            out.append((n, raw))
            continue
        code = "" if raw.lstrip().startswith("#") else _TRAILING_COMMENT.sub("", raw)
        if code.rstrip().endswith("\\") and raw.rstrip().endswith("\\"):  # not a backslash then a comment
            first = first if joined else n
            joined += code.rstrip()[:-1] + " "
            continue
        text = raw if not joined else joined + code
        out.append((first if joined else n, text))
        first, joined = 0, ""
        heredoc, dash = _heredoc_tag(text)
    if joined:
        out.append((first, joined))
    return out


def _substitutions(text: str) -> str:
    """``$(...)``, ``${...}`` and backtick substitutions -> ``$_``, so each stays inside its word."""
    out, i, padded, found = [], 0, text + ")", dict[int, int]()  # ``padded``: a ``$(`` only its added ``)`` closes is unclosed; ``found``: ends read so far
    while i < len(text):
        c, end = text[i], 0  # ``end``: the index past a closed substitution, 0 for none
        if c == "$" and text.startswith("$(", i):
            end = substitution_end(padded, i + 2, found)
        elif c == "$" and text.startswith("${", i):
            depth, end = 0, i + 1
            while end < len(text) and (end == i + 1 or depth):
                depth += (text[end] == "{") - (text[end] == "}")
                end += 1
            end = end if depth == 0 else 0
        elif c == "`":
            end = text.find("`", i + 1) + 1
        if 0 < end <= len(text):
            out.append("$_")
            i = end
            continue
        out.append(c)
        i += 1
    return "".join(out)


def tokens(text: str) -> list[str]:
    """Shell words of the first simple command in ``text`` (see :func:`commands`)."""
    found = commands(text)
    return found[0] if found else []


def commands(text: str) -> list[list[str]]:
    """The simple commands of a shell line, split at ``&&``, ``|``, ``;`` and the like."""
    return [x for x in shell_items(text) if isinstance(x, list)]


def shell_items(text: str) -> list[list[str] | str]:
    """The simple commands of a shell line, with the operators between them as strings.

    Redirections and their targets are dropped, and so are leading ``VAR=value``
    assignments and ``sudo`` / ``env`` / ``time``. A ``<placeholder>`` becomes ``$_``, like an
    expansion: the word it is in is not literal text.
    """
    from . import command_claims

    text = _REDIRECT.sub(" ", _FILL_IN.sub(command_claims.PLACEHOLDER, _substitutions(text)))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        words = text.split()
    words = [command_claims.marked(w) for w in words]
    out: list[list[str] | str] = []
    current: list[str] = []
    for w in words:
        if w == "\\":  # a continuation that was not joined
            continue
        # `);` or `&&(` is one word to the lexer: cut a run of operators into the operators
        for piece in _CONTROL_RUN.findall(w) if set(w) <= set("&|;()") else [w]:
            if piece in _CONTROL:
                out.extend([current, piece])
                current = []
            else:
                current.append(piece)
    out.append(current)
    result: list[list[str] | str] = []
    for cmd in out:
        if isinstance(cmd, list):
            while cmd and (_ENV_ASSIGN.match(cmd[0]) or cmd[0] in ("sudo", "env", "time")):
                cmd = cmd[1:]
            if not cmd:
                continue
        result.append(cmd)
    return result
