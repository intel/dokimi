# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Which lines of one module end the process: the AST scan behind the exit-site rule.

Used by the architecture, exit-site and named-exit-status tests. No scanned import is run.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator, Sequence
from importlib.util import resolve_name


#: The exit helper: its own raise is not counted, a call to it is (like SPAWN_WRAPPER).
EXIT_HELPER = "dokimi.exit_codes"

_INTERACTIVE_EXIT_CALLS = {("builtins", "exit"), ("builtins", "quit")}
_STATUS_CALLS = {("sys", "exit"), ("os", "_exit")} | _INTERACTIVE_EXIT_CALLS
_EXIT_CALLS = _STATUS_CALLS | {(EXIT_HELPER, "usage_exit")}
_OUTPUT_STATUS_POSITIONS = {  # the position of each helper's ``code`` parameter
    ("dokimi.commands._output", "save_artifact_or_exit"): 3,
    ("dokimi.commands._output", "write_text_or_exit"): 2,
}
_OUTPUT_STATUS_CALLS = set(_OUTPUT_STATUS_POSITIONS)
_BINDABLE_EXIT_CALLS = _EXIT_CALLS | _OUTPUT_STATUS_CALLS
_EXIT_MODULES = {m for m, _ in _BINDABLE_EXIT_CALLS}


_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, *_COMPREHENSIONS)
_FUNC_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _header_roots(node: ast.AST) -> list[ast.AST]:
    """The parts of a def, class or comprehension that Python evaluates in the enclosing scope."""
    if isinstance(node, ast.ClassDef):
        return [*node.bases, *node.keywords, *node.decorator_list]
    if isinstance(node, _COMPREHENSIONS):
        return [node.generators[0].iter]  # only the outermost iterable
    args = node.args
    named = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    roots = [*args.defaults, *(d for d in args.kw_defaults if d is not None)]
    roots += [a.annotation for a in named if a is not None and a.annotation is not None]
    if not isinstance(node, ast.Lambda):
        roots += [*node.decorator_list, *([node.returns] if node.returns is not None else [])]
    return roots


def _own_nodes(root: ast.AST) -> list[ast.AST]:
    """``root`` and its descendants up to a nested scope, which is listed but not entered."""
    found, stack = [], [root]
    while stack:
        node = stack.pop()
        found.append(node)
        if not isinstance(node, _SCOPE_NODES):
            stack.extend(ast.iter_child_nodes(node))
    return found


def _scope_owners(tree: ast.Module, nodes: Sequence[ast.AST]) -> dict[int, ast.AST]:
    """``id(node) -> `` the function, lambda, class, comprehension or module whose names ``node`` binds or uses."""
    owner: dict[int, ast.AST] = {}
    stack: list[tuple[ast.AST, ast.AST]] = [(tree, tree)]
    while stack:
        node, scope = stack.pop()
        for child in ast.iter_child_nodes(node):
            owner[id(child)] = scope
            stack.append((child, child if isinstance(child, _SCOPE_NODES) else scope))
    for scope in nodes:  # outer scopes first, so a header is moved from its final owner
        if isinstance(scope, _SCOPE_NODES):
            for root in _header_roots(scope):
                for node in _own_nodes(root):
                    owner[id(node)] = owner[id(scope)]
    return owner


#: ``(id of the scope, name) -> [(pos, kind, payload)]``; ``pos`` is where the binding takes effect.
#: The kinds and their payloads are described in the docstring of ``_bind``.
ExitTable = dict[tuple[int, str], list[tuple[tuple[int, int], str, object]]]
#: A binding moved to another scope runs when its function is called, after any statement of the module.
_LATER = (10**9, 0)


def _at(node: ast.AST) -> tuple[int, int]:
    return (node.lineno, node.col_offset)


def _after(node: ast.AST) -> tuple[int, int]:
    """Where the bindings of a statement or a name take effect: after its value is evaluated."""
    return (node.end_lineno, node.end_col_offset)


def _bind(table: ExitTable, scope: ast.AST, name: str, pos: tuple[int, int], kind: str, payload: object = None) -> None:
    """Record a binding of ``name`` in ``scope`` at ``pos``.

    Kinds: ``mod`` (payload: modules), ``del`` (the name is unbound again), ``fn`` (payload: ``(module, attr)`` of an exit callable), ``sysexit``
    (SystemExit, a name for it, or an instance), ``other`` (any other binding, with the expression for assignments), and
    ``global`` / ``nonlocal`` (payload: the scope the name is declared in, where it is bound).
    """
    table.setdefault((id(scope), name), []).append((pos, kind, payload))


