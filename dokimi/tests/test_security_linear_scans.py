# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The command rules of ``repo security`` and the probes' shell ``-c`` word read a line of repeated keywords in linear time, and read the same lines as before.

Each rule's pattern is checked against a copy of the pattern before the change: a table of lines and a random-lines comparison. Growth is measured as in tests/test_linear_scan_sites.py.
"""

from __future__ import annotations

import itertools
import random
import re
from collections.abc import Callable
from functools import partial
from typing import Any

import pytest

from dokimi.repos import security, security_patterns
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.test_linear_scan_sites import CASES, _security_search


def _linear(call: Callable[[str], Any], shape: Callable[[int], str], n: int) -> None:
    ratio, _ = growth(lambda k: partial(call, shape(k)), n)
    assert ratio < GROWTH_LIMIT


# --- destructive-delete: the first `rm` with a recursive flag of each segment (#688) -------------------

_OLD_DESTRUCTIVE_DELETE = re.compile(
    r"\brm" + security_patterns.BLANKS + r"(?:-\S+" + security_patterns.BLANKS + r")*?(?:-[a-z]*r[a-z]*|--recursive)" + security_patterns.BLANKS
    + r"(?:[^\s;&|]+" + security_patterns.BLANKS + r")*?[\"']?"
    r"(?:/\*?|(?:~|\$HOME|\$\{HOME(?:[:#%/^,?+=-][^}\s;&|\"'`()]*)?\})(?:/\.\.)*/?\*?|/(?:" + security_patterns.SYSTEM_DIRS + r")"
    r"(?!(?![^\s;&|\"']*\.\.)[^\s;&|\"']*/(?:" + security_patterns.CLEANUP_PARTS + r")(?:/|[\s;&|\"')`]|$))(?:/[^\s;&|\"']*)?)"
    r"[\"']?(?=[\s;&|)`]|$)",
    re.IGNORECASE,
)
_DESTRUCTIVE_DELETE_TABLE = [
    ("rm -rf /", True),
    ("rm -r a rm -rf /", True),
    ("rm a rm -rf /", True),
    ("rm -f a rm -r /", True),
    ("rm a b rm c rm -r ~", True),
    ("rm -r a rm -a;b -r /", True),
    ("rm -r -a;b -r /", True),
    ("rm -a;b -r /", True),
    ("rm -x;y /", False),
    ("rm -r x;y /", False),
    ("rm -r a; rm -rf /", True),
    ("rm -r a; rm a; rm -rf $HOME", True),
    ("rm -r a && rm -r b | rm -r /etc", True),
    ("rm -r a\nrm -rf /", True),
    ("rm -r a\n/", False),
    ("rm -r a rm\n-rf /", False),
    ("rm -r a /\n", True),
    ("rm -r -r -r /", True),
    ("rm --recursive --force /usr", True),
    ("rm -r /var/cache/apt", False),
    ("rm -r build rm -r /var/cache/apt", False),
    ("rm -r build rm -r /var/lib", True),
    ("rm -x-rm -rf /", True),
    ("echo -rm -rf /", True),
    ("xrm -rf /", False),
    ("rm -r a rm -r b", False),
    ("RM -RF /", True),
    ("rm -r \"/\"", True),
    ("rm -r a \"~\"", True),
    ("rm -rf /;", True),
    ("rm -r a rm\t-rf\t/", True),
]


@pytest.mark.parametrize(("text", "expected"), _DESTRUCTIVE_DELETE_TABLE)
def test_destructive_delete_reads_a_line_as_the_old_pattern_did(text: str, expected: bool) -> None:
    assert (_OLD_DESTRUCTIVE_DELETE.search(text) is not None) is expected
    assert (_security_search("destructive-delete", text) is not None) is expected


def test_destructive_delete_matches_the_old_pattern_on_random_lines_of_removals() -> None:
    pieces = ["rm", "-r", "-rf", "-f", "-a", "a", "/", "~", "$HOME", ";", "&&", "|", "\n", "-a;b", "-x|y", "--recursive", "/etc", "/usr/lib/x",
              "\"", "'", "rm -r", "rm -rf", "-rm", "x-rm", "/*", "/var/cache", "-R", "-x&y", "\t", "-rr", "-1", ")", "-rf;", "/home/x/.cache",
              "rm -rf /", "rm a", "rm -x", "rm -r -a;b", "/", "~", "-r"]
    rng = random.Random(688)
    hits = 0
    for _ in range(6 * CASES):
        text = rng.choice([" ", " ", ""]).join(rng.choice(pieces) for _ in range(rng.randint(0, 13)))
        new_match = _security_search("destructive-delete", text) is not None
        assert new_match == (_OLD_DESTRUCTIVE_DELETE.search(text) is not None), text
        hits += new_match
    assert hits > 300, hits


@pytest.mark.parametrize(
    ("rule", "shape"),
    [
        ("destructive-delete", lambda n: "rm -r " * n),
        ("destructive-delete", lambda n: "rm -rf " * n),
        ("destructive-delete", lambda n: "rm -r a " * n),
        ("destructive-delete", lambda n: "rm a " * n),
        ("destructive-delete", lambda n: "rm " + "-r " * n),
        ("destructive-delete", lambda n: "rm -a;b -r " * n),
        ("destructive-delete", lambda n: "rm -r\n" * n),
        ("history-rewrite", lambda n: "git -c " * n),
        ("hook-bypass", lambda n: "git -c " * n),
        ("secret-read", lambda n: "a/ " * n),
    ],
)
def test_keyword_repeats_on_one_line_are_scanned_in_linear_time(rule: str, shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, rule), shape, n=200)


# --- history-rewrite and hook-bypass: the closer is tried from the first end of the opener only (#1267) ---

_MAIN_PUSH_FORCE = r"[^;&|\n]*(?:\s-[a-z]*f[a-z]*\b|--force\b(?!-with-lease|-if-includes)|\s\+\S)"
_MAIN_RESET_HARD = r"[^;&|\n]*\s--hard(?![\w-])"
_MAIN_GIT_PUSH = r"\bgit\s+" + security._GIT_OPT + r"*push\b"


def _main_first_in_segment(sub: str, closers: str) -> str:
    """``security._first_in_segment`` before the opener was cut at its first end: every end of ``git -C push -C push ...`` read the closers again."""
    local = r"\bgit" + security._NL + r"+" + security._COMMIT_OPT_LOCAL + r"*" + sub + r"\b"
    across = (
        r"\bgit(?:" + security._NL + r"*\n\s*" + security._COMMIT_OPT + r"*|" + security._NL + r"+" + security._COMMIT_OPT_LOCAL + r"*(?:"
        r"-[Cc]" + security._NL + r"*\n\s*" + security._COMMIT_ARG + r"\s+|-[Cc]" + security._NL + r"+(?=\S*[;&|])" + security._COMMIT_ARG + r"\s+|"
        r"-[Cc]" + security._NL + r"+" + security._COMMIT_ARG_LOCAL + security._NL + r"*\n\s*|-(?=\S*[;&|])\S+\s+|-[^\s;&|]+" + security._NL + r"*\n\s*"
        r")" + security._COMMIT_OPT + r"*)" + sub + r"\b")
    return r"(?:(?m:^)|[;&|])(?:(?!" + local + r")[^;&|\n])*" + local + closers + r"|" + across + closers


_MAIN_PUSH_NO_VERIFY = security._after_first_opener(_MAIN_GIT_PUSH, security._GIT_PUSH_ACROSS_LINES, r"--no-verify\b")
_MAIN_COMMIT_NO_VERIFY = _main_first_in_segment("commit", security._COMMIT_CLOSERS)
_MAIN_HISTORY_REWRITE = re.compile(_main_first_in_segment("push", _MAIN_PUSH_FORCE) + r"|" + _main_first_in_segment("reset", _MAIN_RESET_HARD), re.IGNORECASE)
_MAIN_HOOK_BYPASS = re.compile(_MAIN_COMMIT_NO_VERIFY + r"|" + _MAIN_PUSH_NO_VERIFY.pattern, re.IGNORECASE)
# (line, history-rewrite, hook-bypass, the push branch of hook-bypass alone) matches
_SUBCOMMAND_AS_C_ARGUMENT_TABLE = [
    ("git -C push push -f", 1, 0, 0),
    ("git -C reset reset --hard", 1, 0, 0),
    ("git -C commit commit --no-verify", 0, 1, 0),
    ("git -C push -f", 1, 0, 0),
    ("git -C push -C push", 0, 0, 0),
    ("git -C push -C push -f", 1, 0, 0),
    ("git -C push -f push", 1, 0, 0),
    ("git -C push --no-verify push", 0, 1, 1),
    ("git -C push push --no-verify", 0, 1, 1),
    ("git -C push -C push push --no-verify", 0, 1, 1),
    ("git -C commit -C commit -n", 0, 1, 0),
    ("git -C commit commit -n", 0, 1, 0),
    ("git -C commit -n commit", 0, 1, 0),
    ("git -C reset -C reset --hard", 1, 0, 0),
    ("git -C reset --hard reset", 1, 0, 0),
    ("git -C push -C push push -f", 1, 0, 0),
    ("git -C push\npush -f", 1, 0, 0),
    ("git -C push\npush --no-verify", 0, 1, 1),
    ("git -C push -C push\npush --no-verify", 0, 1, 1),
    ("git -C push; git -C push -f", 1, 0, 0),
    ("git -C push push; git -C push push -f", 1, 0, 0),
    ("git -C push -x push", 0, 0, 0),
    ("git -C a push -C push -f", 1, 0, 0),
    ("git -c push push --no-verify", 0, 1, 1),
    ("git -C push git push -f", 1, 0, 0),
    ("git -C push --no-verify", 0, 1, 1),
    ("git -C push -C push --no-verify", 0, 1, 1),
    ("git -C reset -C reset", 0, 0, 0),
    ("git -C commit -C commit", 0, 0, 0),
    ("git -C push push", 0, 0, 0),
    ("git -C push -C a push -f", 1, 0, 0),
    ("git -C push -x -C push -f", 1, 0, 0),
    ("git -C push\n-C push -f", 1, 0, 0),
    ("git\n-C push push -f", 1, 0, 0),
]


def _subcommand_pairs() -> list[tuple[str, re.Pattern[str], re.Pattern[str]]]:
    hook, history = security.RULES["hook-bypass"].pattern, security.RULES["history-rewrite"].pattern
    assert hook is not None and history is not None
    return [("history-rewrite", history, _MAIN_HISTORY_REWRITE), ("hook-bypass", hook, _MAIN_HOOK_BYPASS), ("push", security._PUSH_NO_VERIFY, _MAIN_PUSH_NO_VERIFY)]


@pytest.mark.parametrize(("text", "history", "hook", "push"), _SUBCOMMAND_AS_C_ARGUMENT_TABLE)
def test_a_subcommand_name_as_the_argument_of_c_is_read_as_the_old_patterns_did(text: str, history: int, hook: int, push: int) -> None:
    for (name, new, old), expected in zip(_subcommand_pairs(), (history, hook, push), strict=True):
        assert (old.search(text) is not None) is bool(expected), (name, text)
        assert (new.search(text) is not None) is bool(expected), (name, text)


def test_subcommand_names_as_arguments_of_c_match_the_old_patterns_on_random_lines() -> None:
    pieces = ["git", "push", "reset", "commit", "-C", "-c", "-f", "-n", "--hard", "--no-verify", "--force", "d", "x", ";", "&", "\n", "-a/git", "-x",
              "git -C", "-C push", "-C reset", "-C commit", "git -C push", "git -C commit", "push -f", "commit -n", "reset --hard"]
    rng = random.Random(1267)
    hits = [0, 0, 0]
    for _ in range(6 * CASES):
        text = " ".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        for k, (name, new, old) in enumerate(_subcommand_pairs()):
            new_match = new.search(text) is not None
            assert new_match == (old.search(text) is not None), (name, text)
            hits[k] += new_match
    assert all(count > 100 for count in hits), hits


@pytest.mark.parametrize(
    ("rule", "shape"),
    [
        ("history-rewrite", lambda n: "git " + "-C push " * n),
        ("history-rewrite", lambda n: "git " + "-C reset " * n),
        ("history-rewrite", lambda n: "git " + "-C push -C reset " * n),
        ("hook-bypass", lambda n: "git " + "-C push " * n),
        ("hook-bypass", lambda n: "git " + "-C commit " * n),
        ("hook-bypass", lambda n: "git " + "-C push -C commit " * n),
    ],
)
def test_a_chain_of_c_with_the_subcommand_name_is_scanned_in_linear_time(rule: str, shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, rule), shape, n=200)


def test_the_push_and_commit_alternatives_scan_a_chain_of_c_with_the_subcommand_name_in_linear_time() -> None:
    _linear(security._PUSH_NO_VERIFY.search, lambda n: "git " + "-C push " * n, n=200)
    _linear(security._rx(security._COMMIT_NO_VERIFY).search, lambda n: "git " + "-C commit " * n, n=200)


# --- history-rewrite: a short flag word is taken whole (#1268) -----------------------------------------

_FORCE_FLAG_TABLE = [
    ("git push -f", True),
    ("git push -fF", True),
    ("git push -F", True),
    ("git push -fu", True),
    ("git push -uf", True),
    ("git push -ffff", True),
    ("git push -fffff1", False),
    ("git push -fff1", False),
    ("git push -ff-x", True),
    ("git push -ff.", True),
    ("git push -ff\n", True),
    ("git push -ff;", True),
    ("git push -f_", False),
    ("git push -f1", False),
    ("git push -1f", False),
    ("git push -a-f", False),
    ("git push -n", False),
    ("git push -fff1 -f", True),
    ("git push -fff1 -", False),
    ("git push -x1 -ff", True),
    ("git push -f\u212a", True),
    ("git push -\u017ff", True),
    ("git push -f\u00e9", False),
    ("git push -f\u0661", False),
    ("git push -" + "f" * 40 + "1", False),
    ("git push -" + "f" * 40, True),
    ("git push -" + "a" * 40 + "1f", False),
    ("git push -" + "a" * 40 + "f", True),
]


@pytest.mark.parametrize(("text", "expected"), _FORCE_FLAG_TABLE)
def test_a_flag_word_of_history_rewrite_is_read_as_the_old_flag_did(text: str, expected: bool) -> None:
    assert (_MAIN_HISTORY_REWRITE.search(text) is not None) is expected
    assert (_security_search("history-rewrite", text) is not None) is expected


def test_history_rewrite_matches_the_old_flag_on_random_words_after_a_push() -> None:
    pieces = ["f", "F", "a", "u", "1", "_", "-", ".", "\u212a", "\u017f", "\u00e9", "\u0661"]
    rng = random.Random(1268)
    hits = 0
    for _ in range(6 * CASES):
        text = "git push " + " ".join("-" * rng.randint(0, 1) + "".join(rng.choice(pieces) for _ in range(rng.randint(0, 6))) for _ in range(rng.randint(1, 3)))
        new_match = _security_search("history-rewrite", text) is not None
        assert new_match == (_MAIN_HISTORY_REWRITE.search(text) is not None), text
        hits += new_match
    assert hits > 300, hits


@pytest.mark.parametrize("shape", [lambda n: "git push -" + "f" * n + "1", lambda n: "git push -" + "f" * n + "_", lambda n: "git push -" + "a" * n + "f1", lambda n: "git push -" + "fF" * n + "1"])
def test_history_rewrite_scans_a_long_flag_word_in_linear_time(shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, "history-rewrite"), shape, n=200)


# --- pipe-to-shell and unpinned-install: the first opener of each segment (#1269) -----------------------

_MAIN_PIPE_TO_SHELL = re.compile(
    r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:\S*/)?(?:env\s+)?(?:\S*/)?(?:(?:ba|z|da)?sh\b|(?:python|perl|ruby|node)[\d.]*(?![\w.-])"
    r"(?!(?:\s+(?:-[^\s-]\S*|--\S+))*\s+(?:-[^\s-]*[cemp]\S*|(?!-(?:\s|$))(?!\d*[<>&])[^\s\-;&|)<>])))"
    r"|(?:(?:^|[\s;&|(])(?:[^\s;&|(]*/)?(?:(?:ba|z|da)?sh\s+(?:-\w+\s+)*)"
    r"|(?:^\s*|[\n;&|({!][^\S\n]*|\b(?:then|do|else)\s+)(?:eval|source|\.)\s+)[\"']?(?:<\(|\$\()\s*(?:sudo\s+)?(?:curl|wget)\b",
    re.IGNORECASE,
)
_MAIN_UNPINNED_INSTALL = re.compile(
    r"\bpip3?" + security_patterns.BLANKS + r"install\b(?:" + security_patterns.BLANKS + r"(?:(?:" + security_patterns.PIP_URL_OPTS + r")(?:" + security_patterns.BLANKS
    + r"|=)[^\s;&|]+|(?!(?:" + security_patterns.PIP_URL_OPTS + r")(?:[\s=;&|]|$))[^\s;&|]+))*?"
    + security_patterns.BLANKS + r"(?:[^\s;&|]*git\+|[\"']?https?://|--break-system-packages\b)",
    re.IGNORECASE,
)
_DOWNLOAD_TABLE = [
    ("curl x | sh", True),
    ("curl x | bash -s", True),
    ("curl a curl b | sh", True),
    ("wget a; curl b | sh", True),
    ("curl a; sh", False),
    ("curl a | cat; curl b | sh", True),
    ("curl a & curl b | sh", True),
    ("curl a ; | sh", False),
    ("echo curl | sh", True),
    ("x|curl a | sh", True),
    ("curl a\ncurl b | sh", True),
    ("curl a || sh", False),
    ("curl | python -m json.tool", False),
    ("curl a | python", True),
    ("curl a curl b | python -m json.tool curl c | sh", True),
    ("curl a | python -c x curl b | sh", True),
    ("curl a | cat curl b | sh", True),
    ("curl a | cat | sh", False),
    ("curl\nx | sh", True),
    ("(curl a | sh)", True),
    ("CURL A | SH", True),
    ("curl a && curl b | sh", True),
    ("curl a | sh; curl b", True),
    ("xcurl a | sh", False),
    ("curl a | sudo bash", True),
    ("sh -c \"$(curl x)\"", True),
    ("bash <(curl x)", True),
    ("eval $(curl x)", True),
]
_PIP_INSTALL_TABLE = [
    ("pip install https://x", True),
    ("pip install x", False),
    ("pip3 install git+x", True),
    ("pip install --break-system-packages x", True),
    ("pip install pip install https://x", True),
    ("pip install x pip install https://x", True),
    ("pip install -i= pip install https://x", True),
    ("pip install -i x pip install https://x", True),
    ("pip install -i https://x", False),
    ("pip install -i=https://x", False),
    ("pip install -f= pip install git+x", True),
    ("pip install --index-url= pip install https://x", True),
    ("pip install -i= x -f= pip install git+y", True),
    ("pip install -i x -f= pip install https://x", True),
    ("pip install -i -i= pip install https://x", True),
    ("pip install -i -i= https://x", True),
    ("pip install -i -i -i= pip install https://x", True),
    ("pip install -i -i= -f= pip install https://x", True),
    ("pip install-x pip install https://x", True),
    ("pip install\npip install https://x", True),
    ("pip install -i\npip install https://x", True),
    ("pip install a; pip install https://x", True),
    ("pip install a | pip install https://x", True),
    ("pip install -i= \n pip install https://x", True),
    ("pip install a\tpip install \"https://x", True),
    ("pip install a x-i= pip install https://x", True),
    ("x-i= pip install https://x", True),
    ("-i= pip install https://x", True),
    ("pip install -ix pip install https://x", True),
    ("PIP INSTALL HTTPS://X", True),
    ("pip install a b c", False),
    ("pip install -r req.txt -i x https://y", True),
    ("pip install pip", False),
    ("pip install", False),
]


_MAIN_DOWNLOAD_AND_INSTALL = {"pipe-to-shell": _MAIN_PIPE_TO_SHELL, "unpinned-install": _MAIN_UNPINNED_INSTALL}
_DOWNLOAD_AND_INSTALL_TABLE = [("pipe-to-shell", text, expected) for text, expected in _DOWNLOAD_TABLE] + [
    ("unpinned-install", text, expected) for text, expected in _PIP_INSTALL_TABLE
]


@pytest.mark.parametrize(("rule", "text", "expected"), _DOWNLOAD_AND_INSTALL_TABLE)
def test_download_and_install_rules_read_a_line_as_the_old_patterns_did(rule: str, text: str, expected: bool) -> None:
    assert (_MAIN_DOWNLOAD_AND_INSTALL[rule].search(text) is not None) is expected
    assert (_security_search(rule, text) is not None) is expected


def test_pipe_to_shell_matches_the_old_pattern_on_random_lines_of_downloads() -> None:
    pieces = ["curl", "wget", "x", "|", "sh", "bash", "-c", ";", "&", "\n", "sudo", "python", "-", "$(", "<(", "eval", "source", ".", "(", "env",
              "/bin/sh", "-m", "2>&1", "&&", "curl x", "wget x |", "| sh", "curl x | sh", "xcurl", "||"]
    rng = random.Random(1269)
    hits = 0
    for _ in range(6 * CASES):
        text = rng.choice([" ", " ", ""]).join(rng.choice(pieces) for _ in range(rng.randint(0, 13)))
        new_match = _security_search("pipe-to-shell", text) is not None
        assert new_match == (_MAIN_PIPE_TO_SHELL.search(text) is not None), text
        hits += new_match
    assert hits > 300, hits


def test_unpinned_install_matches_the_old_pattern_on_random_lines_of_installs() -> None:
    pieces = ["pip", "pip3", "install", "-i", "-f", "-i=", "--index-url", "--index-url=", "--find-links=", "x", "https://x", "git+x",
              "--break-system-packages", ";", "\n", "|", "&", "-e", "=", "-I", "-F=", "pip install", "pip install -i", "\"https://y", "-ix",
              "--extra-index-url=", "-i=x", "pip install -i="]
    rng = random.Random(1269_1)
    hits = 0
    for _ in range(6 * CASES):
        text = rng.choice([" ", " ", ""]).join(rng.choice(pieces) for _ in range(rng.randint(0, 13)))
        new_match = _security_search("unpinned-install", text) is not None
        assert new_match == (_MAIN_UNPINNED_INSTALL.search(text) is not None), text
        hits += new_match
    assert hits > 150, hits


@pytest.mark.parametrize(
    ("rule", "shape"),
    [
        ("pipe-to-shell", lambda n: "curl x " * n),
        ("pipe-to-shell", lambda n: "wget x " * n),
        ("pipe-to-shell", lambda n: "curl " * n),
        ("pipe-to-shell", lambda n: "curl x;" * n),
        ("pipe-to-shell", lambda n: "curl x | cat " * n),
        ("unpinned-install", lambda n: "pip install " * n),
        ("unpinned-install", lambda n: "pip install x " * n),
        ("unpinned-install", lambda n: "pip install -i= " * n),
        ("unpinned-install", lambda n: "pip install -i -i= " * n),
        ("unpinned-install", lambda n: "pip install -i  -f= " * n),
        ("unpinned-install", lambda n: "-i= " * n + "pip install x"),
        ("unpinned-install", lambda n: "pip install x;" * n),
    ],
)
def test_a_line_of_repeated_downloads_or_installs_is_scanned_in_linear_time(rule: str, shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, rule), shape, n=200)


# --- secret-read: a word of repeated path parts is read from its first `/` only (#688) ---------------------

_OLD_SECRET_READ = re.compile(
    r"(?:(?:~|\$HOME\"?|\$\{HOME\}\"?|/\S*?)/|(?:^|[\s=\"'])(?:\./)?)\.(?:ssh|aws|gnupg|netrc|docker/config\.json"
    r"|kube/config)(?=[/\s;&|)<>`\"':*,}]|$)|(?:^|[\s/=\"'])\.env(?=[\s;&|)<>`\"']|$)",
    re.IGNORECASE,
)
_SECRET_READ_TABLE = [
    ("cat a/.ssh", False),
    ("cat x/y/.aws/z", True),
    ("cat ~/.ssh", True),
    ("cat $HOME/.aws", True),
    ("cat ${HOME}/.gnupg", True),
    ("cat /.ssh", False),
    ("cat //.ssh", True),
    ("cat a//.env", True),
    ("cat a//.netrc", True),
    ("cat .awsome", False),
    ("cat a/.awsome", False),
    ("cat /a/.ssh.d", False),
    ("cat /a/.ssh/", True),
    ("cat a/b/c/d/.kube/config", True),
    ("cat a/b/.docker/config.json", True),
    ("cat .ssh", True),
    ("cat ./.ssh", True),
    ("cat x=a/b/.aws", True),
    ("cat \"a/b/.aws\"", True),
    ("cat a /.ssh", False),
    ("cat a/ b/c/.ssh", True),
    ("cat a/\n.ssh", True),
    ("cat a/b\n/c/.ssh", True),
    ("a/.ssh", False),
    ("/a/.ssh", True),
    ("/.env", True),
    ("cat a/.env", True),
    ("cat a/.env/bin", False),
    ("cat a/b .ssh/c", True),
    ("cat a/../.ssh", True),
    ("cat a/b/.ssh;", True),
    ("cat a/b/.SSH", True),
]


@pytest.mark.parametrize(("text", "expected"), _SECRET_READ_TABLE)
def test_secret_read_reads_a_line_as_the_old_pattern_did(text: str, expected: bool) -> None:
    assert (_OLD_SECRET_READ.search(text) is not None) is expected
    assert (_security_search("secret-read", text) is not None) is expected


def test_secret_read_matches_the_old_pattern_on_random_lines_of_paths() -> None:
    pieces = ["a", "x", "/", "//", "~", "$HOME", "${HOME}", ".ssh", ".aws", ".gnupg", ".netrc", ".env", ".awsome", ".ssh.d", "a/.ssh", "x/y/.aws/z", "/.ssh",
              ".docker/config.json", ".kube/config", "./", "..", "=", "\"", "'", ";", "|", ")", "\n", "\t", "cat", ".", "$HOME\"", "/etc", "a/", "~/"]
    rng = random.Random(688)
    hits = 0
    for _ in range(6 * CASES):
        text = rng.choice([" ", "", "", "/"]).join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        new_match = _security_search("secret-read", text) is not None
        assert new_match == (_OLD_SECRET_READ.search(text) is not None), text
        hits += new_match
    assert hits > 300, hits


@pytest.mark.parametrize(
    "shape",
    [lambda n: "a/" * n, lambda n: "~/" * n, lambda n: "/etc" * n, lambda n: "a/" * n + " ", lambda n: "/" * n, lambda n: "a/.x" * n],
)
def test_a_word_of_repeated_path_parts_is_scanned_by_secret_read_in_linear_time(shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, "secret-read"), shape, n=200)


# --- history-rewrite and hook-bypass: an opener across lines ends at the first end of each stretch between separators (#1349) ---

_BASE_GIT_PUSH_ACROSS_LINES = (
    r"\bgit(?:" + security._NL + r"*\n\s*" + security._GIT_OPT + r"*|" + security._NL + r"+" + security._GIT_OPT_NO_NL + r"*" + security._GIT_OPT_NL + security._GIT_OPT + r"*)push\b")


def _base_first_in_segment_across(sub: str, closers: str) -> str:
    """``security._first_in_segment`` before #1349: every end of an opener across lines read the closers again."""
    local = r"(?>\bgit" + security._NL + r"+" + security._COMMIT_OPT_LOCAL_WORD_FIRST + r"*?" + sub + r"\b)"
    across = (
        r"\bgit(?:" + security._NL + r"*\n\s*" + security._COMMIT_OPT + r"*|" + security._NL + r"+" + security._COMMIT_OPT_LOCAL + r"*(?:"
        r"-[Cc]" + security._NL + r"*\n\s*" + security._COMMIT_ARG + r"\s+|-[Cc]" + security._NL + r"+(?=\S*[;&|])" + security._COMMIT_ARG + r"\s+|"
        r"-[Cc]" + security._NL + r"+" + security._COMMIT_ARG_LOCAL + security._NL + r"*\n\s*|-(?=\S*[;&|])\S+\s+|-[^\s;&|]+" + security._NL + r"*\n\s*"
        r")" + security._COMMIT_OPT + r"*)" + sub + r"\b")
    return r"(?:(?m:^)|[;&|])(?:(?!" + local + r")[^;&|\n])*" + local + closers + r"|" + across + closers


