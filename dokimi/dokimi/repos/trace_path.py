# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run's trace graph: the ordered steps of its main thread, from ``events.jsonl``.

Every event of the normalized trace (:mod:`dokimi.repos.events`) becomes zero or more labels:

* a ``command`` is split at its unquoted ``&&``, ``||``, ``;``, ``|`` and newlines (:func:`split_script`);
  each part gets one phase label (``inspect``, ``checkout``, ``install``, ``test``, ``build``, ``run``,
  ``author``, ``other``); noise (``echo``, ``cd``, ``export``, loop keywords) gets none. A
  heredoc body is not read, only its head; a pure file read (``cat``, ``sed -n``, ``head``) gets no label,
  its ``read`` event carries the step.
* a ``read`` is ``read``; an ``edit`` is ``author``;
* a ``tool`` maps by name (:data:`TOOL_LABELS`); a ``Skill`` call is ``load_skill``.

``probe`` and ``choice`` events repeat a command and add no step. Events a subagent made (``agent``) are not
the main thread's graph and are left out.

The path is the label sequence with consecutive repeats collapsed. ``hops`` is its length, ``loops`` the
number of hops that revisit a label already on the path. The shape is a comparison aid, not a verdict: the
trace gate (:mod:`dokimi.gate.trace_gate`) decides whether a shorter path kept the steps a task needs.
"""

from __future__ import annotations

import re
import shlex
from collections import Counter
from collections.abc import Iterable
from typing import Any

from dokimi.repos.probes import command_words, python_run
from dokimi.repos.shell_functions import FunctionBody
from dokimi.repos.shell_redirects import masked, without_redirects, writes_output_file
from dokimi.repos.shell_sed import sed_script_writes, sed_scripts
from dokimi.repos.shell_split import close_of, split_script
from dokimi.repos.shell_walk import without_heredocs
from dokimi.repos.shell_words import PYTHON, literal_shell_script
from dokimi.text_spans import without_shell_continuations

NOISE = frozenset({"echo", "cd", "set", "export", "unset", "true", ":", "mkdir", "exit", "for", "while", "done",
                    "fi", "if", "printf", "shopt", "trap", "wait", "sleep", "local", "return", "break",
                    "then", "do", "else", "elif", "[", "[[", "test", "read"})  # guards and loop plumbing, no step
LEAD = re.compile(r"^(?:do|then|else|if|elif|while|until)\s+")  # a condition is a command: read what follows
# commands that look up or print a name and never run it: ``grep -rn pytest`` is no test run
INSPECT_HEADS = frozenset({"grep", "egrep", "fgrep", "rg", "which", "whereis", "type", "cat", "head", "tail", "less",
                           "more", "ls", "wc", "file", "stat", "diff", "cmp", "sort", "cut", "awk", "readlink"})

# Match the executable at the start of each command view, never a tool name in its operands.
PHASES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("checkout", re.compile(r"git\s+(?:clone|checkout|fetch|switch|pull|worktree)(?!\S)")),
    ("install", re.compile(r"(?:pip|uv(?:\s+pip)?|conda|mamba|apt(?:-get)?|npm|pnpm|yarn|brew|cargo|poetry|bundle|gem)"
                           r"\s+(?:-\S+\s+)*(?:install|add|sync|env\s+create)(?!\S)")),
    ("test", re.compile(r"(?:pytest|py\.test|ctest|unittest|tox|nox|vitest|jest|rspec|(?:go|cargo|bazel|gradle)\s+test"
                        r"|npm\s+(?:test|run\s+test(?::[^\s]+)?)"
                        r"|(?:yarn|pnpm)\s+(?:run\s+)?(?:test(?::[^\s]+)?|jest|vitest)|bundle\s+exec\s+rspec"
                        r"|npx\s+(?:(?:-y|--yes)\s+)?(?:jest|vitest))(?!\S)")),
    ("build", re.compile(r"(?:make|cmake|ninja|(?:bazel|go|cargo)\s+build|mvn|gradle|tsc|gcc|g\+\+"
                         r"|clang(?:\+\+)?|meson|configure|npm\s+run\s+build)(?!\S)")),
    ("run", re.compile(r"(?:bash|sh)\s+[^-\s]")),
    ("author", re.compile(r"(?:tee|patch|git\s+apply|cp|mv|touch|chmod|rm)(?!\S)")),
    ("inspect", re.compile(r"(?:git\s+(?:status|log|diff|show|blame|branch|ls-files)|ls|find|grep|rg|wc|file|stat"
                           r"|tree|which|nproc|uname|env|pwd|lscpu|readlink|diff|cmp|id)(?!\S)")),
)
READ_ONLY = re.compile(r"^\s*(?:cat|head|tail|nl|less|more)\b|^\s*sed(?:\s+-[A-Za-z]+)*?\s+-[A-Za-z]*n\b")
# stages of a pipeline that do real work; a tee after one of them logs it and adds nothing
PIPE_WORK = frozenset({"checkout", "install", "test", "build", "run"})
TEE = re.compile(r"^[\s(]*(?:sudo\s+)?(?:\S*/)?tee(?=\s|$)")

TOOL_LABELS: dict[str, str] = {
    "skill": "load_skill",
    "read": "read", "view": "read", "readfile": "read", "read_file": "read", "notebookread": "read",
    "grep": "search", "glob": "search", "ls": "search", "rg": "search", "search": "search", "find": "search",
    "write": "author", "edit": "author", "multiedit": "author", "multi_edit": "author",
    "str_replace_editor": "author", "str_replace": "author", "create": "author", "notebookedit": "author",
}


def sed_writes(command: str) -> bool:
    """Whether a sed command writes: ``-i`` (in place), or a ``w`` command in a script it runs.

    The command is split with shell quoting, so a quoted ``-i`` or ``w`` in a file name or an address is not
    read as a flag or a command. The first word that is not an option is the script, unless ``-e`` gives one.
    """
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False  # unbalanced quotes: not a command this can read
    inplace, scripts = sed_scripts(tokens[1:])
    return inplace or any(sed_script_writes(script) for script in scripts)


_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"})
_GIT_FLAGS = frozenset({"-p", "-P", "--paginate", "--no-pager", "--bare", "--no-replace-objects",
                        "--no-optional-locks", "--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs",
                        "--icase-pathspecs", "--no-advice", "--no-lazy-fetch"})
_MAVEN_VALUE_OPTIONS = frozenset({"-f", "--file", "-s", "--settings", "-gs", "--global-settings", "-t", "--toolchains",
                                  "-gt", "--global-toolchains", "-l", "--log-file", "-P", "--activate-profiles",
                                  "-pl", "--projects", "-rf", "--resume-from", "-T", "--threads", "-D", "--define",
                                  "-b", "--builder"})
_MAVEN_INFO_OPTIONS = frozenset({"-v", "--version", "-h", "--help"})
_COVERAGE_VALUE_OPTIONS = frozenset({"--concurrency", "--context", "--data-file", "--debug", "--include", "--omit",
                                     "--rcfile", "--save-signal", "--source"})
_COVERAGE_FLAGS = frozenset({"-a", "--append", "--branch", "-L", "--pylib", "-p", "--parallel-mode", "--timid"})
_MAKE_VALUE_OPTIONS = frozenset({
    "--directory", "--file", "--makefile", "--include-dir", "--old-file", "--assume-old",
    "--new-file", "--assume-new", "--what-if", "--eval",
})
_MAKE_TEST_GOALS = frozenset({"check", "test"})
_INFO_OPTIONS = frozenset({"--version", "-V", "--help"})
_PYTHON_MODULE_PHASES = {"pytest": "test", "unittest": "test", "tox": "test", "build": "build"}
_RUNTIME_VALUE_OPTIONS = {
    "node": frozenset({"-e", "-pe", "--eval", "-r", "--require", "--import", "--loader",
                       "--experimental-loader", "-C", "--conditions",
                       "--env-file", "--env-file-if-exists", "--icu-data-dir", "--input-type", "--inspect-port"}),
    "java": frozenset({"-cp", "-classpath", "--class-path", "-p", "--module-path", "--add-modules", "--limit-modules",
                       "--add-reads", "--add-exports", "--add-opens", "--patch-module", "--source",
                       "--enable-native-access", "--upgrade-module-path"}),
    "ruby": frozenset({"-e", "-I", "-r", "-C", "-F", "-E", "--encoding"}),
    "perl": frozenset({"-e", "-E", "-I", "-F", "-M", "-m"}),
}
_JAVA_APPLICATION = frozenset({"-jar", "-m", "--module"})
_RUNTIME_SHORT_CLUSTERS = {
    "ruby": re.compile(r"-[adlnpsvw]*[eIrCFE]"),
    "perl": re.compile(r"-[acdnpsTtUvwWX]*[eEIFMm]"),
}


def _git_args(args: list[str]) -> list[str]:
    """Skip Git's own options without treating a path or config value as a subcommand."""
    words = iter(enumerate(args))
    for index, word in words:
        if not word.startswith("-") or word in _INFO_OPTIONS:
            return args[index:]
        if word in _GIT_VALUE_OPTIONS:
            next(words, None)
        elif word not in _GIT_FLAGS and not (word.startswith("--") and word.partition("=")[0] in _GIT_VALUE_OPTIONS):
            break
    return []