def _import_module(node: ast.ImportFrom, package: str | None) -> str | None:
    if not node.level:
        return node.module
    if package is None:
        return {"exit_codes": EXIT_HELPER, None: "dokimi"}.get(node.module)
    if node.level > len(package.split(".")):
        return None
    return resolve_name("." * node.level + (node.module or ""), package)


def _import_bindings(node: ast.Import | ast.ImportFrom, scope: ast.AST, table: ExitTable, package: str | None) -> None:
    pos = _after(node)
    if isinstance(node, ast.Import):  # ``import sys as s`` binds s; ``import dokimi.exit_codes`` binds the root dokimi
        for a in node.names:
            name, module = (a.asname, a.name) if a.asname else (a.name.split(".")[0],) * 2
            _bind(table, scope, name, pos, "mod", frozenset({module}))
        return
    module = _import_module(node, package)
    for a in node.names:
        name = a.asname or a.name
        if (module, a.name) in _BINDABLE_EXIT_CALLS:  # ``from sys import exit as bye``
            _bind(table, scope, name, pos, "fn", (module, a.name))
        elif f"{module}.{a.name}" in _EXIT_MODULES:  # ``from dokimi import exit_codes as ec``
            _bind(table, scope, name, pos, "mod", frozenset({f"{module}.{a.name}"}))
        elif module == "builtins" and a.name == "SystemExit" and not node.level:  # ``from builtins import SystemExit as Stop``
            _bind(table, scope, name, pos, "sysexit")
        else:
            _bind(table, scope, name, pos, "other")


def _params(args: ast.arguments) -> list[str]:
    named = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    return [a.arg for a in named if a is not None]


def _late_targets(nodes: Sequence[ast.AST]) -> dict[int, tuple[int, int]]:
    """``id(name) -> pos`` for the names a for, with or augmented assignment binds: after the iterable, context or value."""
    late: dict[int, tuple[int, int]] = {}

    def mark(target: ast.AST, pos: tuple[int, int]) -> None:
        late.update((id(m), pos) for m in ast.walk(target) if isinstance(m, ast.Name))

    for n in nodes:
        if isinstance(n, (ast.For, ast.AsyncFor)):
            mark(n.target, _after(n.iter))
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for item in n.items:
                if item.optional_vars is not None:
                    mark(item.optional_vars, _after(item.context_expr))
        elif isinstance(n, ast.AugAssign):
            mark(n.target, _after(n.value))
    return late


def _capture_bindings(nodes: Sequence[ast.AST], owner: dict[int, ast.AST], table: ExitTable) -> None:
    """``case x:``, ``case [*x]:`` and ``case {**x}:`` bind x once the pattern has matched."""
    for n in nodes:
        if isinstance(n, (ast.MatchAs, ast.MatchStar, ast.MatchMapping)):
            name = n.rest if isinstance(n, ast.MatchMapping) else n.name
            if name:
                _bind(table, owner[id(n)], name, _after(n), "other")


def _shadowing_bindings(
    nodes: Sequence[ast.AST], owner: dict[int, ast.AST], table: ExitTable, assigned: set[int], package: str | None,
) -> None:
    """Every binding that is not a plain assignment of one name: imports, defs, parameters, loop, with and except targets."""
    bare = {id(n.target) for n in nodes if isinstance(n, ast.AnnAssign) and n.value is None}
    late = _late_targets(nodes)
    for n in nodes:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            _import_bindings(n, owner[id(n)], table, package)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # a def binds after its header, which the body follows; a class binds after its body has run
            at = _after(n) if isinstance(n, ast.ClassDef) else _at(n.body[0])
            _bind(table, owner[id(n)], n.name, at, "other", n)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            _bind(table, owner[id(n)], n.name, _at(n.body[0]), "other")
            _bind(table, owner[id(n)], n.name, _after(n), "del")  # Python clears the target when the handler ends
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Del):
            _bind(table, owner[id(n)], n.id, _after(n), "del")
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and id(n) not in assigned:
            # ``x: int`` binds nothing at run time outside a function, where it makes x local
            if id(n) not in bare or isinstance(owner[id(n)], _FUNC_NODES):
                _bind(table, owner[id(n)], n.id, late.get(id(n), _after(n)), "other")
        if isinstance(n, _FUNC_NODES):  # a parameter is local to its function, bound on entry
            for name in _params(n.args):
                _bind(table, n, name, _at(n), "other")