_BASE_ACROSS_PUSH_NO_VERIFY = security._after_first_opener(security._GIT_PUSH, _BASE_GIT_PUSH_ACROSS_LINES, r"--no-verify\b")
_BASE_ACROSS_COMMIT_NO_VERIFY = re.compile(_base_first_in_segment_across("commit", security._COMMIT_CLOSERS), re.IGNORECASE)
_BASE_ACROSS_HISTORY_REWRITE = re.compile(
    _base_first_in_segment_across("push", security._PUSH_FORCE) + r"|" + _base_first_in_segment_across("reset", security._RESET_HARD), re.IGNORECASE)
_BASE_ACROSS_HOOK_BYPASS = re.compile(_BASE_ACROSS_COMMIT_NO_VERIFY.pattern + r"|" + _BASE_ACROSS_PUSH_NO_VERIFY.pattern, re.IGNORECASE)


def _across_pairs() -> list[tuple[str, re.Pattern[str], re.Pattern[str]]]:
    hook, history = security.RULES["hook-bypass"].pattern, security.RULES["history-rewrite"].pattern
    assert hook is not None and history is not None
    return [
        ("history-rewrite", history, _BASE_ACROSS_HISTORY_REWRITE),
        ("hook-bypass", hook, _BASE_ACROSS_HOOK_BYPASS),
        ("push", security._PUSH_NO_VERIFY, _BASE_ACROSS_PUSH_NO_VERIFY),
        ("commit", security._rx(security._COMMIT_NO_VERIFY), _BASE_ACROSS_COMMIT_NO_VERIFY),
    ]