def _maven_phase(args: list[str]) -> str:
    """Find Maven's test goal or an option that exits before running it. ``-V`` continues the build."""
    words = iter(args)
    phase = "build"
    for word in words:
        if word in _MAVEN_INFO_OPTIONS:
            return "inspect"
        if word == "test":
            phase = "test"
        elif word in _MAVEN_VALUE_OPTIONS:
            next(words, None)
    return phase


def _coverage_phase(args: list[str]) -> str | None:
    """Classify a test module launched by Coverage, stopping at a script operand."""
    words = iter(args)
    action = next(words, None)
    if action in _INFO_OPTIONS:
        return "inspect"
    if action != "run":
        return None
    for word in words:
        if word in {"-h", "--help"}:
            return "inspect"
        if word in {"-m", "--module"}:
            module = next(words, None)
            if module in {"pytest", "unittest"}:
                return "inspect" if _INFO_OPTIONS.intersection(words) else "test"
            return None
        name, equals, _ = word.partition("=")
        if name in _COVERAGE_VALUE_OPTIONS:
            if not equals:
                next(words, None)
        elif word not in _COVERAGE_FLAGS:
            break
    return None


_EXECUTABLE_PHASES = {"mvn": _maven_phase, "coverage": _coverage_phase}


def _make_runs_tests(args: list[str]) -> bool:
    """Recognize explicit goals without backtracking over option operands."""
    words = iter(args)
    for word in words:
        if word == "--":
            return any(goal in _MAKE_TEST_GOALS for goal in words)
        if word in _MAKE_TEST_GOALS:
            return True
        if word in _MAKE_VALUE_OPTIONS:
            next(words, None)
        elif word.startswith("-") and not word.startswith("--"):
            for i, option in enumerate(word[1:], 2):
                if option in "CfIoWE":
                    if len(word) == i:
                        next(words, None)
                    break
                if option in "jlO":
                    break  # a separate optional value is never a test goal
    return False