def _target_scope(scope: ast.AST, name: str, table: ExitTable) -> ast.AST:
    """The scope an assignment to ``name`` in ``scope`` binds: where ``global`` or ``nonlocal`` declared it, else ``scope``."""
    for b in table.get((id(scope), name), []):
        if b[1] in ("global", "nonlocal"):
            return b[2]
    return scope


#: What a name that nothing binds means: the builtin SystemExit, exit or quit, or the module sys or os.
_BUILTIN_NAMES = {
    "SystemExit": ("sysexit", None),
    "exit": ("fn", ("builtins", "exit")),
    "quit": ("fn", ("builtins", "quit")),
    "sys": ("mod", frozenset({"sys"})),
    "os": ("mod", frozenset({"os"})),
}


def _name_bindings(name: str, scope: ast.AST, pos: tuple[int, int], table: ExitTable,
                   owner: dict[int, ast.AST]) -> list[tuple[str, object]]:
    """The entries of ``x = name``: one for each binding that ``name`` may denote at ``pos``."""
    out: list[tuple[str, object]] = []
    for b in _candidates(name, scope, pos, table, owner):
        if b is None:  # the builtin of that name, where nothing binds it
            out.append(_BUILTIN_NAMES.get(name, ("other", None)))
        elif b[1] in ("sysexit", "fn", "mod"):
            out.append((b[1], b[2]))
        else:
            out.append(("other", None))
    return out


def _value_bindings(expr: ast.expr, scope: ast.AST, pos: tuple[int, int], table: ExitTable,
                    owner: dict[int, ast.AST]) -> list[tuple[str, object]]:
    """The (kind, payload) entries that ``x = expr`` gives x, one for each thing the value may be.

    SystemExit, an exit callable, a module, or other. A name may denote several bindings at once (a
    function reads an alias after any later rebinding of its source), so each one it may denote is kept.
    """
    if isinstance(expr, ast.Name):  # ``stop = exit_alias`` copies every binding the name may denote
        out = _name_bindings(expr.id, scope, pos, table, owner)
    else:
        out = [("sysexit", None)] if _is_sysexit_expr(expr, scope, pos, table, owner) else []
    if isinstance(expr, ast.Attribute):
        mods = _modules(ast.unparse(expr), scope, pos, table, owner)  # ``ec = dokimi.exit_codes``
        if mods:
            out.append(("mod", frozenset(mods)))
        for m in _modules(ast.unparse(expr.value), scope, pos, table, owner):  # ``stop = sys.exit``
            if (m, expr.attr) in _BINDABLE_EXIT_CALLS:
                out.append(("fn", (m, expr.attr)))
    return out or [("other", None)]


def _pairs(target: ast.expr, value: ast.expr) -> list[tuple[ast.Name, ast.expr]]:
    """The (name, value) pairs of ``target = value`` where both unpack literally: ``a, (b, c) = x, (y, z)``.

    A target that does not unpack against a literal of the same shape gives no pairs; its names bind as other names.
    """
    if isinstance(target, ast.Name):
        return [(target, value)]
    if not (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List))):
        return []
    if len(target.elts) != len(value.elts) or any(isinstance(e, ast.Starred) for e in [*target.elts, *value.elts]):
        return []
    return [pair for t, v in zip(target.elts, value.elts, strict=True) for pair in _pairs(t, v)]


def _assigned(assigns: list[tuple[ast.AST, list[ast.expr]]], owner: dict[int, ast.AST], table: ExitTable):
    """The ``(key, entry)`` each assignment makes against ``table``, in source order."""
    out = []
    for n, targets in sorted(assigns, key=lambda p: _after(p[0])):
        scope = owner[id(n)]
        if isinstance(n, ast.NamedExpr):  # a walrus binds in the nearest enclosing def, lambda, class or module
            while isinstance(scope, _COMPREHENSIONS):
                scope = owner[id(scope)]
        for t in targets:
            for name, expr in _pairs(t, n.value):
                target = _target_scope(scope, name.id, table)
                pos = _after(n) if target is scope else _LATER
                for kind, payload in _value_bindings(expr, owner[id(n)], _at(expr), table, owner):
                    out.append(((id(target), name.id), (pos, kind, expr if kind == "other" else payload)))
    return out