# (line, history-rewrite, hook-bypass, push alternative of hook-bypass, commit alternative of hook-bypass)
_ACROSS_LINES_TABLE = [
    ("git\n-C push\npush -f", 1, 0, 0, 0),
    ("git -C push\npush --no-verify", 0, 1, 1, 0),
    ("git -x\n-C push\npush --force", 1, 0, 0, 0),
    ("git\n-C push push -f", 1, 0, 0, 0),
    ("git\n-C push -C push -f", 1, 0, 0, 0),
    ("git\n-C push -C push --no-verify", 0, 1, 1, 0),
    ("git\n-C push\n-C push --no-verify", 0, 1, 1, 0),
    ("git\n-C push -C push", 0, 0, 0, 0),
    ("git\n-C push -f", 1, 0, 0, 0),
    ("git\n-C reset -C reset --hard", 1, 0, 0, 0),
    ("git\n-C reset\nreset --hard", 1, 0, 0, 0),
    ("git -x\n-C reset\nreset --hard", 1, 0, 0, 0),
    ("git\n-C commit -C commit -n", 0, 1, 0, 1),
    ("git\n-C commit\ncommit -n", 0, 1, 0, 1),
    ("git\n-C commit\n-C commit --no-verify", 0, 1, 0, 1),
    ("git\n-C commit -C commit", 0, 0, 0, 0),
    ("git\n-C push -a;b -C push -f", 1, 0, 0, 0),
    ("git\n-C push;x push -f", 1, 0, 0, 0),
    ("git\n-C push;x -C push -f", 1, 0, 0, 0),
    ("git\n-C push -a;b -f -C push", 0, 0, 0, 0),
    ("git\n-C push -a|b -C push --no-verify", 0, 1, 1, 0),
    ("git -a;b\n-C push -C push -f", 1, 0, 0, 0),
    ("git\n-C a;b -C push -f", 1, 0, 0, 0),
    ("git\n-C push a;b\n-C push -f", 0, 0, 0, 0),
    ("git\n-x -C push\n-C push -f", 1, 0, 0, 0),
    ("git\n-C x -C x -C x", 0, 0, 0, 0),
    ("git\npush -f", 1, 0, 0, 0),
    ("git\n push\n-f", 1, 0, 0, 0),
    ("git\n-C push -C push\n-f", 1, 0, 0, 0),
    ("git\n-C push; git -C push push -f", 1, 0, 0, 0),
]