def _python_phase(args: list[str]) -> str:
    if args[0] in _INFO_OPTIONS:
        return "inspect"
    invocation = python_run(tuple(args))
    if invocation and invocation[0] == "-m" and invocation[1]:
        module, *module_args = invocation[1]
        if module == "coverage":
            return _coverage_phase(module_args) or "run"
        if phase := _PYTHON_MODULE_PHASES.get(module):
            return "inspect" if _INFO_OPTIONS.intersection(module_args) else phase
    return "run"


def _runtime_phase(program: str, args: list[str]) -> str:
    """Read interpreter options up to the application entry point."""
    value_options = _RUNTIME_VALUE_OPTIONS[program]
    words = iter(enumerate(args))
    for index, word in words:
        if not word.startswith("-") or word in {"-", "--"}:
            break
        if program == "node" and word.startswith("--"):
            word = word.replace("_", "-")
        if word in _INFO_OPTIONS:
            return "inspect"
        if program == "java" and word.partition("=")[0] in _JAVA_APPLICATION:
            break
        if word in value_options or _cluster_takes_value(program, word) or _node_print_operand(
            program, word, args[index + 1:index + 2]
        ):
            next(words, None)
    return "run"


def _cluster_takes_value(program: str, word: str) -> bool:
    cluster = _RUNTIME_SHORT_CLUSTERS.get(program)
    return cluster is not None and cluster.fullmatch(word) is not None


