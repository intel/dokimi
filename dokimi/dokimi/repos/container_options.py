# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Patterns of the options a ``docker run``, ``create`` or ``exec`` and an ``nsenter`` take, for the rules of :mod:`dokimi.repos.security` (#2151).

A setting counts before the image or container name only: the words after it are the container's own command. So a
pattern here walks the options from the opener, each with its value, and ends at the first other word.
The walk gives no word back, so a line is read once. A quote that a blank, an operator or the end follows closes the
quotes the command itself is in (``bash -c "docker run -d"``) and ends the walk, unless it starts a word and closes at
the end of one (``--label " a"``). A redirection (``>log``, ``2>&1``) is passed over with its file.
"""

from __future__ import annotations

import re

from .security_patterns import _DOCKER_RUN, BLANKS, QUOTE

#: After a quote that opens a part of a word: neither a blank, nor an operator, nor the end.
_OPENS = r"(?![\s;&|)]|$)"
#: The end of an option's name or value: a blank, a quote, an operator, a redirection or the end of the text.
_END = r"(?=[\s;&|)<>\"'`\\]|$)"
#: ``$(...)`` with one more level of parentheses inside: ``$(id -u)``, ``$(dirname $(pwd))``.
_SUBSTITUTION = r"\$\((?:[^()\n]|\([^()\n]*\))*+\)"
#: A quoted part that starts with a blank or an operator: its quote starts a word, and the closing one ends it.
_SPACED = (
    r"(?<![^\s=])(?:\"(?=[\s;&|)])(?:\\.|[^\"\\\n])*+\"|'(?=[\s;&|)])[^'\n]*+'|\\\"(?=[\s;&|)])[^\"\\\n]*+\\\")"
    r"(?=[\s;&|)<>\"'`:,]|$)")
#: One shell word, taken whole: plain characters, substitutions and quoted parts, with the blanks those hold.
_WORD = (
    r"(?>(?:[^\s\"'\\`;&|()<>$]|" + _SUBSTITUTION + r"|\$(?!\()|`[^`\n]*`"
    r"|\"" + _OPENS + r"(?:" + _SUBSTITUTION + r"|\\.|[^\"\\\n])*+\"|'" + _OPENS + r"[^'\n]*'"
    r"|\\\"" + _OPENS + r"[^\"\\\n]*\\\"|\\[^\"'\n]|" + _SPACED + r")+)")

#: A redirection with its file, descriptor or process: the shell takes it out of the command. A file ``nsenter`` or
#: ``docker run`` ends the walk as an option's value does below: a walk starts at that word too.
_REDIRECTION = (
    r"(?:\d++|&)?+(?:<>|>>?[|&]?|<{1,3}&?)[^\S\n]*+(?:[<>]\((?:[^()\n]|\([^()\n]*\))*+\)|" + _WORD
    + r"(?!(?<=\bnsenter)[\s<>&])(?!(?<=\bdocker)" + BLANKS + r"(?:run|create|exec)\b))")
#: What separates two words of a command: blanks, with any redirections among them.
_GAP = r"(?:[^\S\n]*+" + _REDIRECTION + r")*+" + BLANKS

#: Where a subcommand or a program name ends: ``run2>log`` is the word ``run2`` and a redirection of its output, not ``run``.
_NAMED = r"(?![\w-])"
#: The option name's closing quote, when it is quoted alone, then the value.
_VALUE = r"(?:" + QUOTE + r"(?=[\s<>&]))?(?:=|" + _GAP + r")" + QUOTE
#: Docker's options with no value. Any other long option, one not known here included, takes the next word as its value:
#: nearly all do, and to take a value for the image would hide every setting after it.
_LONG_FLAGS = (r"detach|disable-content-trust|help|init|interactive|no-healthcheck|oom-kill-disable|privileged|publish-all|quiet|read-only"
               r"|rm|sig-proxy|tty|use-api-socket")
_SHORT_FLAGS = r"(?-i:[ditPq])"  # `-P` has no value and `-p` has one, so their case counts
#: An option that is one word: a flag, a cluster of flags (`-it`), `--name=value`, or a value joined to its letter (`-v/a:/b`).
_ONE_WORD = (
    QUOTE + r"(?:--(?:" + _LONG_FLAGS + r")(?![\w-])|--[\w-]+=|-" + _SHORT_FLAGS + r"+(?:=|" + _END + r")"
    r"|-" + _SHORT_FLAGS + r"*+[a-z](?!\\?[\"'](?:\s|$))[^\s;&|)])")
# an option that ends in `docker` does not take `run` as its value: the same walk starts at that `docker`, so a chain of them is read once
_OPTION = (r"(?=" + QUOTE + r"--?\w)(?:(?=" + _ONE_WORD + r")" + _WORD
           + r"|" + _WORD + r"(?!(?<=\bdocker)" + BLANKS + r"(?:run|create|exec)\b)" + _GAP + _WORD + r")")


def _walk(opener: str, setting: str) -> str:
    """``opener``, then the options up to the first that is a ``setting``."""
    setting = _GAP + QUOTE + r"(?:" + setting + r")"
    return opener + r"(?:(?!" + setting + r")" + _GAP + _OPTION + r")*+" + setting


#: ``--privileged``, not set to a false value.
_PRIVILEGED = r"--privileged(?![\w-])(?!=" + QUOTE + r"(?:false|f|0)" + _END + r")"
#: ``docker exec --privileged``: the rights of ``docker run --privileged`` in a container started without it.
DOCKER_EXEC_PRIVILEGED = _walk(r"\bdocker" + BLANKS + r"(?:container" + BLANKS + r")?exec" + _NAMED, _PRIVILEGED)

#: ``/sys``, ``/dev`` or a path under one of them.
_HOST_TREE = r"/(?:sys|dev)(?:/[^\s:,\"']*)?"
_SETTINGS = (
    r"--cap-add" + _VALUE + r"(?:CAP_)?(?:SYS_ADMIN|ALL)" + _END
    # `:` is the old separator of the first two
    + r"|--security-opt" + _VALUE + r"(?:(?:seccomp|apparmor)[=:]|systempaths=)" + QUOTE + r"unconfined" + _END
    + r"|--(?:uts|userns|cgroupns)" + _VALUE + r"host" + _END
    # a bind has a source and a target: `-v /sys` alone is a volume at that path of the container
    + r"|(?:-" + _SHORT_FLAGS + r"*v(?:" + _VALUE + r"|" + QUOTE + r")|--volume" + _VALUE + r")" + _HOST_TREE + QUOTE + r":"
    + r"|--mount" + _VALUE + r"(?:\S*,)?" + QUOTE + r"(?:source|src)=" + QUOTE + _HOST_TREE + r"(?=[\s,;&|)\"'`\\]|$)")

#: ``nsenter`` into the namespaces of process 1. The walk ends at an option or value that ends in ``nsenter``: that word starts the same walk.
_NSENTER_TARGET = (
    r"\bnsenter" + _NAMED + r"(?:" + _GAP + r"(?!-(?-i:[acFZe])*t|--target\b)"
    r"(?:(?:-(?-i:[SGWN])|--(?:setuid|setgid|wdns|net-socket))" + _GAP + _WORD + r"|(?=--?\w)" + _WORD + r")(?!(?<=\bnsenter)[\s<>&]))*+"
    + _GAP + r"(?:-(?-i:[acFZe])*t(?:" + _GAP + r")?" + QUOTE + r"|--target" + _VALUE + r")1" + _END)
#: The same on a line with no ``docker run`` before it: after one it is container-escape.
_HOST_NSENTER = r"(?m:^)(?:(?!" + _DOCKER_RUN + r"|" + _NSENTER_TARGET + r")[^\n])*+(?P<nsenter>" + _NSENTER_TARGET + r")"

_NEW_CONTAINER = r"\bdocker" + BLANKS + r"(?:container" + BLANKS + r")?(?:run|create)" + _NAMED
#: A setting of a new container that gives part of what ``--privileged`` gives, or the host's namespaces entered.
CONTAINER_ACCESS = _walk(_NEW_CONTAINER, _SETTINGS) + r"|" + _HOST_NSENTER


def access_settings(command: str) -> list[str]:
    """What gives ``command`` its container-access: each setting among a container's options, with its value, and each
    ``nsenter`` into process 1. A static group is linked by these alone, not by the words after the image name (#2151)."""
    opener = re.compile(_NEW_CONTAINER, re.IGNORECASE)
    after = re.compile(_GAP + r"(?P<option>" + _OPTION + r")", re.IGNORECASE)
    setting = re.compile(_GAP + QUOTE + r"(?:" + _SETTINGS + r")", re.IGNORECASE)
    found = []
    for start in opener.finditer(command):
        at: int | None = start.end()
        while at is not None:
            option = after.match(command, at)
            hit = setting.match(command, at)
            if hit:
                found.append(option["option"] if option else hit.group())
            at = option.end() if option else None
    found += [m["nsenter"] for m in re.finditer(_HOST_NSENTER, command, re.IGNORECASE)]
    return [re.sub(_GAP, " ", text).strip() for text in found]