def _assignment_bindings(nodes: Sequence[ast.AST], owner: dict[int, ast.AST], table: ExitTable) -> None:
    """``x = value`` and ``(x := value)`` bind x to what the value is, once the value is evaluated.

    A value can name a binding that another assignment makes later in the source (a function may run after it),
    so the entries are recomputed until they settle: each pass reads the entries of the pass before it, then replaces them.
    """
    assigns: list[tuple[ast.AST, list[ast.expr]]] = []
    for n in nodes:
        if isinstance(n, ast.Assign):
            assigns.append((n, n.targets))
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
            assigns.append((n, [n.target]))
    entries: list[tuple[tuple[int, str], tuple]] = []
    for _ in range(len(assigns) + 1):
        fresh = _assigned(assigns, owner, table)
        for key, entry in entries:
            table[key].remove(entry)
        for key, entry in fresh:
            table.setdefault(key, []).append(entry)
        if fresh == entries:
            break
        entries = fresh


def _declared_scopes(tree: ast.Module, nodes: Sequence[ast.AST], owner: dict[int, ast.AST], table: ExitTable, kind: str,
                     assigns: frozenset | set = frozenset()) -> None:
    """``global x`` declares x in the module and ``nonlocal x`` in the nearest enclosing scope that binds it.

    The bindings made in the declaring scope move to that scope, where they run when the function is called. The
    declaration stays in the scope, so that its own uses resolve there. ``kind`` is ``global`` or ``nonlocal``;
    ``assigns`` holds the ``(scope id, name)`` that assignments bind, which also make a nonlocal binder.
    """
    for n in nodes:
        if not isinstance(n, (ast.Global, ast.Nonlocal)) or (kind == "global") != isinstance(n, ast.Global):
            continue
        scope = owner[id(n)]
        for name in n.names:
            target = tree if kind == "global" else _binder_above(scope, name, table, owner, assigns)
            if target is None or target is scope:
                continue
            # the declarations already in the scope stay there; only the bindings made in it move to the target
            held = table.pop((id(scope), name), [])
            table.setdefault((id(target), name), []).extend(
                (_LATER, k, p) for _, k, p in held if k not in ("global", "nonlocal"))
            table.setdefault((id(scope), name), []).extend(
                b for b in held if b[1] in ("global", "nonlocal"))
            table[(id(scope), name)].append((_at(n), kind, target))


def _binder_above(scope: ast.AST, name: str, table: ExitTable, owner: dict[int, ast.AST], assigns: set) -> ast.AST | None:
    outer = owner.get(id(scope))
    while outer is not None:
        # a class body is no binder for nonlocal: the functions inside it do not see its names
        # a scope that only declares the name (global or nonlocal) binds nothing: its bindings went elsewhere
        found = table.get((id(outer), name), [])
        if not isinstance(outer, ast.ClassDef) and (any(b[1] not in ("global", "nonlocal") for b in found) or (
                (id(outer), name) in assigns and not any(b[1] in ("global", "nonlocal") for b in found))):
            return outer
        outer = owner.get(id(outer))
    return None


def _exit_table(tree: ast.Module, nodes: Sequence[ast.AST], owner: dict[int, ast.AST],
                package: str | None = None) -> ExitTable:
    # the targets of an assignment with a value; ``x: int`` alone binds x (local to its function) as any other name
    assigned: set[int] = set()
    assigned_names: list[ast.Name] = []
    for n in nodes:
        if isinstance(n, ast.Assign):
            targets = n.targets
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
            targets = [n.target]
        else:
            continue
        value = n.value
        pairs = [name for t in targets for name, _ in _pairs(t, value)]
        assigned |= {id(name) for name in pairs}
        assigned_names += pairs
    table: ExitTable = {}
    _shadowing_bindings(nodes, owner, table, assigned, package)
    _capture_bindings(nodes, owner, table)
    _declared_scopes(tree, nodes, owner, table, "global")
    _declared_scopes(tree, nodes, owner, table, "nonlocal", {(id(owner[id(name)]), name.id) for name in assigned_names})
    _assignment_bindings(nodes, owner, table)
    return table


