# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Values whose mutants no test can tell from the original, for ``mutate_changed.py``."""

from __future__ import annotations

import ast
from collections.abc import Iterator

# Calls whose removal no test should notice: a log line is not behaviour.
_LOG_ROOTS = frozenset({"log", "logger", "logging", "warnings", "_log", "_logger", "LOG", "LOGGER"})
_LOG_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"})


def is_log_call(call: ast.Call) -> bool:
    """A log call, or a bare ``print``: a line of output is pinned by the test that reads the output, or by none."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "print"
    if not isinstance(func, ast.Attribute) or func.attr not in _LOG_METHODS:  # `warnings.append` collects results
        return False
    while isinstance(func, ast.Attribute):
        func = func.value
    return isinstance(func, ast.Name) and func.id in _LOG_ROOTS


def _is_all(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "__all__"


def all_is_aliased(tree: ast.AST) -> bool:
    """``__all__ = names``, ``__all__ = names = [...]``, ``__all__, other = names, None`` or ``names = __all__``: a later ``__all__ += [...]`` extends ``names`` in place, which application code can read."""
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id == "__all__" and isinstance(n.ctx, ast.Load):  # any read can keep a reference
            return True
        if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            plain = all(_is_all(t) for t in targets) and isinstance(n.value, (ast.List, ast.Tuple, ast.Set))
            if not plain and any(_is_all(x) for t in targets for x in ast.walk(t)):  # also inside a destructuring target
                return True
    return False


def inert_nodes(node: ast.AST, aliased: bool = False, module: bool = True) -> Iterator[ast.AST]:
    """Values no test can tell from their mutants: ``flush=`` of a log call or ``print``, what a module-level (``module``) assignment gives ``__all__`` (unless ``aliased``, when application code can read it)."""
    if isinstance(node, ast.Call) and is_log_call(node):
        for keyword in node.keywords:
            if keyword.arg == "flush":
                yield keyword.value
    elif module and not aliased:
        if isinstance(node, ast.Assign) and all(_is_all(t) for t in node.targets):
            yield node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and _is_all(node.target) and node.value:
            yield node.value
