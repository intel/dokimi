# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi:typecheck``: the listed files type-check clean under the image's pinned mypy (contract §4.5).

task.json: ``"tool": "mypy"``, ``"mypy_version"`` (exactly the image's mypy version, else a grader
failure) and ``"paths"`` (workspace-relative files). ``"version"`` is the task's revision (dokimi.provenance);
a task that predates ``mypy_version`` still pins through ``"version"``, which is deprecated and warned about. ``pass`` is true when no error is reported
on a listed file, every listed file exists and nothing silences mypy. Errors in other modules are not counted.

It runs mypy in-process: the grader cannot start a child (the import layers allow spawns only in
``dokimi.process``, which the container cannot import), so basedpyright is not offered here. The
host-side L0 check (``repo scan --typecheck``) runs one, as ``--typecheck-tool`` selects. Standard library only at import
time; mypy is imported by :func:`grade` and must be importable by the image's ``python3``.
"""

from __future__ import annotations

import ast
import gc
import importlib.metadata
import importlib.util
import io
import json
import os
import posixpath
import re
import shutil
import sys
import sysconfig
import tempfile
import tokenize
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Bump when a result for the same inputs changes (a metric or ``pass``).
VERSION = "1"
TOOL = "mypy"
PIN_KEY = "mypy_version"  # the task's own pin; a task's ``version`` is its revision, not the mypy version
LEGACY_PIN_KEY = "version"  # read as the pin only when PIN_KEY is absent; deprecated (contract §4.5)
REFERENCE_DIR = "reference"  # task dir: the files of a reference repair, copied over the workspace by oracle
MAX_ERRORS = 50  # reported in details; the count is in the metrics
_ERROR = re.compile(r"^(?P<file>.+?)(?::(?P<line>\d+))?(?::\d+)?: error: (?P<message>.*?)(?:\s+\[(?P<code>[\w-]+)\])?$")
_TAIL = re.compile(r"^(?::(?P<line>\d+))?(?::\d+)?: error: (?P<message>.*?)(?:\s+\[(?P<code>[\w-]+)\])?$")
# A comment that silences mypy: ``# type: ignore`` on a line, or a mypy directive comment (ignore-errors, ...).
# A listed file with one is not graded clean, whatever mypy then reports.
_SILENCE = re.compile(r"#\s*(?:type:\s*ignore|mypy:)")
_NO_TYPE_CHECK = "no_type_check"  # typing's decorator: mypy skips the body it wraps, under any import alias
_ALWAYS_TRUE = ("TYPE_CHECKING", "MYPY")  # names mypy takes as true, as ``typing.X`` too, so their else is not checked


def _safe_path(path: object) -> bool:
    """A workspace-relative path: no leading slash, no ``..`` segment, not empty, and one line: a line separator in
    a name would split it in mypy's output, so the error on that file would not be matched to it."""
    return (isinstance(path, str) and bool(path) and not path.startswith("/") and ".." not in path.split("/")
            and path.splitlines() == [path])


def pinned_mypy(raw: dict[str, Any]) -> Any:
    """The mypy version a task pins: ``mypy_version``, or the legacy ``version`` when that key is absent."""
    return raw[PIN_KEY] if PIN_KEY in raw else raw.get(LEGACY_PIN_KEY)


def task_problems(raw: dict[str, Any]) -> list[str]:
    """Problems with a ``dokimi:typecheck`` task's own fields (checked by ``eval check``)."""
    problems = []
    if raw.get("tool", TOOL) != TOOL:
        problems.append(f"tool must be {TOOL!r}: basedpyright starts a process, which the grader does not "
                        f"(the L0 check runs it), not {raw.get('tool')!r}")
    pin = pinned_mypy(raw)
    if not isinstance(pin, str) or not pin.strip():
        problems.append(f'{PIN_KEY} must be the pinned mypy version, e.g. "2.4.0"; `version` is the revision')
    paths = raw.get("paths")
    if not isinstance(paths, list) or not paths or not all(_safe_path(p) for p in paths):
        problems.append("paths must be a non-empty list of workspace-relative file paths")
    elif len({posixpath.normpath(p) for p in paths}) != len(paths):  # "a.py" and "./a.py": one file, a duplicate module
        problems.append("paths must be distinct after normalising (\"a.py\" and \"./a.py\" are one file)")
    return problems