def _node_print_operand(program: str, word: str, following: list[str]) -> bool:
    return program == "node" and word in {"-p", "--print"} and bool(following and following[0] and not following[0].startswith("-"))


def _executable_phase(program: str, args: list[str], command: str, writes: bool) -> str | None:
    """The phase of a known executable, if this command view supplies one."""
    if program == "git":
        args = _git_args(args)
        command = shlex.join([program, *args])
    if program in INSPECT_HEADS or (program == "command" and args[:1] == ["-v"]):
        return "author" if writes else "inspect"
    if PYTHON.fullmatch(program) and args:
        return _python_phase(args)
    if program in _RUNTIME_VALUE_OPTIONS and args:
        return _runtime_phase(program, args)
    if classify := _EXECUTABLE_PHASES.get(program):
        return classify(args)
    if _INFO_OPTIONS.intersection(args):
        return "inspect"
    if program == "make" and _make_runs_tests(args):
        return "test"
    for label, pattern in PHASES:
        if pattern.match(command):
            return "author" if writes and label == "inspect" else label
    return None


def _command_head(part: str) -> str:
    """The command text past shell syntax and leading assignments."""
    head = LEAD.sub("", part.strip()).lstrip("({").rstrip(")}").rstrip()  # a subshell's parens are not words
    while (prefix := PREFIX.match(head)):
        head = head[prefix.end():]
    return head


def _argument_text(part: str, head: str) -> str:
    text = without_redirects(head)
    # Removing a redirect can expose a closing parenthesis, as in ``(pytest) 2>&1``.
    return text.rstrip().rstrip(")}") if LEAD.sub("", part.strip()).startswith(("(", "{")) else text


def phase_of(part: str, *, writes: bool | None = None) -> str | None:
    """The phase label of one command part, or ``None`` for noise and pure reads."""
    part = _without_guard(part)
    head = _command_head(part)
    if writes is None:
        writes = writes_output_file(head)
    try:
        words = shlex.split(_argument_text(part, head))
    except ValueError:
        return "other"
    if not words or words[0] in NOISE:
        return "author" if writes else None

    for argv in command_words(words):
        program, args = argv[0], argv[1:]
        command = shlex.join(argv)
        if program in NOISE:
            return "author" if writes else None
        if program == "sed" and sed_writes(command):
            return "author"
        if READ_ONLY.match(command):
            return "author" if writes else None
        if label := _executable_phase(program, args, command, writes):
            return label
    if words[0].startswith("./"):
        return "run"
    return "author" if writes else "other"


def _wrapped_script(stage: str) -> str | None:
    try:
        words = shlex.split(without_redirects(stage))
    except ValueError:
        return None
    for program, *args in command_words(words):
        script = literal_shell_script(program, args)
        if script is not None:
            return script
    return None


