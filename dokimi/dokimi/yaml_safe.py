# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The no-alias YAML load for task content and repo config: an alias is refused, and so is nesting too deep to load.

An alias expands into a shared object, so a few hundred bytes of nested aliases cost exponential time
and memory, and a self-referencing one recurses without end. PyYAML also spends a Python frame per
level of nesting, so deep input ends in ``RecursionError``. :func:`load_no_alias_yaml` raises one
refusal, :class:`YamlRefused`, for both, so a caller catches one class and names the file.
"""

from __future__ import annotations

from typing import Any

import yaml


class YamlRefused(yaml.MarkedYAMLError):
    """Input :func:`load_no_alias_yaml` refuses: an anchor or alias, or nesting too deep to load.

    ``too_deep`` tells the two apart, for a caller that words each one differently.
    """

    def __init__(self, problem: str, mark: yaml.Mark | None = None, *, too_deep: bool = False) -> None:
        super().__init__(None, None, problem, mark)
        self.too_deep = too_deep


class _NoAliasLoader(yaml.SafeLoader):
    """A safe loader that refuses aliases."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise YamlRefused("anchors and aliases are not supported", self.peek_event().start_mark)
        return super().compose_node(parent, index)


def load_no_alias_yaml(text: str) -> Any:
    """``yaml.safe_load`` of *text*, but an alias or a nesting too deep to load raises :class:`YamlRefused`."""
    loader = _NoAliasLoader(text)
    try:
        return loader.get_single_data()
    except RecursionError as exc:
        raise YamlRefused("nested too deeply to load", too_deep=True) from exc
    finally:
        loader.dispose()  # mutation-ok[delete-statement]: frees the parser state, which nothing reads after the load