def _name(text: str, sep: str) -> str:
    """A diagnostic's file name as the listed names are: POSIX separators, normalised. Only ``sep`` (the native
    separator, which mypy prints on Windows) is converted, so a backslash in a POSIX name stays one."""
    return posixpath.normpath(text.replace(sep, "/"))


def _split(line: str, listed: set[str] | None, root: str, sep: str = os.sep) -> tuple[str, re.Match[str]] | None:
    """The file a mypy line is about, and the match of the diagnostic after it; None for a line that is not one.

    With ``listed``, the file is a listed name, normalised as the names are: a name may hold ": error: " itself, so
    the first separator in the line is not always the end of the name. Each separator is tried as the end of the
    name, and the last one that gives a listed name is taken (the longest name)."""
    if listed is None:
        m = _ERROR.match(line)
        if m is None:
            return None
        name = m.group("file")
        return _name(name[len(root):] if name.startswith(root) else name, sep), m
    text = line[len(root):] if line.startswith(root) else line
    best: tuple[str, re.Match[str]] | None = None
    for k, ch in enumerate(text):
        if ch != ":":
            continue
        tail = _TAIL.match(text[k:])
        name = _name(text[:k], sep)
        if tail is not None and name in listed:
            best = (name, tail)
    return best


def _errors(stdout: str, listed: set[str] | None, root: str, sep: str = os.sep) -> list[dict[str, Any]]:
    """The error lines of mypy's output on a listed file (any file when ``listed`` is None), in output
    order; ``root`` is stripped from the names, and ``sep`` (the separator mypy printed) is read as ``/``."""
    out = []
    for line in stdout.splitlines():
        hit = _split(line, listed, root, sep)
        if hit is None:
            continue
        name, m = hit
        if listed is None or name in listed:
            out.append({"file": name, "line": int(m.group("line") or 0),
                        "code": m.group("code") or "", "message": m.group("message")})
    return out


def _package_roots(workspace: Path, paths: list[str]) -> list[Path]:
    """For each listed file inside regular packages (``__init__.py``), the directory above its top package.

    A namespace directory (no ``__init__.py``) is not a package root: its files are named from the workspace, as
    an import names them, and nothing above them is added."""
    roots: list[Path] = []
    for p in paths:
        top = None
        d = (workspace / p).parent
        while d != workspace and (d / "__init__.py").is_file():
            top = d
            d = d.parent
        if top is not None and top.parent != workspace and top.parent not in roots:
            roots.append(top.parent)
    return roots


def _comments(text: str) -> list[tuple[int, str]]:
    """The comments of a Python source, with their lines: a marker inside a string or a docstring is not one.
    A source the tokenizer cannot read is taken line by line, so a marker in it still counts."""
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        return [(tok.start[0], tok.string) for tok in tokens if tok.type == tokenize.COMMENT]
    except (tokenize.TokenError, SyntaxError):
        return list(enumerate(text.splitlines(), 1))


def _no_type_check(text: str) -> list[int]:
    """The lines where a source names ``no_type_check`` as code (not in a comment or a string); line by line for a
    source the tokenizer cannot read."""
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        return [tok.start[0] for tok in tokens if tok.type == tokenize.NAME and tok.string == _NO_TYPE_CHECK]
    except (tokenize.TokenError, SyntaxError):
        return [n for n, line in enumerate(text.splitlines(), 1) if _NO_TYPE_CHECK in line]


def _checking(node: ast.expr) -> bool:
    """True for the name ``TYPE_CHECKING`` or ``MYPY``, bare or as an attribute (``typing.TYPE_CHECKING``)."""
    name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
    return name in _ALWAYS_TRUE


def _static(node: ast.expr) -> bool | None:
    """The value mypy gives a condition built from ``TYPE_CHECKING`` with ``not``, ``and`` and ``or``; None when it
    depends on anything else (``TYPE_CHECKING or x`` is true, ``not TYPE_CHECKING and x`` false)."""
    if _checking(node):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _static(node.operand)
        return None if value is None else not value
    if isinstance(node, ast.BoolOp):
        values = [_static(v) for v in node.values]
        decides = isinstance(node.op, ast.Or)  # one true operand decides an or, one false an and
        return decides if decides in values else (not decides) if all(v is (not decides) for v in values) else None
    return None