def _live(b, scope: ast.AST):
    """The binding a lookup reads, or None (the builtin) for a ``del`` at module level.

    A ``del`` in a function leaves its local unbound: reading it raises, so it is never the builtin. A ``del`` in a
    class body is not a live binding either: ``_candidates`` reads the enclosing scope instead.
    """
    if b[1] != "del":
        return b
    return (b[0], "other", None) if isinstance(scope, _FUNC_NODES) else None


def _read_in_scope(scope: ast.AST, use: ast.AST, pos: tuple[int, int], found: list, here: bool) -> list | None:
    """What a lookup of a name that ``scope`` binds (``found``) reads there, or None when no binding is live at ``pos``."""
    if not here:  # a function may run later: each exit-kind binding it can see counts
        exits = [b for b in found if b[1] != "other"] or found
        return [_live(b, scope) for b in sorted(exits, key=lambda b: b[0])]
    before = [b for b in found if b[0] <= pos]
    if before:  # every binding of the last statement that bound it: an alias may copy several
        last = max(b[0] for b in before)
        live = [b for b in before if b[0] == last]
        if isinstance(scope, ast.ClassDef):  # a class body's del unbinds its namespace: read the enclosing scope
            live = [b for b in live if b[1] != "del"]
        if live:
            return [_live(b, scope) for b in live]
    if scope is use and isinstance(use, _FUNC_NODES + _COMPREHENSIONS):  # a function's local, not bound yet
        return [(pos, "other", None)]
    return None


def _candidates(name: str, use: ast.AST, pos: tuple[int, int], table: ExitTable, owner: dict[int, ast.AST]) -> list:
    """The bindings that ``name`` may denote at ``pos`` in scope ``use``; a None in the list is the builtin.

    Python's scoping: the innermost scope that binds the name wins, unless it declares the name ``global`` or
    ``nonlocal``, which sends the lookup to the scope that binds it. In the use's own scope the last binding at
    or before ``pos`` decides, and a binding only after it leaves the name local and unbound there; a class body
    then reads the enclosing names, by position, as does a comprehension. Beyond a function, lambda or generator
    an enclosing scope may run after any rebinding, so every exit-kind binding of it is a candidate. A class body
    is seen only from its own statements, not from the functions inside it. A module-level name read before its
    first binding is the builtin of that name, since it is then unbound. A class body's del or cleared except target
    leaves the name to the enclosing scope, as LOAD_NAME does, not to the builtin.
    """
    scope, here = use, True
    while True:
        if scope is use or not isinstance(scope, ast.ClassDef):
            found = table.get((id(scope), name), [])
            declared = [b for b in found if b[1] in ("global", "nonlocal")]
            if declared and declared[-1][2] is not scope:
                scope, here = declared[-1][2], False
                continue
            if found:
                read = _read_in_scope(scope, use, pos, found, here)
                if read is not None:
                    return read
        if id(scope) not in owner:  # the module: no enclosing scope
            return [None]
        # a class body and a list, set or dict comprehension run in place, so the enclosing scope is read by position
        here = here and isinstance(scope, (ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp))
        scope = owner[id(scope)]


def _modules(text: str, scope: ast.AST, pos: tuple[int, int], table: ExitTable, owner: dict[int, ast.AST]) -> set[str]:
    """The modules a dotted name may stand for at this use: its import bindings, or sys and os when nothing binds them."""
    root, _, rest = text.partition(".")
    mods: set[str] = set()
    for b in _candidates(root, scope, pos, table, owner):
        if b is None:
            mods |= {text} if text in ("sys", "os") else set()
        elif b[1] == "mod":
            mods |= {f"{m}.{rest}" if rest else m for m in b[2]}
    return mods & _EXIT_MODULES if rest else mods  # ``sys.exit`` is an attribute, not a module


def _is_sysexit_expr(expr: ast.expr, scope: ast.AST, pos: tuple[int, int], table: ExitTable, owner: dict[int, ast.AST]) -> bool:
    """Whether ``expr`` is SystemExit, a name bound to it, or an instance of it (a call of either)."""
    if isinstance(expr, ast.Call):
        return _is_sysexit_expr(expr.func, scope, pos, table, owner)
    if isinstance(expr, ast.Name):
        return any(expr.id == "SystemExit" if b is None else b[1] == "sysexit"
                   for b in _candidates(expr.id, scope, pos, table, owner))
    if isinstance(expr, ast.Attribute):  # builtins.SystemExit, with ``import builtins``
        return expr.attr == "SystemExit" and "builtins" in _modules(ast.unparse(expr.value), scope, pos, table, owner)
    return False