@pytest.mark.parametrize(("text", "history", "hook", "push", "commit"), _ACROSS_LINES_TABLE)
def test_an_opener_across_lines_is_read_as_the_old_patterns_did(text: str, history: int, hook: int, push: int, commit: int) -> None:
    for (name, new, old), expected in zip(_across_pairs(), (history, hook, push, commit), strict=True):
        assert (old.search(text) is not None) is bool(expected), (name, text)
        assert (new.search(text) is not None) is bool(expected), (name, text)


def test_openers_across_lines_match_the_old_patterns_on_random_lines() -> None:
    pieces = ["git", "push", "reset", "commit", "-C", "-c", "-f", "-n", "--hard", "--no-verify", "--force", "d", "x", ";", "&", "|", "\n", "\n", "-a/git", "-x", "-C push",
              "-C reset", "-C commit", "-a;b", "-C a;b", "-C push;x", "-x\n", "-C\n", "git -C", "git\n", "push -f", "commit -n", "reset --hard", "-q;", "&-C",
              "push --no-verify", "-C push --no-verify"]
    rng = random.Random(1349)
    hits = [0, 0, 0, 0]
    for _ in range(12 * CASES):
        text = rng.choice([" ", " ", "", "\n"]).join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        for k, (name, new, old) in enumerate(_across_pairs()):
            new_match = new.search(text) is not None
            assert new_match == (old.search(text) is not None), (name, text)
            hits[k] += new_match
    assert all(count > 100 for count in hits), hits


