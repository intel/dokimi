# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for scripts/mutate_changed.py: values no test can tell from their mutants (``flush=``, ``__all__``)."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mutate_changed.py"
_spec = importlib.util.spec_from_file_location("mutate_changed_inert", _SCRIPT)
assert _spec and _spec.loader
mc = importlib.util.module_from_spec(_spec)
sys.modules["mutate_changed_inert"] = mc
_spec.loader.exec_module(mc)


def _after(src: str, op: str) -> set[str]:
    """The mutated line of ``src`` for each mutant of ``op``; every mutant must still parse."""
    out = set()
    for m in mc.mutants_for("x.py", src, set(range(1, src.count("\n") + 1))):
        ast.parse(mc.apply(src, m))
        if m.op == op:
            out.add(mc.apply(src, m).splitlines()[m.line - 1].strip())
    return out


@pytest.mark.parametrize("call", ["print(x + 1, flush=True)", "log.info(x + 1, flush=True)", "logging.warning(x + 1, flush=True)"])
def test_flush_of_a_print_or_log_call_is_not_flipped_but_its_other_nodes_are(call: str) -> None:
    assert _after(call + "\n", "flip-bool") == set()
    assert _after(call + "\n", "swap-addsub") == {call.replace("x + 1", "x - 1")}


@pytest.mark.parametrize("call", ["f(flush=True)", "sys.stdout.write(x, flush=True)", "self.flush(flush=True)", "warnings.append(x, flush=True)"])
def test_flush_of_a_call_that_is_not_a_log_call_is_still_flipped(call: str) -> None:
    assert _after(call + "\n", "flip-bool") == {call.replace("True", "False")}


def test_only_the_flush_keyword_of_a_print_is_left_unflipped() -> None:
    assert _after("print(x, sep=True, flush=True)\n", "flip-bool") == {"print(x, sep=False, flush=True)"}


@pytest.mark.parametrize("line", ['__all__ = ["a", "b"]', '__all__: list[str] = ["a", "b"]', '__all__ += ["a", "b"]', '__all__ = ("a", "b")'])
def test_the_names_assigned_to_all_are_not_dropped(line: str) -> None:
    assert _after(line + "\n", "drop-element") == set()


def test_a_collection_shared_with_another_target_of_a_chained_assignment_still_loses_an_element() -> None:
    assert _after('__all__ = names = ["a", "b"]\n', "drop-element") == {'__all__ = names = ["b"]', '__all__ = names = ["a"]'}
    assert _after('names = __all__ = ["a", "b"]\n', "drop-element") == {'names = __all__ = ["b"]', 'names = __all__ = ["a"]'}
    assert _after('__all__ = __all__ = ["a", "b"]\n', "drop-element") == set()


def test_an_augmented_all_of_an_aliased_list_still_loses_an_element() -> None:
    src = 'names = ["a"]\n__all__ = names\n__all__ += ["b", "c"]\n'
    assert _after(src, "drop-element") == {'__all__ += ["c"]', '__all__ += ["b"]'}
    assert _after('__all__ = ["a"]\n__all__ += ["b", "c"]\n', "drop-element") == set()


@pytest.mark.parametrize("first", ['__all__ = names = ["a"]', 'names = __all__ = ["a"]'])
def test_an_augmented_all_after_a_chained_literal_assignment_still_loses_an_element(first: str) -> None:
    got = _after(first + '\n__all__ += ["b", "c"]\n', "drop-element")
    assert {'__all__ += ["c"]', '__all__ += ["b"]'} <= got
    assert _after('__all__ = __all__ = ["a"]\n__all__ += ["b", "c"]\n', "drop-element") == set()


def test_an_augmented_all_read_through_another_name_still_loses_an_element() -> None:
    got = _after('__all__ = ["a"]\nnames = __all__\n__all__ += ["b", "c"]\n', "drop-element")
    assert {'__all__ += ["c"]', '__all__ += ["b"]'} <= got


@pytest.mark.parametrize("first", ['__all__ = ["a", "b"]', '__all__: list[str] = ["a", "b"]'])
def test_an_initial_all_read_through_another_name_still_loses_an_element(first: str) -> None:
    got = _after(first + "\nnames = __all__\ndef get_names():\n    return names.copy()\n", "drop-element")
    assert got == {first.replace('"a", ', ""), first.replace(', "b"', "")}


@pytest.mark.parametrize("first", ['__all__, other = names, None', 'other, __all__ = None, names', '(__all__, other), third = (names, None), 1', '[__all__] = [names]'])
def test_an_augmented_all_bound_by_destructuring_still_loses_an_element(first: str) -> None:
    got = _after('names = ["a"]\n' + first + '\n__all__ += ["b", "c"]\n', "drop-element")
    assert got == {'__all__ += ["c"]', '__all__ += ["b"]'}


def test_a_collection_assigned_to_another_name_still_loses_an_element() -> None:
    assert _after('ALL = ["a", "b"]\n', "drop-element") == {'ALL = ["b"]', 'ALL = ["a"]'}
    assert _after('__all__ = sorted(["a", "b"])\n', "drop-element") == {'__all__ = sorted(["b"])', '__all__ = sorted(["a"])'}
    assert _after('x.__all__ = ["a", "b"]\n', "drop-element") == {'x.__all__ = ["b"]', 'x.__all__ = ["a"]'}


@pytest.mark.parametrize("src", ['def f():\n    __all__ = ["a", "b"]\n    return __all__\n', 'class C:\n    __all__: list = ["a", "b"]\n'])
def test_a_list_named_all_inside_a_function_or_class_still_loses_an_element(src: str) -> None:
    assert len(_after(src, "drop-element")) == 2
    assert _after('if X:\n    __all__ = ["a", "b"]\n', "drop-element") == set()
    assert _after("def f():\n    print(x, flush=True)\n", "flip-bool") == set()