def _unchecked(text: str) -> list[int]:
    """The lines of an ``if`` whose branch mypy never checks: the body when its condition is false by
    ``TYPE_CHECKING`` (``if not TYPE_CHECKING:``), the ``else`` when it is true. A source that does not parse has none."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    return [node.lineno for node in ast.walk(tree) if isinstance(node, ast.If)
            and (_static(node.test) is False or (_static(node.test) is True and node.orelse))]


def _image_provides(name: str) -> bool:
    """True when the image's site-packages provides the top-level module ``name``. The module is found, not imported;
    a dotted name is not looked up (find_spec would import its parent)."""
    if not name.isidentifier():
        return False
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):  # a module in sys.modules without a spec
        return False
    if spec is None:
        return False
    found = [spec.origin or "", *(spec.submodule_search_locations or [])]
    site = [Path(sysconfig.get_path(key)).resolve() for key in ("purelib", "platlib")]
    return any(os.path.isabs(loc) and Path(loc).resolve().is_relative_to(d) for loc in found for d in site)


def _installed_from(dist: str, workspace: Path) -> bool:
    """True when distribution ``dist`` was installed from the workspace directory or one inside it (``pip install .``
    or ``-e .`` there): its ``direct_url.json`` has ``dir_info`` and a ``file:`` URL under the workspace."""
    try:
        info = json.loads(importlib.metadata.distribution(dist).read_text("direct_url.json") or "{}")
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return False
    url = urllib.parse.urlparse(info.get("url", "")) if isinstance(info, dict) and "dir_info" in info else None
    return (url is not None and url.scheme == "file"
            and Path(urllib.request.url2pathname(url.path)).resolve().is_relative_to(workspace))


def _shadows(module: str, workspace: Path) -> bool:
    """True when a workspace module named ``module`` replaces one the image has: a standard-library one, or one its
    site-packages provides, unless every distribution of it is the repository itself, installed from the workspace."""
    if module in sys.stdlib_module_names:
        return True
    if not _image_provides(module):
        return False
    dists = importlib.metadata.packages_distributions().get(module, [])
    return not dists or not all(_installed_from(d, workspace) for d in dists)


def _unlistable(error: OSError) -> None:
    """``os.walk``'s ``onerror``: a directory that cannot be listed is an error, not a tree without its files."""
    raise error


def _reachable(workspace: Path, listed: list[str]):
    """``os.walk`` of the workspace without a dot directory (``.venv``, ``.git``) that holds no listed file: no import
    names a dot directory, so mypy reads nothing under it. A directory it walks and cannot list raises its OSError."""
    keep = [workspace / p for p in listed]
    for dirpath, dirnames, filenames in os.walk(workspace, onerror=_unlistable):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") or any(k.is_relative_to(Path(dirpath, d)) for k in keep)]
        yield dirpath, dirnames, filenames


def _silenced(workspace: Path, listed: list[str]) -> list[str]:
    """Where the workspace silences mypy: ``file:line`` for a comment or a branch mypy never checks, the path for a
    stub (``.pyi`` shadows a module)
    or for a top-level module named as a standard-library one or one the image's site-packages provides
    (``json.py``, ``requests/__init__.py``; not the repository installed from the workspace), on the workspace or a
    source root.

    Both are refused: mypy_path puts the workspace first, so ``__getattr__ -> Any`` hides every attribute."""
    found = []
    for p in listed:
        text = (workspace / p).read_text(encoding="utf-8", errors="replace")
        found += [f"{p}:{n}" for n, comment in _comments(text) if _SILENCE.search(comment)]
        found += [f"{p}:{n}" for n in _no_type_check(text)]
        found += [f"{p}:{n}" for n in _unchecked(text)]
    for dirpath, _, filenames in _reachable(workspace, listed):
        found += [Path(dirpath, name).relative_to(workspace).as_posix() for name in filenames if name.endswith(".pyi")]
    for base in (workspace, *_package_roots(workspace, listed)):
        for entry in sorted(base.iterdir()) if base.is_dir() else []:
            module = entry.stem if entry.suffix == ".py" else entry.name if (entry / "__init__.py").is_file() else ""
            if _shadows(module, workspace):
                found.append(entry.relative_to(workspace).as_posix())
    return found


