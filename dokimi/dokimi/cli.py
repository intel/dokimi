#!/usr/bin/env python3
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""CLI for dokimi: docs check, docs compare, report."""

from __future__ import annotations

import argparse
import shlex
import sys
import threading
import traceback
from collections.abc import Sequence
from typing import NoReturn

from dokimi.commands import (
    agent_run,
    answers,
    arms,
    backends,
    delivery,
    baseline,
    benchmark,
    catalog,
    content,
    context,
    dashboard,
    data,
    evaluate,
    explore,
    memory,
    orchestrate,
    personas,
    questions,
    release_check,
    repo,
    report,
    run,
    runs,
    scan_choice,
    scorecard_build,
    skill,
    subjects,
    tasks,
    tools,
    visibility,
)
from dokimi import __version__, cli_routes, llm_cli, process
from dokimi.cli_types import positive_int
from dokimi.console import tolerate_console_encoding
from dokimi.defaults import JUDGE_MODEL_FOR_PROVIDER
from dokimi.exit_codes import EXIT_INFRA, EXIT_USAGE
from dokimi.judge_rule import (
    JudgeIsAnswerer,
    apply_default_judge,
    default_judge_conflict,
    follow_answerer_cli,
    infer_judge_provider,
    refuse_judge_model,
)
from dokimi.model_names import direct_model_provider


def _subparsers(parser: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


def _route_help(text: str | None, path: tuple[str, ...]) -> str:
    """The one-line help of a route with its cost label: the parser's text, else the table's."""
    base = text or cli_routes.summary_of(path) or ""
    cost = cli_routes.cost_of(path)
    return " ".join(part for part in (base, f"[{cost}]" if cost else "") if part)


def _label_routes(parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()) -> None:
    """Append the cost label to every subcommand's help line, at every depth."""
    sub = _subparsers(parser)
    if sub is None:
        return
    listed = {action.dest: action for action in sub._choices_actions}
    visited: set[int] = set()
    for name, child in sub.choices.items():
        if id(child) in visited:  # an alias: the same parser under a second name
            continue
        visited.add(id(child))
        path = (*prefix, name)
        if name in listed:
            listed[name].help = _route_help(listed[name].help, path)
        _label_routes(child, path)


class _RoutedParser(argparse.ArgumentParser):
    """The top-level parser. Its ``--help`` lists the roots by section (``dokimi.cli_routes``)."""

    def parse_known_args(self, args=None, namespace=None):
        ns, extras = super().parse_known_args(args, namespace)
        help_argv = getattr(ns, "_help_argv", None)  # the leaf's --help command, set by _LeafParser; not an option
        if help_argv is not None:
            del ns._help_argv
        # An option before the leaf name ends up here: the parsed leaf's namespace has its kind and --json.
        if extras and _emits_cli_output(ns):
            _usage_document(getattr(ns, "cli_kind", None) or ns.cmd, f"unrecognized arguments: {' '.join(extras)}",
                            help_argv=help_argv)
        return ns, extras

    def format_help(self) -> str:
        sub = _subparsers(self)
        listed = {action.dest: action for action in sub._choices_actions} if sub else {}
        fmt = self._get_formatter()
        fmt.add_usage(self.usage, self._actions, self._mutually_exclusive_groups)
        fmt.start_section("Common tasks")
        fmt.add_text(
            "Analyze Claude Code traces locally (no model call):\n"
            "  Compare peak and total prompt tokens, including cache:\n"
            f"    {context.TRACE_COMPARE_EXAMPLE}\n"
            "  Measure window fill (replace 128000 with the window size):\n"
            '    dokimi context trace "run.jsonl" --window 128000 --json\n'
            "  Inspect individual calls, cache and compaction:\n"
            '    dokimi context trace "run.jsonl" --calls --json\n'
            "  Details: dokimi context trace --help"
        )
        fmt.end_section()
        # A parser root missing from cli_routes.ROOTS is left out of this list;
        # test_route_table_matches_the_parser_leaves_and_roots fails on it.
        for section in cli_routes.SECTIONS:
            roots = [root for root in cli_routes.ROOTS if root.section == section]
            if not roots:
                continue
            fmt.start_section(section)  # the formatter adds the colon
            for root in roots:
                action = listed.get(root.name)
                if action is None:  # a route with no help= in its parser: listed from the table
                    action = argparse.Action([], root.name, help=_route_help(None, (root.name,)))
                    if root.aliases:
                        action.metavar = f"{root.name} ({', '.join(root.aliases)})"
                fmt.add_argument(action)
            fmt.end_section()
        fmt.start_section("options")
        fmt.add_arguments([action for action in self._actions if action.option_strings])
        fmt.end_section()
        return fmt.format_help()