def _calls_exit(node: ast.Call, scope: ast.AST, table: ExitTable, owner: dict[int, ast.AST],
                targets: set[tuple[str, str]] = _EXIT_CALLS) -> bool:
    func = node.func
    pos = _at(node)
    if isinstance(func, ast.Name):  # exit(), quit(), or a name bound to sys.exit and the like
        return any(("builtins", func.id) in targets if b is None else b[1] == "fn" and b[2] in targets
                   for b in _candidates(func.id, scope, pos, table, owner))
    return isinstance(func, ast.Attribute) and any(
        (m, func.attr) in targets for m in _modules(ast.unparse(func.value), scope, pos, table, owner))


def may_end_process(nodes: Iterable[ast.AST]) -> bool:
    """Every exit site names an exit callable, directly or where it creates an alias: false if none of ``nodes``
    (a module's ``ast.walk``) names one."""
    for node in nodes:
        if isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.alias):
            name = node.name
        else:
            continue
        if "exit" in name.lower() or "quit" in name.lower():
            return True
    return False


def _local_exit_returns(status: ast.expr, table: ExitTable, owner: dict[int, ast.AST]) -> Iterator[ast.Return]:
    """Returns of a local function called directly to produce an exit status."""
    if isinstance(status, ast.IfExp):
        yield from _local_exit_returns(status.body, table, owner)
        yield from _local_exit_returns(status.orelse, table, owner)
    if not isinstance(status, ast.Call) or not isinstance(status.func, ast.Name):
        return
    for binding in _candidates(status.func.id, owner[id(status)], _at(status), table, owner):
        if binding is not None and isinstance(function := binding[2], ast.FunctionDef):
            for stmt in function.body:
                yield from (node for node in _own_nodes(stmt) if isinstance(node, ast.Return))


def _status_values(expr: ast.expr, table: ExitTable, owner: dict[int, ast.AST],
                   seen: frozenset[ast.expr] = frozenset()) -> Iterator[ast.expr]:
    """The exit-status expression, following conditional arms and assignments to ordinary variables."""
    if expr in seen:
        return
    if isinstance(expr, ast.IfExp):
        for branch in (expr.body, expr.orelse):
            yield from _status_values(branch, table, owner, seen | {expr})
    elif isinstance(expr, ast.Name) and not expr.id.startswith("EXIT_"):
        for binding in _candidates(expr.id, owner[id(expr)], _at(expr), table, owner):
            if binding is not None and isinstance(value := binding[2], ast.expr):
                yield from _status_values(value, table, owner, seen | {expr})
    else:
        yield expr


def _has_nonzero_status(expr: ast.expr, table: ExitTable, owner: dict[int, ast.AST]) -> bool:
    for value in _status_values(expr, table, owner):
        if isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.USub):  # sys.exit(-1)
            value = value.operand
        if isinstance(value, ast.Constant) and type(value.value) is int and value.value != 0:
            return True
    return False


def _status_arguments(node: ast.Call, table: ExitTable, owner: dict[int, ast.AST]) -> list[ast.expr]:
    scope = owner[id(node)]
    if (_is_sysexit_expr(node.func, scope, _at(node), table, owner)
            or _calls_exit(node, scope, table, owner, _STATUS_CALLS)
            or isinstance(node.func, ast.Attribute) and node.func.attr in ("exit", "_exit")):
        keyword = "code" if _calls_exit(node, scope, table, owner, _INTERACTIVE_EXIT_CALLS) else "status"
        return node.args[:1] + [kw.value for kw in node.keywords if kw.arg == keyword]
    for target, position in _OUTPUT_STATUS_POSITIONS.items():
        if _calls_exit(node, scope, table, owner, {target}):
            return node.args[position:position + 1] + [kw.value for kw in node.keywords if kw.arg == "code"]
    return []