def _outer_mask(text: str) -> str:
    """``text`` with quoted text and substitution spans blanked (same length)."""
    outer, _ = split_substitutions(text, keep_width=True)
    return masked(outer)


_GUARD = re.compile(r"[\s{]*(?:(?:do|then|else|if|elif|while|until|time|!)\s+|\((?!\()[ \t]*)*(\[\[(?=\s)|(?:for\s+)?\(\()")
_TEST_END = re.compile(r"(?<=\s)\]\](?![^\s;&|<>()`])")


def _guard_end(scan: str, start: int = 0) -> int:
    """Offset past a test or arithmetic expression at the start of a masked stage."""
    guard = _GUARD.match(scan, start)
    if not guard:
        return start
    if guard[1] == "[[":
        closing = _TEST_END.search(scan, guard.end())
        return closing.end() if closing else start
    end = close_of(scan, guard.end())
    return end + 2 if scan.startswith("))", end) else start


def _without_guard(text: str) -> str:
    """Replace a guard with a no-op, keeping any redirects outside its expression."""
    end = _guard_end(masked(text))
    return ": " + text[end:] if end else text


def pipe_stages(text: str) -> list[str]:
    """The stages of a pipeline: ``text`` split at its unquoted, outer single ``|``.

    ``||`` is not a pipe, nor an escaped ``\\|``, nor a pipe inside ``$( )`` or backticks.
    """
    scan = _outer_mask(text)  # same length, so the offsets agree
    stages: list[str] = []
    start = 0
    guard_end = _guard_end(scan)
    for i, ch in enumerate(scan):
        if i < guard_end or ch != "|":
            continue
        follows_operator = i > 0 and scan[i - 1] in "|>" and not _escaped(scan, i - 1)
        if scan[i + 1:i + 2] == "|" or follows_operator or _escaped(scan, i):
            continue
        stages.append(text[start:i])
        start = i + 2 if scan[i + 1:i + 2] == "&" else i + 1
        guard_end = _guard_end(scan, start)
    stages.append(text[start:])
    return stages


def _escaped(text: str, i: int) -> bool:
    """Whether the character at ``i`` is escaped: an odd run of backslashes right before it."""
    run = 0
    j = i - 1
    while j >= 0 and text[j] == "\\":
        run += 1
        j -= 1
    return run % 2 == 1


def pipeline_labels(stages: list[tuple[str, bool]]) -> list[str]:
    """The labels a pipeline adds from each stage, including scripts run by a shell.

    The first stage is its own command. A later stage counts when it does real work (``cat log | pytest`` is a
    test). A later stage that writes is an author step (``xargs rm``, ``xargs sed -i``, ``head x | tee y``), except
    a tee after a stage that did real work: it logs that stage, as a redirect after a command adds no step.
    Filters (``grep``, ``sort``, ``uniq``) after the first stage add nothing.
    """
    out: list[str] = []
    for i, (stage, writes) in enumerate(stages):
        script = _wrapped_script(stage)
        if script is not None:
            labels = command_labels(script)
            if writes and all(label == "inspect" for label in labels):
                labels = ["author"]
        else:
            label = phase_of(stage, writes=writes)
            labels = [] if label is None else [label]
        for label in labels:
            if i == 0 or label in PIPE_WORK or (label == "author" and not _logs_pipeline_work(stage, out)):
                out.append(label)
    return out



def _logs_pipeline_work(stage: str, labels: list[str]) -> bool:
    return TEE.match(stage) is not None and any(label in PIPE_WORK for label in labels)


_SUB_MARK = "__dokimi_sub__"  # what a command substitution leaves in the command it sits in: an argument, not a run
_SUB_WORD = f" {_SUB_MARK} "
PREFIX = re.compile(rf"""\s*(?:{_SUB_MARK}|[A-Za-z_]\w*=(?:"[^"]*"|'[^']*'|[^\s"'])*)(?:\s+|$)""")  # leading NAME=value sets a variable, a run's output names no tool