def _usage_document(kind: str, message: str, *, help_argv: list[str] | None = None) -> None:
    """A --json leaf's usage error (a bad value, a missing or unknown argument) prints its failed document first;
    argparse then prints its usage on stderr and exits 2. One document per run: a leaf that already printed
    its own (its extras, reported again by the root) keeps it. ``help_argv`` is the leaf's ``--help`` command:
    it goes in ``next`` as a free step, since the caller still has to choose the corrected arguments."""
    from dokimi import cli_output

    if cli_output.printed():
        return
    doc = cli_output.error_document(kind, "input", message, run_id=cli_output.current_run_id(), reason=message)
    doc["next"] = cli_output.input_help_steps(help_argv)
    cli_output.emit(doc)


def _leaf_kind(parser: argparse.ArgumentParser) -> str:
    """The kind a leaf's document names: its cli_kind, else its name ("backends", not "dokimi backends")."""
    return parser._defaults.get("cli_kind") or parser.prog.removeprefix("dokimi ")


def _leaf_at(parser: argparse.ArgumentParser, tokens: Sequence[str]) -> argparse.ArgumentParser | None:
    """The leaf parser that ``tokens`` name, walking the subcommands from the root; None when they name no leaf."""
    node = parser
    for token in tokens:
        sub = _subparsers(node)
        if sub is None or token not in sub.choices:
            break
        node = sub.choices[token]
    return node if node is not parser and _subparsers(node) is None else None


def _moved_exit(parser: argparse.ArgumentParser, argv: list[str], text: str) -> NoReturn:
    """A moved command or spelling exits 2 with its hint on stderr. Under --json the new leaf's failed document
    (error code ``moved``) comes first, so every --json exit of a leaf has its document."""
    from dokimi import cli_output

    leaf = _leaf_at(parser, argv)
    if leaf is not None and leaf._defaults.get("emits_cli_output") and _json_requested(leaf, argv):
        cli_output.emit(cli_output.error_document(_leaf_kind(leaf), "moved", text, reason=text,
                                                  run_id=cli_output.current_run_id()))
    parser.exit(EXIT_USAGE, text + "\n")


def _move_option(leaf: argparse.ArgumentParser, name: str) -> argparse.Action | None:
    actions = leaf._option_string_actions
    if name in actions:
        return actions[name]
    if name.startswith("--") and leaf.allow_abbrev:
        matches = [action for flag, action in actions.items() if flag.startswith(name)]
        return matches[0] if len(matches) == 1 else None
    return None


def _move_arguments(
    leaf: argparse.ArgumentParser, tokens: list[str],
) -> tuple[list[tuple[str | None, list[str]]], list[str]]:
    """Group option values using the replacement leaf's parser, keeping the source separate."""
    options: list[tuple[str | None, list[str]]] = []
    positional: list[str] = []
    rest = iter(tokens)
    for token in rest:
        if token == "--":
            positional.extend(rest)
            break
        if token == "-" or not token.startswith("-"):
            positional.append(token)
            continue
        name, equals, _ = token.partition("=")
        action = _move_option(leaf, name)
        value = next(rest, None) if action is not None and action.nargs is None and not equals else None
        options.append((action.dest if action is not None else None, [token] if value is None else [token, value]))
    return options, positional