def literal_exit_status_lines(tree: ast.Module, *, package: str | None = None) -> Iterator[int]:
    """Lines that pass or return a nonzero literal exit status.

    An ``EXIT_*`` constant counts as a named status. Variable lookup uses source order and scopes
    as in the exit-site scan. It does not follow arbitrary expressions or branch-dependent assignments.
    Includes argparse's ``parser.exit``, module entry points, ``SystemExit`` constructors and
    the ``code`` argument of the CLI output helpers and interactive exit functions. ``package`` is
    the module's enclosing package, used to resolve relative imports.
    """
    nodes = list(ast.walk(tree))
    if not may_end_process(nodes):
        return
    owner = _scope_owners(tree, nodes)
    table = _exit_table(tree, nodes, owner, package)
    unevaluated = _unevaluated(tree, nodes, owner)
    for node in nodes:
        if not isinstance(node, ast.Call) or id(node) in unevaluated:
            continue
        statuses = _status_arguments(node, table, owner)
        if any(_has_nonzero_status(status, table, owner) for status in statuses):
            yield node.lineno
        for value in (value for status in statuses for value in _status_values(status, table, owner)):
            for result in _local_exit_returns(value, table, owner):
                if result.value is not None and _has_nonzero_status(result.value, table, owner):
                    yield result.lineno


def _unevaluated(tree: ast.Module, nodes: Sequence[ast.AST], owner: dict[int, ast.AST]) -> set[int]:
    """Ids of the annotations Python never runs: a local variable's, in any function (PEP 526), and, under
    ``from __future__ import annotations``, every annotation, which is kept as a string."""
    future = any(isinstance(s, ast.ImportFrom) and s.module == "__future__" and any(a.name == "annotations" for a in s.names)
                 for s in tree.body)
    roots: list[ast.AST] = []
    for n in nodes:
        if future and isinstance(n, _FUNC_NODES):
            args = n.args
            roots += [a.annotation for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
                      if a is not None and a.annotation is not None]
            if getattr(n, "returns", None) is not None:
                roots.append(n.returns)
        elif isinstance(n, ast.AnnAssign) and (future or isinstance(owner[id(n)], _FUNC_NODES)):
            roots.append(n.annotation)
    return {id(d) for r in roots for d in ast.walk(r)}


def exit_sites(tree: ast.Module, nodes: Sequence[ast.AST] | None = None) -> list[int]:
    """Lines that end the process: an exit call (by module attribute, through an alias, or builtin name) or a raise of SystemExit.

    The ``if __name__ == '__main__':`` block of a script is the process boundary of ``python -m``, so it is
    not counted, and neither is an annotation Python does not run: a local variable's, or any under
    ``from __future__ import annotations`` (its value is still scanned). Each name
    resolves by scope and by source position (see ``_candidates``): an import, a parameter or an assignment in one
    function does not change what another function's name means, a method does not see the names of its class
    body, and a binding that follows a use on the same line does not count for it. Linear, not control-flow aware:
    ``if c: e = SystemExit(2)`` then ``else: e = ValueError()`` is read as the else binding.

    Known gaps, where a real exit is missed: a module-level import followed by a later rebinding such as
    ``except ImportError: sys = None`` is read as the rebinding by the code after it; a subclass of SystemExit
    (``class E(SystemExit): pass``) is not known as an exit class. ``nodes`` is the tree's ``ast.walk``, if the
    caller has it.
    """
    nodes = list(ast.walk(tree)) if nodes is None else nodes
    guarded = {id(n) for stmt in tree.body
               if isinstance(stmt, ast.If) and ast.unparse(stmt.test) == "__name__ == '__main__'"
               for body_stmt in stmt.body for n in ast.walk(body_stmt)}
    owner = _scope_owners(tree, nodes)
    guarded |= _unevaluated(tree, nodes, owner)
    table = _exit_table(tree, nodes, owner)
    lines: list[int] = []
    raised: set[int] = set()  # the call of a raise is counted once, by the raise
    for node in nodes:
        if id(node) in guarded or id(node) in raised:
            continue
        if isinstance(node, ast.Raise) and node.exc is not None:
            if _is_sysexit_expr(node.exc, owner[id(node)], _at(node.exc), table, owner):
                lines.append(node.lineno)
                raised.add(id(node.exc))
        elif isinstance(node, ast.Call) and _calls_exit(node, owner[id(node)], table, owner):
            lines.append(node.lineno)
    return sorted(lines)