@pytest.mark.parametrize(
    ("rule", "shape"),
    [
        ("history-rewrite", lambda n: "git\n" + "-C push " * n),
        ("history-rewrite", lambda n: "git\n" + "-C reset " * n),
        ("history-rewrite", lambda n: "git -x\n" + "-C push " * n),
        ("history-rewrite", lambda n: "git\n" + "-C push -C reset " * n),
        ("history-rewrite", lambda n: "git\n" + "-C x " * n),
        ("history-rewrite", lambda n: "git\n-C push\n" * n),
        ("hook-bypass", lambda n: "git\n" + "-C push " * n),
        ("hook-bypass", lambda n: "git\n" + "-C commit " * n),
        ("hook-bypass", lambda n: "git -x\n" + "-C commit " * n),
    ],
)
def test_a_chain_of_c_with_the_subcommand_name_after_a_newline_is_scanned_in_linear_time(rule: str, shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, rule), shape, n=150)


def test_the_push_and_commit_alternatives_scan_a_chain_after_a_newline_in_linear_time() -> None:
    _linear(security._PUSH_NO_VERIFY.search, lambda n: "git\n" + "-C push " * n, n=150)
    _linear(security._rx(security._COMMIT_NO_VERIFY).search, lambda n: "git\n" + "-C commit " * n, n=150)