def _catalog_move(leaf: argparse.ArgumentParser, argv: list[str]) -> list[str]:
    options, positional = _move_arguments(leaf, argv[2:])
    named = {dest for dest, _ in options}
    if "help" in named:
        return ["catalog", "check", "--help"]
    translated = argv[:2]
    if "root" not in named:
        root = positional.pop(0) if positional else "."
        translated.extend([f"--root={root}"] if root.startswith("-") else ["--root", root])
    translated.extend(token for _, words in options for token in words)
    if "kind" not in named:
        translated.extend(["--kind", "skills"])
    if not named.intersection({"format", "json", "jsonl"}):
        translated.extend(["--format", "json"])
    return [*translated, *(["--", *positional] if positional else [])]


def _schema_move_hint(leaf: argparse.ArgumentParser, argv: list[str]) -> str:
    options, sources = _move_arguments(leaf, argv[2:])
    if any(dest == "schema_only" for dest, _ in options):
        return ""
    refused = {dest for _, dest, _ in leaf.get_default("schema_refused")}
    kept = [token for dest, words in options if dest is not None and dest not in refused for token in words]
    source = sources[0] if sources else "."
    if sources and source.startswith("-"):
        kept.append("--")
    return "\nFor schema validation without Docker: " + shlex.join(
        ["dokimi", "eval", "check", "--schema-only", *kept, source],
    )


def _retired_exit(parser: argparse.ArgumentParser, old: list[str], moved: list[str]) -> NoReturn:
    leaf = _leaf_at(parser, moved)
    if leaf is not None and old[:2] == ["catalog", "scan"]:
        moved = _catalog_move(leaf, moved)
    text = cli_routes.moved_text(moved)
    if leaf is not None and old[:3] == ["repo", "tasks", "check"]:
        text += _schema_move_hint(leaf, moved)
    _moved_exit(parser, moved, text)


def _json_requested(parser: argparse.ArgumentParser, tokens: Sequence[str]) -> bool:
    """True when argparse reads ``--json`` as this parser's option in ``tokens``: the exact token, a prefix
    argparse accepts (``--jso``), or ``--json=<value>``. Tokens after a bare ``--`` are positional."""
    for token in tokens:
        if token == "--":
            return False
        name = token.partition("=")[0]
        if len(name) < 3 or not name.startswith("--") or not "--json".startswith(name):
            continue
        if name == "--json":
            return True
        if parser.allow_abbrev and [o for o in parser._option_string_actions if o.startswith(name)] == ["--json"]:
            return True
    return False


