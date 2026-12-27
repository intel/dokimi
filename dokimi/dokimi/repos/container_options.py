# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Patterns of the options a ``docker run``, ``create`` or ``exec`` and an ``nsenter`` take, for the rules of :mod:`dokimi.repos.security` (#2151).

A setting counts before the image or container name only: the words after it are the container's own command. So a
pattern here walks the options from the opener, each with its value, and ends at the first other word.
The walk gives no word back, so a line is read once. A quote that a blank, an operator or the end follows closes the
quotes the command itself is in (``bash -c "docker run -d"``) and ends the walk.
"""

from __future__ import annotations

from .security_patterns import _DOCKER_RUN, BLANKS, OPTION_VALUE, QUOTE

#: After a quote that opens a part of a word: neither a blank, nor an operator, nor the end.
_OPENS = r"(?![\s;&|)]|$)"
#: The end of an option's name or value: a blank, a quote, an operator or the end of the text.
_END = r"(?=[\s;&|)\"'`\\]|$)"
#: ``$(...)`` with one more level of parentheses inside: ``$(id -u)``, ``$(dirname $(pwd))``.
_SUBSTITUTION = r"\$\((?:[^()\n]|\([^()\n]*\))*+\)"
#: One shell word, taken whole: plain characters, substitutions and quoted parts, with the blanks those hold.
_WORD = (
    r"(?>(?:[^\s\"'\\`;&|()<>$]|" + _SUBSTITUTION + r"|\$(?!\()|`[^`\n]*`"
    r"|\"" + _OPENS + r"(?:" + _SUBSTITUTION + r"|\\.|[^\"\\\n])*+\"|'" + _OPENS + r"[^'\n]*'"
    r"|\\\"" + _OPENS + r"[^\"\\\n]*\\\"|\\[^\"'\n])+)")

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
           + r"|" + _WORD + r"(?!(?<=\bdocker)" + BLANKS + r"(?:run|create|exec)\b)" + BLANKS + _WORD + r")")


def _walk(opener: str, setting: str) -> str:
    """``opener``, then the options up to the first that is a ``setting``."""
    setting = BLANKS + QUOTE + r"(?:" + setting + r")"
    return opener + r"(?:(?!" + setting + r")" + BLANKS + _OPTION + r")*+" + setting


#: ``docker exec --privileged``: the rights of ``docker run --privileged`` in a container started without it.
DOCKER_EXEC_PRIVILEGED = _walk(r"\bdocker" + BLANKS + r"(?:container" + BLANKS + r")?exec", r"--privileged(?![\w-])")

#: The option name's closing quote, when it is quoted alone, then the value.
_VALUE = r"(?:" + QUOTE + r"(?=\s))?" + OPTION_VALUE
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
    r"\bnsenter(?:" + BLANKS + r"(?!-(?-i:[acFZe])*t|--target\b)"
    r"(?:(?:-(?-i:[SGWN])|--(?:setuid|setgid|wdns|net-socket))" + BLANKS + _WORD + r"|(?=--?\w)" + _WORD + r")(?!(?<=\bnsenter)\s))*+"
    + BLANKS + r"(?:-(?-i:[acFZe])*t(?:" + BLANKS + r")?" + QUOTE + r"|--target" + OPTION_VALUE + r")1" + _END)
#: The same on a line with no ``docker run`` before it: after one it is container-escape.
_HOST_NSENTER = r"(?m:^)(?:(?!" + _DOCKER_RUN + r"|" + _NSENTER_TARGET + r")[^\n])*+" + _NSENTER_TARGET

#: A setting of a new container that gives part of what ``--privileged`` gives, or the host's namespaces entered.
CONTAINER_ACCESS = _walk(r"\bdocker" + BLANKS + r"(?:container" + BLANKS + r")?(?:run|create)", _SETTINGS) + r"|" + _HOST_NSENTER