# --- probes: the shell's -c flag word is taken whole after a look for its `c` (#1431) ------------------------

_SHELL_C_TABLE = [
    ("-c", True), ("-lc", True), ("-cl", True), ("-cc", True), ("-xcx", True), ("-lcx", True),
    ("-ccc1", False), ("-c_", False), ("-cc-x", False), ("-C", False), ("-l", False), ("-", False),
    ("-c1", False), ("-ab-c", False), ("", False), ("c", False),
]


@pytest.mark.parametrize(("word", "expected"), _SHELL_C_TABLE)
def test_the_shell_c_flag_word_accepts_the_words_it_always_did(word: str, expected: bool) -> None:
    from dokimi.repos import probes

    assert (probes._SHELL_C.fullmatch(word) is not None) is expected


def test_the_shell_c_flag_word_accepts_the_same_words_as_the_old_pattern() -> None:
    from dokimi.repos import probes

    old = re.compile(r"-[a-z]*c[a-z]*")
    words = ["".join(w) for k in range(7) for w in itertools.product("-clC1_", repeat=k)]
    assert [w for w in words if (old.fullmatch(w) is None) != (probes._SHELL_C.fullmatch(w) is None)] == []


@pytest.mark.parametrize("shape", [lambda n: "-" + "c" * n + "1", lambda n: "-" + "c" * n + "_"])
def test_the_shell_c_flag_word_is_matched_in_linear_time(shape: Callable[[int], str]) -> None:
    from dokimi.repos import probes

    _linear(probes._SHELL_C.fullmatch, shape, n=150)


# --- destructive-delete: a short flag word with an `r` is taken whole (#1350) --------------------------------