class _LeafParser(argparse.ArgumentParser):
    """A subcommand's parser: under --json, a usage error of an opted-in leaf prints its document too."""

    _json_argv = False  # set per parse: whether this leaf's own tokens ask for --json

    def _document_kind(self) -> str:
        return _leaf_kind(self)  # the kind _document_on_exit writes too

    def _print_usage_document(self, message: str) -> None:
        _usage_document(self._document_kind(), message, help_argv=[*self.prog.split(), "--help"])

    def error(self, message: str) -> NoReturn:
        if self._defaults.get("emits_cli_output") and self._json_argv:
            self._print_usage_document(message)
        super().error(message)

    def parse_known_args(self, args=None, namespace=None):
        self._json_argv = _json_requested(self, sys.argv[1:] if args is None else args)
        ns, extras = super().parse_known_args(args, namespace)
        # For the root, which reports extras before the leaf name; a group parser keeps its leaf's, the innermost.
        if not hasattr(ns, "_help_argv"):
            ns._help_argv = [*self.prog.split(), "--help"]
        if not hasattr(ns, "_leaf_help_argv"):  # kept on the namespace: an input error's document names it in next
            ns._leaf_help_argv = [*self.prog.split(), "--help"]
        # argparse reports these on the root parser, which knows no leaf: the document comes from here.
        if extras and self._defaults.get("emits_cli_output") and self._json_argv:
            self._print_usage_document(f"unrecognized arguments: {' '.join(extras)}")
        return ns, extras


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser."""

    p = _RoutedParser(prog="dokimi", formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=_LeafParser)

    # Order preserved to keep --help output stable.
    run.register(sub, positive_int)             # docs: check, compare (#94 M3)
    orchestrate.register(sub, positive_int)     # evaluate (one-command pipeline)
    baseline.register(sub, positive_int)        # baseline
    report.register(sub, positive_int)          # report
    answers.register(sub, positive_int)         # answers
    eval_sub = evaluate.register(sub, positive_int)  # eval: the groups below join it (#94 M1)
    personas.register(eval_sub, positive_int)   # eval personas
    questions.register(eval_sub, positive_int)  # eval questions, eval import
    benchmark.register(sub, positive_int)       # benchmark
    dashboard.register(sub, positive_int)       # dashboard
    arms.register(sub, positive_int)            # arms
    subjects.register(sub, positive_int)        # subjects (scorecards)
    agent_run.register(sub, positive_int)
    tasks.register(sub, positive_int, eval_sub)  # tasks; eval tasks list, eval inspect
    catalog.register(sub, positive_int, eval_sub)  # catalog; eval triggers generate; catalog intents
    explore.register(sub, positive_int)         # explore (ExploreBench)
    skill.register(sub, positive_int)           # skill: check, routing, sensitivity
    content.register(sub, positive_int)         # content: novelty, shorten
    release_check.register(sub)
    scan_choice.register(sub, positive_int)
    scorecard_build.register(sub)
    repo.register(sub, positive_int, eval_sub)  # repo; eval check
    tools.register(sub, positive_int)           # tools (tool-choice probes)
    memory.register(sub, positive_int)          # memory: lint, brief, diff (#728)
    context.register(sub, positive_int)         # context trace; trace inspect, consistency, prefilter
    runs.register(sub, positive_int)            # runs (the artifacts under the runs root)
    delivery.register(sub)
    backends.register(sub, positive_int)        # backends (CLI providers)
    data.register(sub, positive_int)            # data: schema, export, import docling (#94 M2)

    visibility.register(sub, positive_int)
    _label_routes(p)
    return p


def _names_model(token: str) -> bool:
    """True for ``--model`` (``=value`` too) or an argparse abbreviation of it (``--mod``)."""
    flag = token.split("=", 1)[0]
    return flag.startswith("--mod") and "--model".startswith(flag)


def _names_provider(token: str, role: str) -> bool:
    """True for a provider flag, including a value or argparse abbreviation."""
    flag = token.split("=", 1)[0]
    return flag.startswith(f"--{role}-p") and f"--{role}-provider".startswith(flag)


def _fill_default_judge(parser: argparse.ArgumentParser, args: argparse.Namespace, *, separate_flags: bool) -> None:
    if (getattr(args, "judge_model", None) is not JUDGE_MODEL_FOR_PROVIDER
            or getattr(args, "defer_judge_default", False)):
        return
    matrix = getattr(args, "matrix_cells", None) or getattr(args, "matrix_cell", None)
    try:
        apply_default_judge(args, matrix=bool(matrix), named=args.judge_provider_named)
    except ValueError as e:
        if isinstance(e, JudgeIsAnswerer) and not separate_flags:
            parser.error(f"{default_judge_conflict(args.model)}; "
                         "pass --judge PROVIDER/MODEL to choose another model")
        parser.error(str(e))


def _repo_scan_compat(argv: list[str]) -> list[str]:
    """Accept the old gate spelling for one release, keeping stdout available for JSON."""
    if argv[:2] == ["repo", "scan"]:
        end = argv.index("--") if "--" in argv else len(argv)
        if "--fail-on-fail" in argv[2:end]:
            print("Warning: --fail-on-fail is deprecated. Use --fail-on=fail.", file=sys.stderr)
            return [("--fail-on=fail" if arg == "--fail-on-fail" else arg) for arg in argv[:end]] + argv[end:]
    return argv


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse ``argv`` (default ``sys.argv[1:]``), then fill in defaults that hang on another flag.

    A left-out ``--judge-model`` becomes the default judge that runs on ``--judge-provider``,
    read once every flag is parsed, so the two flags can come in either order.
    """
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        moved = cli_routes.moved_argv(raw)
        moved_flags = cli_routes.moved_flags_argv(raw if moved is None else moved)  # a retired flag raises here
    except cli_routes.RetiredFlagError as exc:
        parser.error(str(exc))
    if moved is not None:  # a tombstone: say where the command went, do not run anything
        _retired_exit(parser, raw, moved_flags or moved)  # the moved flag too, in one step
    if moved_flags is not None:  # a moved flag spelling: print the argv with the new one
        _moved_exit(parser, moved_flags, cli_routes.moved_text(moved_flags))
    args = parser.parse_args(_repo_scan_compat(raw))
    # argparse fills --judge-provider with its default (anthropic), so the rule needs to know whether one was named.
    # ``--judge PROVIDER/MODEL`` sets it too (ProviderModelAction), so keep what the parser stored.
    args.judge_provider_named = bool(getattr(args, "judge_provider_named", False)) or any(
        _names_provider(t, "judge") for t in raw)
    args.model_named = any(_names_model(t) for t in raw)
    separate_judge_flags = args.cmd in {"arms", "subjects", "skill", "catalog", "content"}
    # A command that reads its answerer from a descriptor (subjects run) resolves the judge itself, once it is loaded.
    infer_judge_provider(args)
    if hasattr(args, "ragas_model") and not any(_names_provider(t, "ragas") for t in raw):
        args.ragas_provider = direct_model_provider(args.ragas_model, args.ragas_provider)
    _fill_default_judge(parser, args, separate_flags=separate_judge_flags)
    # An explicit --judge-model on a CLI answerer judges on its CLI too, unless --judge-provider names one.
    # A command that defers its judge (subjects run) follows its answerer once the descriptor is loaded.
    if not getattr(args, "defer_judge_default", False):
        follow_answerer_cli(args, matrix=bool(getattr(args, "matrix_cells", None) or getattr(args, "matrix_cell", None)),
                            named=args.judge_provider_named)
    cur_judge_provider, cur_judge_model = getattr(args, "judge_provider", None), getattr(args, "judge_model", None)
    if cur_judge_provider in llm_cli.BACKENDS and cur_judge_model is not None \
            and not llm_cli.accepts_model(cur_judge_provider, cur_judge_model):
        # Checked here, before any persona or answer is generated for the run.
        parser.error(refuse_judge_model(cur_judge_provider, cur_judge_model, named=args.judge_provider_named,
                                        answerer_provider=getattr(args, "provider", None),
                                        separate_flags=separate_judge_flags))
    provider, model = getattr(args, "provider", None), getattr(args, "model", None)
    # With --matrix-cells every cell sets its own provider and model (checked when applied), so the
    # top-level model is not the one that runs.
    if provider in llm_cli.BACKENDS and model is not None and not llm_cli.accepts_model(provider, model) \
            and not getattr(args, "matrix_cells", None):
        # The default answer model is not a Claude model: left out, every call would fail.
        parser.error(f"--model {provider}/ takes a Claude model (sonnet, haiku, opus or a claude-* id), "
                     f"not {model!r}: pass --model {provider}/<Claude model>")
    # A CLI that takes any model name would be sent the default (an API model name) when --model is left out.
    if provider in llm_cli.BACKENDS and llm_cli.BACKENDS[provider].any_model and model is not None \
            and not getattr(args, "model_named", True) and not getattr(args, "matrix_cells", None):
        parser.error(f"pass --model {provider}/<MODEL>: the default {model!r} is an API model")
    _warn_extractor_provider(args)
    return args