def _links_outside(workspace: Path, listed: list[str]) -> list[str]:
    """The symbolic links under the (resolved) workspace, a link to a directory included, whose target lies outside
    it. mypy follows an import through a link, so a link to a file this run cannot see (a hidden repair) would be read
    as the agent's own code, unlisted modules included. A link whose target stays inside is read as the file it names."""
    found = []
    for dirpath, dirnames, filenames in _reachable(workspace, listed):
        for name in (*dirnames, *filenames):
            path = Path(dirpath, name)
            if path.is_symlink() and not path.resolve().is_relative_to(workspace):
                found.append(path.relative_to(workspace).as_posix())
    return found


def grade(task: dict[str, Any], task_dir: Path, answer: str, run_dir: Path | None = None) -> dict[str, Any]:
    """Type-check the listed files in the workspace of ``run_dir``; the grader's result dict."""
    del task_dir, answer  # the answer is not read: the workspace is the subject
    problems = task_problems(task)
    if problems:
        raise ValueError("; ".join(problems))
    import mypy.version
    from mypy import api

    if PIN_KEY not in task:
        # Deprecated: a task written before PIN_KEY existed pins through its ``version``. The note goes to the
        # run log (stderr) so the author sees it on each grade; set ``mypy_version`` and keep ``version`` as the revision.
        print(f"dokimi:typecheck: the mypy pin is read from `{LEGACY_PIN_KEY}`, which is deprecated; "
              f"set `{PIN_KEY}` in task.json", file=sys.stderr)
    if mypy.version.__version__ != pinned_mypy(task):
        raise ValueError(f"the image's mypy is {mypy.version.__version__}, the task pins {pinned_mypy(task)}")
    linked_root = Path(run_dir or "/eval/run") / "workspace"  # unresolved: a link at the root must be seen
    workspace = linked_root.resolve()  # absolute: mypy gets these paths
    paths = [posixpath.normpath(p) for p in task["paths"]]
    # is_file() and mypy both follow links, and the grading container mounts the hidden reference: a listed path
    # with a link on the way (or a linked root) is missing, never read.
    missing = [p for p in paths
               if _linked_on_the_way(linked_root, linked_root / p) or not (workspace / p).is_file()]
    present = [p for p in paths if p not in missing]
    errors: list[dict[str, Any]] = []
    if present:
        outside = _links_outside(workspace, present)
        if outside:  # refused, not missing: the import of an unlisted module through it would be graded
            raise ValueError(f"{outside[0]} is a symbolic link to a file outside the workspace; mypy would follow it "
                             "to content this run cannot see")
        cache = tempfile.mkdtemp(prefix="dokimi-mypy-")
        neutral = tempfile.mkdtemp(prefix="dokimi-mypy-cfg-")
        limit = sys.getrecursionlimit()  # mypy's main raises it for the whole process
        # mypy also sets gc.set_threshold(200000, ...) and, on its first build, disables gc until the graph loads (a
        # blocking error leaves it off): both are restored, and mypy's garbage is collected
        thresholds, collecting = gc.get_threshold(), gc.isenabled()
        # mypy reads MYPYPATH ahead of mypy_path, so an externally supplied stub directory could stand in for a
        # module the image lacks: it is out of the run, and restored afterwards.
        mypypath = os.environ.pop("MYPYPATH", None)
        try:
            # Neutral config: the subject's mypy.ini, pyproject.toml and the host's user config are not read.
            # mypy_path is the workspace and each regular package's source root (src/ for src/pkg/__init__.py).
            roots = [*_package_roots(workspace, present), workspace]
            bad = [str(r) for r in roots if re.search("[,:]", os.path.splitdrive(str(r))[1])]
            if bad:  # mypy splits mypy_path on , and :, so such a root would be read as two
                raise ValueError(f"a source root has , or : in its name, which mypy_path cannot hold: {bad[0]}")
            config = Path(neutral, "mypy.ini")
            config.write_text(f"[mypy]\nmypy_path = {':'.join(str(r) for r in roots)}\n", encoding="utf-8", errors="strict")
            # plain lines: the image's MYPY_FORCE_COLOR would put escapes around the file name and the marker
            stdout, stderr, status = api.run(["--no-incremental", "--no-color-output", f"--cache-dir={cache}",
                                              f"--config-file={config}", "--explicit-package-bases",
                                              "--check-untyped-defs",  # as L0: stripped annotations hide nothing
                                              "--disable-error-code=import-untyped",  # no py.typed: Any, not an error
                                              "--show-absolute-path",  # cwd-independent names, matched to the listed ones
                                              *[str(workspace / p) for p in present]])
        finally:
            sys.setrecursionlimit(limit)
            gc.set_threshold(*thresholds)
            (gc.enable if collecting else gc.disable)()
            gc.collect()
            if mypypath is not None:
                os.environ["MYPYPATH"] = mypypath
            shutil.rmtree(cache, ignore_errors=True)
            shutil.rmtree(neutral, ignore_errors=True)
        # 2 is also what mypy gives for a blocking source error (a syntax error, a duplicate module): those
        # are diagnostics like any other. A 2 with no diagnostic line is mypy itself failing.
        if status not in (0, 1) and not any(": error: " in line for line in stdout.splitlines()):
            raise RuntimeError(f"mypy exited {status}: {stderr[-300:]}")
        root = str(workspace) + os.sep
        errors = _errors(stdout, set(present), root)
        if status == 2 and not errors:
            # mypy stopped at a blocking error in a file it did not reach ("errors prevented further
            # checking"): the listed files were not checked, so that error is the grade's
            errors = _errors(stdout, None, root)
    silenced = _silenced(workspace, present)
    shown = [f"{e['file']}:{e['line']}: {e['message']}" + (f" [{e['code']}]" if e["code"] else "") for e in errors]
    shown += [f"{s}: mypy is silenced here (fix the code instead)" for s in silenced]
    return {"pass": not errors and not missing and not silenced, "n_errors": len(errors), "n_missing": len(missing),
            "n_suppressions": len(silenced), "n_files": len(paths), "errors": shown[:MAX_ERRORS], "missing": missing,
            "tool": TOOL, "tool_version": mypy.version.__version__}


