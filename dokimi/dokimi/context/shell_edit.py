# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Identify the file operands of in-place sed and perl commands."""

import re

OPERATORS = {"|", "||", "&&", ";", "&", ">", ">>", ">|", ">&", "<", "<<", "&>", "&>>", "(", ")"}
_SCRIPT_OPTIONS = {"-e", "-f", "--expression", "--file"}
#: A script given in the same word as its option: `-es/a/b/`, `-fa.sed`, `--expression=s/a/b/`.
_SCRIPT_ATTACHED = re.compile(r"^(?:--expression=|--file=|-[nEsrzu]*[ef]\S)")


def edited_files(args: list[str]) -> list[str]:
    """The files named after an in-place edit's options. Its script is the first word unless `-e` / `-f`
    gives one, and is not a file; a digit before a redirect is a stream number, not a file. An empty
    word is the BSD `sed -i ''` suffix."""
    files, script_given, i = [], False, 0
    while i < len(args) and args[i] not in OPERATORS:
        w = args[i]
        if w in _SCRIPT_OPTIONS:
            script_given, i = True, i + 2
            continue
        if _SCRIPT_ATTACHED.match(w):
            script_given, i = True, i + 1
            continue
        if not w or w.startswith("-") or (w.isdigit() and i + 1 < len(args) and args[i + 1] in OPERATORS):
            i += 1
            continue
        files.append(w)
        i += 1
    return files if script_given else files[1:]