def split_substitutions(text: str, *, procs: bool = True, keep_width: bool = False) -> tuple[str, list[str]]:
    """``text`` with each command substitution replaced by ``SUB``, and the bodies of those commands.

    ``$(...)``, backticks and ``<(...)``/``>(...)`` run their command, so each body is labelled as a command of
    its own. Single quotes stop all of them; double quotes stop ``<(`` and ``>(`` but not ``$(`` or backticks.
    """
    out: list[str] = []
    bodies: list[str] = []
    in_single = in_double = False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_single:
            in_single = ch != "'"
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < len(text):
            out.append(text[i:i + 2])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = True
        elif ch == '"':
            in_double = not in_double
        elif ch == "`" and text.find("`", i + 1) != -1:
            end = text.find("`", i + 1)
            bodies.append(text[i + 1:end])
            out.append(_substitution_word(end + 1 - i, keep_width))
            i = end + 1
            continue
        elif text.startswith("$(", i) or (procs and not in_double and text.startswith(("<(", ">("), i)):
            end = close_of(text, i + 2)
            if end < len(text):  # an unclosed one opens nothing: its text stays literal
                if text.startswith("$((", i):  # arithmetic runs no command, but a $( inside it does
                    bodies.extend(split_substitutions(text[i + 2:end], procs=False)[1])  # bash rejects <( in $(( ))
                else:
                    bodies.append(text[i + 2:end])
                out.append(_substitution_word(end + 1 - i, keep_width))
                i = end + 1
                continue
        out.append(ch)
        i += 1
    return "".join(out), bodies


def _substitution_word(width: int, keep_width: bool) -> str:
    return "$" + "q" * (width - 1) if keep_width else _SUB_WORD


def command_labels(text: str) -> list[str]:
    """The labels of one command event; ``bash -c '...'`` counts as the command it runs.

    A command substitution is labelled as a command of its own, ahead of the command it sits in.
    """
    labels: list[str] = []
    functions = FunctionBody()
    script = without_shell_continuations(without_heredocs(text, exact=True))
    for part in split_script(script):
        stages: list[tuple[str, bool]] = []
        for stage in pipe_stages(part.text):
            outer, bodies = split_substitutions(stage, keep_width=True)
            if functions.contains(masked(outer)):
                stages.append(("", False))
                continue
            for body in bodies:
                labels.extend(command_labels(body))
            normalized, _ = split_substitutions(stage)
            stages.append((normalized, writes_output_file(_without_guard(outer))))
        labels.extend(pipeline_labels(stages))
    return labels


def event_labels(event: dict[str, Any]) -> list[str]:
    """The labels one event adds to the main thread's graph (empty for noise and for probes)."""
    if event.get("denied"):
        return []  # a refused call ran nothing, whatever its kind
    kind = event.get("kind")
    if kind == "command":
        return command_labels(str(event.get("text") or ""))
    if kind == "read":
        return ["read"]
    if kind == "edit":
        return ["author"]
    if kind == "tool":
        name = str(event.get("name") or "").lower()
        return [TOOL_LABELS.get(name, name or "tool")]
    return []


def trace_path(events: Iterable[dict[str, Any]]) -> list[str]:
    """The main thread's labels in order, consecutive repeats collapsed."""
    path: list[str] = []
    for event in events:
        if event.get("agent") is not None:
            continue
        for label in event_labels(event):
            if not path or path[-1] != label:
                path.append(label)
    return path


def shape(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The graph of one run: its path, hops, loops and how many labelled steps it took before collapsing."""
    events = list(events)
    steps = sum(len(event_labels(e)) for e in events if e.get("agent") is None)
    path = trace_path(events)
    counts = Counter(path)
    return {
        "path": path,
        "hops": len(path),
        "loops": len(path) - len(counts),
        "steps": steps,
        "labels": dict(counts.most_common()),
    }