def _warn_extractor_provider(args: argparse.Namespace) -> None:
    provider = getattr(args, "extract_provider", None)
    judges = getattr(args, "judges", None)
    judge_provider = judges[0].partition("/")[0] if judges else getattr(args, "judge_provider", None)
    if (judges or args.judge_provider_named) and judge_provider == "openrouter" and provider in ("anthropic", "openai"):
        ref = args.extract_model
        if not ref.startswith(f"{provider}/"):
            ref = f"{provider}/{ref}"
        print(f"WARNING: --extract-model {ref} selects {provider}. To keep the extractor on OpenRouter, "
              f"pass --extract-model openrouter/{ref}", file=sys.stderr)


def _emits_cli_output(args: argparse.Namespace) -> bool:
    """True for a leaf that opted in (``emits_cli_output``) and was run with ``--json``."""
    return bool(getattr(args, "emits_cli_output", False) and getattr(args, "json", False))


def _exit_with_document(args: argparse.Namespace, code: str, message: str) -> NoReturn:
    """Print the cli_output.v1 error document on stdout and exit with the code §2.6 gives it."""
    from dokimi import cli_output

    kind = getattr(args, "cli_kind", args.cmd)  # a group leaf names itself, e.g. "runs list"
    doc = cli_output.error_document(kind, code, message, run_id=cli_output.current_run_id(), reason=message)
    if code in ("input", "no_credentials"):  # the default (#94 F2): the free --help of this leaf names what it accepts
        doc["next"] = cli_output.input_help_steps(cli_output.input_help_argv(args))
    cli_output.emit(doc)
    sys.exit(cli_output.EXIT_OF_ERROR[code])