def _linked_on_the_way(workspace: Path, dest: Path) -> bool:
    """True when the workspace root, a directory on the way to ``dest``, or ``dest`` itself is a symbolic link:
    a copy would then write to the link's target, which can lie outside the workspace."""
    if workspace.is_symlink():
        return True
    current = workspace
    for part in dest.relative_to(workspace).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def oracle(task: dict[str, Any], task_dir: Path, run_dir: Path | None = None) -> str:
    """No reference answer: the grade reads the workspace only. A task with a ``reference/`` directory
    has its files copied over the workspace first, so the reference repair is what gets graded. A destination
    reached through a symbolic link in the workspace is refused before anything is copied. A symbolic link in the
    reference is refused too: copytree would follow it, and the entries behind it are not walked here. A directory
    of the reference that cannot be listed is refused the same way (a ValueError), so no link behind it goes unseen."""
    reference = task_dir / REFERENCE_DIR
    if reference.is_dir() and run_dir is not None:
        workspace = Path(run_dir) / "workspace"
        # checked even for an empty reference: copytree still copies the mode onto a linked root
        if _linked_on_the_way(workspace, workspace):
            raise ValueError("the workspace is a symbolic link; the reference would be written through it")

        def refuse(error: OSError) -> None:
            where = Path(str(error.filename)).relative_to(reference).as_posix()
            raise ValueError(f"{REFERENCE_DIR}{'' if where == '.' else '/' + where} cannot be listed: "
                             f"{error.strerror}") from error

        for top, dirs, names in os.walk(reference, onerror=refuse):  # directories too: copytree makes one through a link
            for name in (*dirs, *names):
                source = Path(top, name)
                if source.is_symlink():
                    raise ValueError(f"reference/{source.relative_to(reference).as_posix()} is a symbolic link; "
                                     "the reference is copied without links")
                dest = workspace / source.relative_to(reference)
                if _linked_on_the_way(workspace, dest):
                    raise ValueError(f"{dest.relative_to(workspace).as_posix()} would be written through a "
                                     "symbolic link in the workspace")
        shutil.copytree(reference, workspace, dirs_exist_ok=True)
    return ""


GRADERS = {"typecheck": grade}
ORACLES = {"typecheck": oracle}