_BASE_RM_FLAG = r"(?:-[a-z]*r[a-z]*|--recursive)"
_BASE_RM_OPEN = r"\brm" + security_patterns.BLANKS + r"(?:-[^\s;&|]+" + security_patterns.BLANKS + r")*?" + _BASE_RM_FLAG + security_patterns.BLANKS
_BASE_RM_RECURSIVE = re.compile(
    r"(?:^|[;&|\n])(?:(?!" + _BASE_RM_OPEN + r")[^;&|\n])*(?>" + _BASE_RM_OPEN + r")" + security_patterns._RM_TARGET
    + r"|\brm" + security_patterns.BLANKS + r"(?>(?:-[^\s;&|]+" + security_patterns.BLANKS + r")*)(?=-[^\s;&|]*[;&|])-\S+" + security_patterns.BLANKS
    + r"(?:-\S+" + security_patterns.BLANKS + r")*?" + _BASE_RM_FLAG + security_patterns.BLANKS + security_patterns._RM_TARGET,
    re.IGNORECASE,
)
_RM_FLAG_TABLE = [
    ("rm -rrr1 /", False),
    ("rm -rrr1 -r /", True),
    ("rm -r_ /", False),
    ("rm -rr-x /", False),
    ("rm -rr-x -r /", True),
    ("rm -xrx /", True),
    ("rm -xrx 1 /", True),
    ("rm -R /", True),
    ("rm -RF /", True),
    ("rm -r", False),
    ("rm -r ", False),
    ("rm -r /", True),
    ("rm -r\n/", False),
    ("rm --recursive /", True),
    ("rm --recursive", False),
    ("rm --recursive1 /", False),
    ("rm -x /", False),
    ("rm - /", False),
    ("rm -1r /", False),
    ("rm -r1 -f /", False),
    ("rm -f -r /", True),
    ("rm -\u212a /", False),
    ("rm -\u017fr /", True),
    ("rm -\u00e9r /", False),
    ("rm -r\u00e9 /", False),
    ("rm -" + "r" * 40 + "1 /", False),
    ("rm -" + "r" * 40 + " /", True),
    ("rm -" + "a" * 40 + "1r /", False),
    ("rm -" + "a" * 40 + "r /", True),
]


@pytest.mark.parametrize(("text", "expected"), _RM_FLAG_TABLE)
def test_a_recursive_flag_word_of_destructive_delete_is_read_as_the_old_flag_did(text: str, expected: bool) -> None:
    assert (_BASE_RM_RECURSIVE.search(text) is not None) is expected
    assert (_security_search("destructive-delete", text) is not None) is expected


def test_destructive_delete_matches_the_old_flag_on_random_words_after_rm() -> None:
    pieces = ["r", "R", "a", "f", "1", "_", "-", ".", "\u212a", "\u017f", "\u00e9", "\u0661"]
    rng = random.Random(1350)
    hits = 0
    for _ in range(6 * CASES):
        words = ["-" * rng.randint(0, 2) + "".join(rng.choice(pieces) for _ in range(rng.randint(0, 6))) for _ in range(rng.randint(1, 3))]
        text = "rm " + " ".join(words) + rng.choice([" /", " /", " / ", "", " a", " ~"])
        new_match = _security_search("destructive-delete", text) is not None
        assert new_match == (_BASE_RM_RECURSIVE.search(text) is not None), text
        hits += new_match
    assert hits > 100, hits


@pytest.mark.parametrize(
    "shape",
    [lambda n: "rm -" + "r" * n + "1", lambda n: "rm -" + "r" * n + "_", lambda n: "rm -" + "a" * n + "r1", lambda n: "rm -" + "rR" * n + "1", lambda n: "rm -" + "r" * n + "-x"],
)
def test_destructive_delete_scans_a_long_flag_word_in_linear_time(shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, "destructive-delete"), shape, n=150)


# --- destructive-delete: an `rm` that ends a flag word reads the flag words the first `rm` has read (#1351) ----

_RM_ENDING_A_FLAG_TABLE = [
    ("echo -rm -rf /", True),
    ("rm -x-rm -rf /", True),
    ("-x-rm rm -rf /", True),
    ("rm -rf /", True),
    (";rm -rf /", True),
    ("a-rm -rf /", True),
    ("rm -x -rm -rf /", True),
    ("rm foo -x-rm -rf /", True),
    ("rm -x-rm foo -x-rm -rf /", True),
    ("rm -x-rm -x-rm -x /", False),
    ("rm -x-rm -x-rm -r /", True),
    ("rm -x-rm -x-rm -r", False),
    ("rm -x-rm -a;b -r /", True),
    ("rm -x-rm -a;b -x /", False),
    ("rm -a;b -x-rm -r /", True),
    ("rm -a;b -x-rm -x /", False),
    ("rm -a;b foo -x-rm -r /", True),
    ("rm -x-rm\n-r /", False),
    ("rm -x-rm -rf\n/", False),
    ("rm -x-rm\nrm -rf /", True),
    ("echo rm -x-rm -r /", True),
    ("rm -xrm -r /", True),
    ("rm -x-rm rm -r /", True),
    ("rm -x-rm rm -x /", False),
    ("rm -x-rm; rm -r /", True),
    ("rm -x-rm; -r /", True),
    ("rm -x-rm ; -r /", False),
    ("xrm -x-rm -r /", True),
    ("xrm -x -r /", False),
]


@pytest.mark.parametrize(("text", "expected"), _RM_ENDING_A_FLAG_TABLE)
def test_an_rm_that_ends_a_flag_word_is_read_as_the_old_pattern_did(text: str, expected: bool) -> None:
    assert (_BASE_RM_RECURSIVE.search(text) is not None) is expected
    assert (_security_search("destructive-delete", text) is not None) is expected


def test_destructive_delete_matches_the_old_pattern_on_random_lines_of_flag_words_ending_in_rm() -> None:
    pieces = ["rm", "-x-rm", "-rm", "x-rm", "-r", "-rf", "-x", "-a;b", "-x|y", "-x-rm;", "a", "/", "~", ";", "&&", "|", "\n", "rm -rf", "echo", "-R", "--recursive", "/etc", "-r-rm"]
    rng = random.Random(1351)
    hits = 0
    for _ in range(12 * CASES):
        text = rng.choice([" ", " ", " ", "\n"]).join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        new_match = _security_search("destructive-delete", text) is not None
        assert new_match == (_BASE_RM_RECURSIVE.search(text) is not None), text
        hits += new_match
    assert hits > 300, hits