def _document_on_exit(args: argparse.Namespace, code: int) -> None:
    """A --json leaf that exits non-zero without its document (a ``✗`` line, a helper's exit): print the
    document that says so, with the same exit code: 2 is input, 5 infra, 1 a failed run."""
    from dokimi import cli_output

    if cli_output.printed():
        return
    kind = getattr(args, "cli_kind", args.cmd)  # a group leaf names itself, e.g. "runs list"
    reason = f"exit {code}: see stderr"
    if code in (EXIT_USAGE, EXIT_INFRA):
        doc = cli_output.error_document(kind, "input" if code == EXIT_USAGE else "infra", "see stderr",
                                        run_id=cli_output.current_run_id(), reason=reason)
        if code == EXIT_USAGE:
            doc["next"] = cli_output.input_help_steps(cli_output.input_help_argv(args))
    else:
        doc = cli_output.envelope(kind, run_id=cli_output.current_run_id(), status="failed", reason=reason)
    cli_output.emit(doc)


def main() -> None:
    """Entry point."""
    if threading.current_thread() is threading.main_thread():  # signal.signal works only there
        process.install_signal_handlers()  # SIGTERM/SIGHUP: kill the process groups we started, then exit
    tolerate_console_encoding()
    from dokimi import cli_output
    from dokimi.artifacts import run_id
    from dokimi.files import InputError

    cli_output.reset()  # before the parse: a usage error prints its document from there
    args = parse_args()

    try:
        run_id()  # a malformed DOKIMI_RUN_ID stops here, not at the first save after paid calls
        args.func(args)
    except (InputError, llm_cli.SamplingError) as exc:  # bad input, not a bug: no traceback
        if _emits_cli_output(args) and not cli_output.printed():  # a leaf that printed its own document keeps it
            code = exc.error_code if isinstance(exc, InputError) else "input"  # no_credentials for a sign-in
            _exit_with_document(args, code, str(exc) or type(exc).__name__)
        print(f"Error: {exc}", file=sys.stderr)
        # 2 is the one code for bad input: 1 is the verdict of `eval judge validate` and of the
        # --strict gates, and a malformed file must not read as a failed gate.
        sys.exit(EXIT_USAGE)
    except Exception as exc:  # noqa: BLE001 - printed with its traceback, exit 5
        # A crash is an infra failure, exit 5 for every command (§2.6): it never reads as a failed verdict.
        traceback.print_exc()
        if _emits_cli_output(args) and not cli_output.printed():  # a leaf that printed its document keeps it
            _exit_with_document(args, "infra", f"{type(exc).__name__}: {exc}")
        sys.exit(EXIT_INFRA)
    except SystemExit as exc:  # every exit code of a --json leaf carries its document (§2.7)
        if _emits_cli_output(args) and isinstance(exc.code, int) and exc.code:
            _document_on_exit(args, exc.code)
        raise


if __name__ == "__main__":
    main()