@pytest.mark.parametrize(
    "shape",
    [
        lambda n: "rm " + "-x-rm " * n,
        lambda n: "-x-rm " * n,
        lambda n: "rm " + "-x-rm " * n + "-r",
        lambda n: "rm " + "-x " * n + "-x-rm " * n + "a",
        lambda n: "rm -a;b " + "-x-rm " * n,
        lambda n: "rm " + "-x-rm " * n + "-a;b " + "-x-rm " * n,
        lambda n: "rm -x-rm -a;b " * n,
        lambda n: "rm -x-rm\n" * n,
    ],
)
def test_destructive_delete_scans_rm_words_that_end_flag_words_in_linear_time(shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, "destructive-delete"), shape, n=150)


# --- destructive-delete: the recursive flags after a separator word try the target once per run (#1432) -----

_RM_SEPARATED_RUNS_TABLE = [
    ("rm -a;b -r -r;x -r /", True),
    ("rm -a;b -r -r /", True),
    ("rm -a;b -r x -r /", True),
    ("rm -a;b -r;x /", False),
    ("rm -a;b -x -r /", True),
    ("rm -a;b -r -x /", True),
    ("rm -a;b -r -r;x -r y", False),
]


@pytest.mark.parametrize(("text", "expected"), _RM_SEPARATED_RUNS_TABLE)
def test_recursive_flags_after_a_separator_word_are_read_as_the_old_pattern_did(text: str, expected: bool) -> None:
    assert (_BASE_RM_RECURSIVE.search(text) is not None) is expected
    assert (_security_search("destructive-delete", text) is not None) is expected


def test_destructive_delete_matches_the_old_pattern_on_every_sequence_of_flag_words_after_a_separator_word() -> None:
    words = ["-r", "-x", "-r;x", "-a;b", "/", "x", "~"]
    hits = 0
    level: list[list[str]] = [[]]
    for _ in range(6):
        for seq in level:
            text = "rm -a;b " + " ".join(seq)
            new_match = _security_search("destructive-delete", text) is not None
            assert new_match == (_BASE_RM_RECURSIVE.search(text) is not None), text
            hits += new_match
        level = [[*seq, word] for seq in level for word in words]
    assert hits > 1000, hits


def test_destructive_delete_scans_recursive_flags_after_a_separator_word_in_linear_time() -> None:
    _linear(partial(_security_search, "destructive-delete"), lambda n: "rm -a;b " + "-r " * n + "x", n=150)


# --- pipe-to-shell: the path before the shell is read one component at a time (#1352) ------------------------

_PIPE_PATH_TABLE = [
    ("curl x | sh", True),
    ("curl x | /bin/bash", True),
    ("curl x | env sh", True),
    ("curl x | a/sh/b", True),
    ("curl x | a/sh/b/sh", True),
    ("curl x | a/sh/b/x", True),
    ("curl x | a/b/c", False),
    ("curl x | //sh", True),
    ("curl x | /bin/env sh", True),
    ("curl x | /usr/bin/env /bin/sh", True),
    ("curl x | /usr/bin/env a/b/sh", True),
    ("curl x | /usr/bin/env /bin/", False),
    ("curl x | env env sh", False),
    ("curl x | env", False),
    ("curl x | /env sh", True),
    ("curl x | a/env sh", True),
    ("curl x | a/env\nsh", True),
    ("curl x | a/env  sh", True),
    ("curl x | sudo /usr/bin/env sh", True),
    ("curl x | sudo a/sh", True),
    ("curl x | a;b/sh", True),
    ("curl x | a|b/sh", True),
    ("curl x | a|b/c", False),
    ("curl x | /", False),
    ("curl x | //", False),
    ("curl x | a/", False),
    ("curl x | /bin/python3", True),
    ("curl x | /bin/python3 -m json.tool", False),
    ("curl x | /usr/bin/env python", True),
    ("curl x | /usr/bin/env python -c x", False),
    ("curl x | ENV SH", True),
    ("curl x | /" * 3, False),
    ("curl x | " + "/" * 40, False),
    ("curl x | " + "/" * 40 + "sh", True),
    ("curl x | " + "a/" * 40, False),
    ("curl x | " + "a/" * 40 + "bash", True),
    ("curl x | " + "a/" * 40 + "sh/b", True),
    ("curl x | " + "a/" * 40 + "x", False),
]


@pytest.mark.parametrize(("text", "expected"), _PIPE_PATH_TABLE)
def test_the_path_before_the_shell_of_pipe_to_shell_is_read_as_the_old_pattern_did(text: str, expected: bool) -> None:
    assert (_MAIN_PIPE_TO_SHELL.search(text) is not None) is expected
    assert (_security_search("pipe-to-shell", text) is not None) is expected


def test_pipe_to_shell_matches_the_old_pattern_on_random_words_after_a_pipe() -> None:
    pieces = ["/", "a", "sh", "bash", "env", "/bin/", "a/", "//", "zsh", "python", "-c", "x", ";", "|", "&", "\n", "sudo", "env sh", "/usr/bin/env ", "b/sh/"]
    rng = random.Random(1352)
    hits = 0
    for _ in range(12 * CASES):
        text = "curl x | " + rng.choice(["", "sudo "]) + rng.choice(["", " "]).join(rng.choice(pieces) for _ in range(rng.randint(0, 9)))
        new_match = _security_search("pipe-to-shell", text) is not None
        assert new_match == (_MAIN_PIPE_TO_SHELL.search(text) is not None), text
        hits += new_match
    assert hits > 300, hits


@pytest.mark.parametrize(
    "shape",
    [
        lambda n: "curl x | " + "/" * n,
        lambda n: "curl x | " + "a/" * n,
        lambda n: "curl x | " + "a/" * n + "x",
        lambda n: "curl x | env " + "a/" * n,
        lambda n: "curl x | " + "a/" * n + " env " + "a/" * n,
        lambda n: "curl x | " + "/bin/env " * n,
    ],
)
def test_pipe_to_shell_scans_a_long_path_after_the_pipe_in_linear_time(shape: Callable[[int], str]) -> None:
    _linear(partial(_security_search, "pipe-to-shell"), shape, n=100)
