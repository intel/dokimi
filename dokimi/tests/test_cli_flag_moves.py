# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The output and tokens concepts' moves (issue #94 §2.4, F1b).

Old spellings tombstone, new ones parse the same.
"""

from __future__ import annotations

import argparse

import shlex
import sys

import pytest

from dokimi import cli, cli_flags, cli_routes
from dokimi.defaults import DEFAULT_ANSWER_PROVIDER
from tests.cli_refusal import refusal


def _tombstone(argv: list[str], capsys) -> str:
    """The text of the tombstone that ``argv`` prints; it must exit 2 without running anything."""
    with pytest.raises(SystemExit) as exc:
        cli.parse_args(argv)
    assert exc.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("leaf", cli_flags.JUDGE_MOVED_LEAVES)
@pytest.mark.parametrize(("options", "ref"), [
    (["--judge-provider", "openai", "--judge", "gpt-4o"], "openai/gpt-4o"),
    (["--judge=gpt-4o", "--judge-provider=openai"], "openai/gpt-4o"),
    (["--judge-provider", "openai", "--judge", "anthropic/claude-sonnet-5-5"], "anthropic/claude-sonnet-5-5"),
    (["--judge", "anthropic/claude-sonnet-5-5", "--judge-provider", "openai"], "anthropic/claude-sonnet-5-5"),
    (["--judge-provider", "openai", "--judge", "gpt-4o", "--judge-model", "gpt-4o-mini"], "openai/gpt-4o-mini"),
])
def test_a_retired_judge_provider_combines_with_the_last_judge_model(leaf, options, ref):
    assert cli_routes.moved_flags_argv([*leaf, *options]) == [*leaf, "--judge", ref]


def test_the_mixed_judge_tombstone_prints_a_command_that_uses_the_named_provider(capsys):
    required = ["benchmark", "run", "--library", "onetbb"]
    text = _tombstone([*required, "--judge-provider", "openai", "--judge", "gpt-4o"], capsys)
    suggested = shlex.split(text.split("moved: ", 1)[1].strip())
    assert suggested == ["dokimi", *required, "--judge", "openai/gpt-4o"]
    args = cli.parse_args(suggested[1:])
    assert (args.judge_provider, args.judge_model) == ("openai", "gpt-4o")


def test_the_retired_answer_provider_joins_a_model_with_a_slash():
    base = ["benchmark", "run", "--library", "onetbb"]
    old = [*base, "--provider", "openrouter", "--model", "anthropic/claude-sonnet-5-5"]
    assert cli_routes.moved_flags_argv(old) == [
        *base, "--model", "openrouter/anthropic/claude-sonnet-5-5",
    ]


@pytest.mark.parametrize("provider", [["--provider", ""], ["--provider="]])
def test_an_empty_retired_provider_suggests_the_bare_model(provider, capsys):
    required = ["benchmark", "run", "--library", "onetbb"]
    text = _tombstone([*required, *provider, "--model", "claude-haiku-5-5"], capsys)
    suggested = shlex.split(text.split("moved: ", 1)[1].strip())
    assert suggested == ["dokimi", *required, "--model", "claude-haiku-5-5"]
    args = cli.parse_args(suggested[1:])
    # an empty provider meant the default, which is the answer provider now
    assert (args.provider, args.model) == (DEFAULT_ANSWER_PROVIDER, "claude-haiku-5-5")


@pytest.mark.parametrize(("first", "last"), [
    (["--judges", "openai/a,openai/b"], ["--judges", "anthropic/c,anthropic/d"]),
    (["--judges=openai/a,openai/b"], ["--judges=anthropic/c,anthropic/d"]),
    (["--judges", "openai/a,openai/b"], ["--judges=anthropic/c,anthropic/d"]),
    (["--judges=openai/a,openai/b"], ["--judges", "anthropic/c,anthropic/d"]),
])
def test_repeated_retired_judges_split_only_the_last_value(first, last, capsys):
    base = ["eval", "judge", "agreement", "--answers", "a.json"]
    text = _tombstone([*base, *first, "--no-stored", *last], capsys)
    suggested = shlex.split(text.split("moved: ", 1)[1].strip())
    assert suggested == ["dokimi", *base, "--no-stored", "--judge", "anthropic/c", "--judge", "anthropic/d"]
    assert cli.parse_args(suggested[1:]).judges == ["anthropic/c", "anthropic/d"]


def test_retired_judge_panel_scan_stops_at_the_end_of_options():
    argv = ["eval", "judge", "agreement", "--judges=openai/a,openai/b", "--", "--judges", "anthropic/c"]
    assert cli_routes.moved_flags_argv(argv) == [
        "eval", "judge", "agreement", "--judge", "openai/a", "--judge", "openai/b", "--", "--judges", "anthropic/c",
    ]


@pytest.mark.parametrize(("old", "new"), [
    (["benchmark", "run", "--library", "x", "--output-dir", "d"],
     ["benchmark", "run", "--library", "x", "--out-dir", "d"]),
    (["arms", "run", "--out-json", "a.json"], ["arms", "run", "--out", "a.json"]),
    (["docs", "check", "--out-json=b.json"], ["docs", "check", "--out=b.json"]),
    (["repo", "run", "src", "--out", "runs"], ["repo", "run", "src", "--out-dir", "runs"]),
    (["eval", "check", "src", "--out", "w"], ["eval", "check", "src", "--out-dir", "w"]),
    (["eval", "tasks", "generate", "src", "--out", "t"],
     ["eval", "tasks", "generate", "src", "--out-dir", "t"]),
    # a retired command and a moved flag in one argv: the printed line is the final command
    (["repo", "tasks", "check", "src", "--out", "d"], ["eval", "check", "src", "--out-dir", "d"]),
    # `repo validate --out FILE` wrote the report; the report is --json now, the file is the redirect
    (["repo", "validate", "src", "--out", "r.json"], ["eval", "check", "--schema-only", "src"]),
    (["repo", "validate", "src", "--out"], ["eval", "check", "--schema-only", "src"]),  # no value: still dropped
    (["repo", "validate", "src", "--ou", "r.json"], ["eval", "check", "--schema-only", "src"]),  # argparse prefix
    (["repo", "validate", "src", "--cache", "c"], ["eval", "check", "--schema-only", "src", "--cache-dir", "c"]),
    # the retired parser's prefixes resolve to its own options, not to the new leaf's (--j was --json only;
    # --jobs is --concurrency on eval check; --c was --cache-dir only, --cache and --cache-root collide too)
    (["repo", "validate", "src", "--j"], ["eval", "check", "--schema-only", "src", "--json"]),
    (["repo", "validate", "src", "--c", "c"], ["eval", "check", "--schema-only", "src", "--cache-dir", "c"]),
    (["repo", "validate", "src", "--o", "r.json"], ["eval", "check", "--schema-only", "src"]),
    (["repo", "validate", "src", "--f", "warn"], ["eval", "check", "--schema-only", "src", "--fail-on", "warn"]),
    (["repo", "validate", "src", "--manifest-f", "m.yaml"],
     ["eval", "check", "--schema-only", "src", "--manifest-file", "m.yaml"]),
    # a value option takes the next token only when that token is not an option: `--out` with none is
    # dropped, and the option after it is still printed (the retired parser refused the whole argv)
    (["repo", "validate", "src", "--out", "--fail-on-warning"],
     ["eval", "check", "--schema-only", "src", "--fail-on=warn"]),
    (["repo", "validate", "src", "--out", "--json"], ["eval", "check", "--schema-only", "src", "--json"]),
    # argparse takes a negative number as a value (the retired parser had no option that looks like one)
    (["repo", "validate", "src", "--out", "-1"], ["eval", "check", "--schema-only", "src"]),
    # a `--` ends the options: a source named --out after it stays the source
    (["repo", "validate", "--", "--out"], ["eval", "check", "--schema-only", "--", "--out"]),
    (["repo", "validate", "src", "--", "--out", "r.json"],
     ["eval", "check", "--schema-only", "src", "--", "--out", "r.json"]),
    (["explore", "list", "--json"], ["eval", "tasks", "list", "--format", "localization"]),  # --json is no flag of the new leaf
])
def test_an_old_spelling_tombstones_with_the_new_argv(old, new, capsys):
    text = _tombstone(old, capsys)
    assert " ".join(new) in text
    assert text.splitlines()[0] == "moved: dokimi " + " ".join(new)
    assert cli_flags.registry_problems() == []


@pytest.mark.parametrize(("token", "kept"), [
    ("-report file.json", []),
    ("--unknown=report file.json", []),
    ("--manifest-f=repo file.yaml", ["--manifest-file=repo file.yaml"]),
    ("--man=repo file.yaml", ["--man=repo file.yaml"]),  # ambiguous on the old parser
    ("-h file", ["-h file"]),
    ("-report\tfile.json", ["-report\tfile.json"]),  # argparse recognizes a literal space only
])
def test_retired_out_distinguishes_quoted_paths_from_options(token, kept, capsys):
    text = _tombstone(["repo", "validate", "src", "--out", token], capsys)
    assert shlex.split(text.removeprefix("moved: ")) == ["dokimi", "eval", "check", "--schema-only", "src", *kept]


@pytest.mark.parametrize("argv", [
    ["novelty", "atoms", "--out", "atoms.json"],  # a file on this leaf: `--out` is canonical
    ["repo", "scan", "src", "--out", "report.json"],
    ["repo", "run", "src", "--out-dir", "runs"],  # the new spelling is not rewritten
    ["docs", "check", "--out", "x.json"],
    ["repo", "scan", "--", "--out-json"],  # after `--` every token is a positional, not a flag
    ["repo", "run", "--", "--out", "d"],
])
def test_a_canonical_or_file_spelling_is_not_moved(argv):
    assert cli_routes.moved_flags_argv(argv) is None


def test_the_directory_move_applies_only_to_the_directory_leaves():
    # `--out` names a file on `novelty atoms` and a directory on `repo run`: each leaf keeps its own meaning.
    assert cli_routes.moved_flags_argv(["repo", "run", "src", "--out", "d"]) == [
        "repo", "run", "src", "--out-dir", "d"]
    assert cli_routes.moved_flags_argv(["novelty", "atoms", "--out", "f"]) is None


def test_output_dir_is_offered_only_where_out_dir_is_taken():
    # `--output-dir` used to print `--out-dir` on every leaf; `skill routing` takes no `--out-dir`, so it keeps the error
    assert cli_routes.moved_flags_argv(["repo", "run", "src", "--output-dir", "d"]) == [
        "repo", "run", "src", "--out-dir", "d"]
    assert cli_routes.moved_flags_argv(["skill", "routing", "--output-dir", "d"]) is None


@pytest.mark.parametrize("leaf", [*cli_flags.OUT_AS_DIR_LEAVES, ("benchmark", "run")])
def test_out_json_does_not_move_on_directory_only_leaves(leaf):
    assert cli_routes.moved_flags_argv([*leaf, "--out-json", "report.json"]) is None


# F1b output spellings kept with a reason in the allowlist: a second file beside --out, an input
# directory, or an opt-out (--no-json). Pinned: a move added later meets this list first.
_OUT_MD_LEAVES = (
    ("docs", "check"), ("docs", "compare"), ("arms", "run"), ("arms", "matrix-run"), ("arms", "plugin-delta"),
    ("subjects", "run"), ("tasks", "run"), ("explore", "run"),
)


@pytest.mark.parametrize("leaf", _OUT_MD_LEAVES)
def test_a_kept_out_md_is_not_moved(leaf):
    assert cli_routes.moved_flags_argv([*leaf, "--out", "a.json", "--out-md", "a.md"]) is None


def test_the_out_md_pin_lists_every_leaf_that_takes_it():
    assert set(_leaves_with("--out-md")) == set(_OUT_MD_LEAVES)
    assert set(_OUT_MD_LEAVES) <= set(_leaves_with("--out"))  # each takes the artifact file beside it
    assert ("tools", "preference") in _leaves_with("--items-out")
    assert ("dashboard", "generate") in _leaves_with("--no-json")
    assert ("dashboard", "generate") in _leaves_with("--results-dir")


@pytest.mark.parametrize("argv", [
    ["tools", "preference", "--out", "o.json", "--items-out", "i.json"],
    ["dashboard", "generate", "--no-json"],
    ["dashboard", "generate", "--results-dir", "runs"],
])
def test_a_kept_output_spelling_is_not_moved(argv):
    assert cli_routes.moved_flags_argv(argv) is None


def _leaf_parsers() -> dict[tuple[str, ...], argparse.ArgumentParser]:
    """Each leaf of the CLI tree (its argv path) with its parser."""
    found: dict[tuple[str, ...], argparse.ArgumentParser] = {}

    def walk(node: argparse.ArgumentParser, path: tuple[str, ...]) -> None:
        subs = [a for a in node._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs:
            if path:
                found[path] = node
            return
        for name, sub in subs[0].choices.items():
            walk(sub, (*path, name))

    walk(cli.build_parser(), ())
    return found


_OUTPUT_LEAVES = {
    ("answers", "generate"), ("eval", "import"), ("eval", "judge", "agreement"), ("eval", "judge", "validate"),
    ("eval", "judge", "wording"), ("eval", "personas", "discover"), ("eval", "questions", "analyze"),
    ("eval", "questions", "generate"), ("eval", "questions", "refine"), ("eval", "questions", "review"),
    ("eval", "score", "checklist"), ("eval", "score", "grounding"), ("eval", "score", "pairwise"),
    ("eval", "score", "panel"), ("eval", "score", "pointwise"), ("eval", "score", "reference"),
    ("report", "generate"),
}


def test_the_output_move_applies_to_exactly_the_seventeen_leaves_that_wrote_one_file():
    moved = {leaf for leaf in _leaf_parsers() if cli_routes.moved_flags_argv([*leaf, "--output", "x"]) is not None}
    assert moved == _OUTPUT_LEAVES
    assert _OUTPUT_LEAVES <= set(_leaves_with("--out"))  # each of them accepts the new spelling


def test_the_retired_output_keeps_its_meaning_on_a_leaf_without_out():
    # repo run has no --out-json or --out file: its --output is not a move, so it stays an argparse error
    assert cli_routes.moved_flags_argv(["repo", "run", "src", "--output", "d"]) is None


def _placeholder(action: argparse.Action) -> str:
    if action.choices:
        return str(next(iter(action.choices)))
    if action.type is not None and "--agent" in action.option_strings:
        return "claude-code=model"
    return "1" if action.type is not None else "x"


def _takes_value(action: argparse.Action | None) -> bool:
    return action is not None and action.nargs != 0 and not isinstance(
        action, (argparse._StoreTrueAction, argparse._StoreFalseAction, argparse._StoreConstAction,
                 argparse._CountAction, argparse._HelpAction, argparse._VersionAction))


def _action(parser: argparse.ArgumentParser, spelling: str) -> argparse.Action | None:
    return next((a for a in parser._actions if spelling in a.option_strings), None)


def _target_action(parser: argparse.ArgumentParser, leaf: tuple[str, ...], spelling: str) -> argparse.Action | None:
    """The action the printed argv ends on: the spelling itself, or the one a move on this leaf chains it to."""
    action = _action(parser, spelling)
    if action is not None:
        return action
    for move in cli_flags.FLAG_MOVES:
        if move.old == spelling and leaf in move.leaves:
            return _target_action(parser, leaf, move.new.partition("=")[0])
    return None


def _required_argv(parser: argparse.ArgumentParser) -> list[str]:
    """The arguments a leaf must have to parse: its required options, positionals and required groups."""
    argv: list[str] = []
    for action in parser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
            continue
        if action.option_strings:
            if action.required:
                argv.append(action.option_strings[0])
                if _takes_value(action):
                    argv.append(_placeholder(action))
        elif action.nargs in (None, "+"):
            argv.append(_placeholder(action))
    for group in parser._mutually_exclusive_groups:
        if group.required and not any(a.required for a in group._group_actions):
            first = group._group_actions[0]
            argv.extend(first.option_strings[:1] or [])
            if first.option_strings and _takes_value(first):
                argv.append(_placeholder(first))
    return argv


@pytest.mark.parametrize("move", cli_flags.FLAG_MOVES, ids=lambda m: f"{m.old}->{m.new}")
def test_a_move_prints_argv_that_parses_on_each_leaf_it_applies_to(move):
    # every move is scoped: on each leaf it lists, the printed argv must parse (an unscoped move would
    # print a flag some leaves do not take, so none is allowed); elsewhere the old flag keeps its error
    assert move.leaves, f"{move.old} is unscoped: list the leaves that accept {move.new}"
    failures = []
    for leaf, parser in _leaf_parsers().items():
        if leaf not in move.leaves:
            continue
        new_name, _, embedded = move.new.partition("=")
        new_action = _target_action(parser, leaf, new_name)
        old_tokens = [move.old, _placeholder(new_action)] if _takes_value(new_action) and not embedded else [move.old]
        argv = [*leaf, *_required_argv(parser), *old_tokens]
        printed = cli_routes.moved_flags_argv(argv)
        if printed is None:
            failures.append(f"{' '.join(leaf)}: {move.old} listed but the move did not fire")
            continue
        try:
            cli.build_parser().parse_args(printed)
        except SystemExit:
            failures.append(" ".join(printed))
    assert not failures, failures[:5]


def test_a_cycle_of_moves_stops_the_rewrite(monkeypatch):
    monkeypatch.setattr(cli_routes, "FLAG_MOVES", (cli_flags.FlagMove("--a", "--b"), cli_flags.FlagMove("--b", "--a")))
    # two moves, so two steps: --a -> --b -> --a, and the loop stops there
    assert cli_routes.moved_flags_argv(["eval", "check", "--a", "x"]) == ["eval", "check", "--a", "x"]


def test_the_flag_moves_form_no_cycle():
    # a move that lands on a spelling that moves again is followed; a cycle would never terminate
    graph = {}
    for move in cli_flags.FLAG_MOVES:
        graph.setdefault(move.old, set()).add(move.new.partition("=")[0])
    seen: set[str] = set()

    def visit(node: str, stack: tuple[str, ...]) -> None:
        assert node not in stack, " -> ".join((*stack, node))
        if node in seen:
            return
        for nxt in graph.get(node, ()):
            visit(nxt, (*stack, node))
        seen.add(node)

    for start in graph:
        visit(start, ())


def test_a_moved_flag_before_the_delimiter_moves_and_the_positional_after_it_stays():
    assert cli_routes.moved_flags_argv(["repo", "run", "--out", "d", "--", "--out"]) == [
        "repo", "run", "--out-dir", "d", "--", "--out"]


def test_old_and_new_spellings_parse_to_the_same_value():
    bench_new = cli.build_parser().parse_args(["benchmark", "run", "--library", "x", "--out-dir", "d"])
    assert bench_new.output_dir == "d"
    docs_new = cli.build_parser().parse_args(["docs", "check", "--out", "b.json"])
    assert docs_new.out_json == "b.json"
    arms_new = cli.build_parser().parse_args(
        ["arms", "run", "--product", "p", "--questions", "q", "--arm", "baseline", "--out", "a.json"])
    assert arms_new.out_json == "a.json"


@pytest.mark.parametrize(("old", "new"), [
    # `--max-tokens` was retrieval on four leaves and the output ceiling on ten (the tokens concept, F1b)
    (["answers", "generate", "--product", "p", "--max-tokens", "8"],
     ["answers", "generate", "--product", "p", "--retrieval-tokens", "8"]),
    (["benchmark", "preflight", "--library", "x", "--max-tokens", "8"],
     ["benchmark", "preflight", "--library", "x", "--retrieval-tokens", "8"]),
    (["content", "novelty", "atoms", "--max-tokens", "8"], ["content", "novelty", "atoms", "--max-output-tokens", "8"]),
    (["tools", "preference", "--max-tokens", "8"], ["tools", "preference", "--max-output-tokens", "8"]),
    (["content", "shorten", "--max-tokens", "8"], ["content", "shorten", "--max-output-tokens", "8"]),
    # a retired command and a moved flag in one argv: the printed line is the final command
    (["novelty", "routing", "--max-tokens", "9"], ["skill", "routing", "--max-output-tokens", "9"]),
    (["content", "shorten", "--budgets", "0.5"], ["content", "shorten", "--token-budgets", "0.5"]),
])
def test_an_old_token_spelling_tombstones_with_the_new_argv(old, new, capsys):
    text = _tombstone(old, capsys)
    assert " ".join(new) in text


@pytest.mark.parametrize(("argv", "dest", "value"), [
    (["answers", "generate", "--product", "p", "--questions", "q", "--retrieval-tokens", "8"], "max_tokens", 8),
    (["content", "novelty", "atoms", "--artifact", "skill:s", "--max-output-tokens", "8"],
     "max_tokens", 8),
    (["content", "shorten", "--artifact", "skill:s", "--atoms", "a.json", "--token-budgets", "0.5", "0.25"],
     "budgets", [0.5, 0.25]),
])
def test_the_token_spellings_parse_to_the_same_value(argv, dest, value):
    assert getattr(cli.build_parser().parse_args(argv), dest) == value


def _leaves_with(spelling: str) -> dict[tuple[str, ...], argparse.Action]:
    """Each leaf of the CLI tree (its argv path) that has ``spelling``, with the action behind it."""
    found: dict[tuple[str, ...], argparse.Action] = {}

    def walk(node: argparse.ArgumentParser, path: tuple[str, ...]) -> None:
        for action in node._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    walk(sub, (*path, name))
            elif spelling in action.option_strings:
                found[path] = action

    walk(cli.build_parser(), ())
    return found


@pytest.mark.parametrize("flag", [f for c in cli_flags.CONCEPTS if c.name == "tokens" for f in c.canonical])
def test_help_shows_the_registry_metavar_for_each_token_spelling(flag):
    # without a metavar argparse prints the dest, the old `MAX_TOKENS` / `BUDGETS`
    leaves = _leaves_with(flag.spelling)
    assert leaves
    assert {path: action.metavar for path, action in leaves.items()} == {
        path: flag.value.split()[0] for path in leaves}


_TOKEN_MOVES = [m for m in cli_flags.FLAG_MOVES if m.old in ("--max-tokens", "--budgets")]


@pytest.mark.parametrize("move", _TOKEN_MOVES, ids=lambda m: f"{m.old}->{m.new}")
def test_a_token_move_lists_exactly_the_leaves_that_have_the_new_spelling(move):
    # a leaf missing here fails with a bare `unrecognized arguments` instead of a `moved:` line
    assert sorted(move.leaves) == sorted(_leaves_with(move.new))


@pytest.mark.parametrize(("old", "new", "leaf"), [
    (m.old, m.new, leaf) for m in _TOKEN_MOVES for leaf in m.leaves])
def test_every_token_move_tombstones_on_each_of_its_leaves(old, new, leaf, capsys):
    text = _tombstone([*leaf, old, "8"], capsys)
    assert text.startswith("moved: dokimi ")
    assert " ".join([*leaf, new, "8"]) in text


@pytest.mark.parametrize("leaf", sorted(_leaves_with("--retrieval-tokens")))
@pytest.mark.parametrize("value", ["0", "-5"])
def test_every_retrieval_leaf_refuses_a_count_below_one(leaf, value):
    with pytest.raises(argparse.ArgumentTypeError):
        _leaves_with("--retrieval-tokens")[leaf].type(value)


@pytest.mark.parametrize("leaf", sorted(_leaves_with("--max-output-tokens")))
@pytest.mark.parametrize("value", ["0", "-5"])
def test_every_output_token_leaf_refuses_a_count_below_one(leaf, value):
    with pytest.raises(argparse.ArgumentTypeError):
        _leaves_with("--max-output-tokens")[leaf].type(value)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "-0.1", "1.5"])
def test_token_budgets_refuse_values_outside_the_unit_interval(value):
    for action in _leaves_with("--token-budgets").values():
        with pytest.raises(argparse.ArgumentTypeError):
            action.type(value)


@pytest.mark.parametrize("value", ["0", "1"])
def test_token_budget_endpoints_are_valid(value):
    for action in _leaves_with("--token-budgets").values():
        assert action.type(value) == float(value)


def test_add_refuses_a_spelling_the_concept_does_not_own():
    parser = argparse.ArgumentParser()
    cli_flags.add(parser, "output", "--out", default=None)
    with pytest.raises(ValueError, match="not a canonical spelling of `output`"):
        cli_flags.add(parser, "output", "--output")
    with pytest.raises(KeyError):
        cli_flags.add(parser, "no-such-concept", "--out")


def test_eval_check_j_prefix_is_json_only():
    # --jobs is --concurrency now, so --j has one match on eval check; no hidden alias keeps it for the old name
    assert cli.parse_args(["eval", "check", "src", "--j", "--schema-only"]).json is True


@pytest.mark.parametrize(("old", "new"), [
    (["repo", "validate", "src", "--fail-on-warning"], ["eval", "check", "--schema-only", "src", "--fail-on=warn"]),
    (["repo", "budget", "src", "--fail-on-warning"], ["repo", "budget", "src", "--fail-on=warn"]),
    (["repo", "inspect", "src", "--fail-on-error"], ["repo", "inspect", "src", "--fail-on=fail"]),
    (["eval", "triggers", "generate", "--catalog", "c", "--strict"],
     ["eval", "triggers", "generate", "--catalog", "c", "--fail-on=warn"]),
    # a retired command and a moved flag: the printed line is the final command
    (["catalog", "trigger-set", "--strict"], ["eval", "triggers", "generate", "--fail-on=warn"]),
])
def test_a_fail_on_spelling_tombstones_with_the_new_argv(old, new, capsys):
    # Test-narrowed: repo scan now accepts the deprecated spelling, which the compatibility test exercises.
    assert " ".join(new) in _tombstone(old, capsys)


@pytest.mark.parametrize(("guidance", "missing"), [
    ("[README](README.md)", None),
    ("[Guide](docs/missing.md)", "docs/missing.md"),
    ("Use `/absent/gone.yaml`.", "/absent/gone.yaml"),
])
def test_repo_scan_temporary_gate_spelling_keeps_the_exit_code(tmp_path, capsys, monkeypatch, guidance, missing):
    (tmp_path / "AGENTS.md").write_text(guidance + "\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    argv = ["repo", "scan", str(tmp_path), "--json"]
    for flag in ("--fail-on-fail", "--fail-on=fail"):
        monkeypatch.setattr(sys, "argv", ["dokimi", *argv, flag])
        with refusal() as outcome:
            cli.main()
        assert outcome.code == int(missing is not None)
        captured = capsys.readouterr()
        assert "repo_readiness.v1" in captured.out
        assert ("deprecated" in captured.err) == (flag == "--fail-on-fail")
        if missing is not None:
            assert f"{missing} does not exist" in captured.out


def test_retired_task_check_names_a_docker_free_schema_check(capsys):
    text = _tombstone(["repo", "tasks", "check", "my repo", "--out", "runs"], capsys)
    assert text.splitlines()[0] == "moved: dokimi eval check 'my repo' --out-dir runs"
    args = cli.parse_args(shlex.split(text.splitlines()[1].split(": ", 1)[1])[1:])
    assert args.schema_only and args.source == "my repo"


def test_retired_task_check_preserves_the_source_and_manifest_after_options(capsys):
    text = _tombstone(["repo", "tasks", "check", "--manifest-file", "custom.yaml", "--out", "runs",
                       "--", "-my-repo"], capsys)
    args = cli.parse_args(shlex.split(text.splitlines()[1].split(": ", 1)[1])[1:])
    assert args.schema_only and args.source == "-my-repo" and args.manifest_file == "custom.yaml"
    assert args.out == "repo-check"


def test_a_fail_on_spelling_with_a_stray_value_suggests_no_malformed_replacement(capsys):
    # the old flag took no value: the suggestion is the valid new flag, not --fail-on=warn=1
    text = _tombstone(["repo", "budget", "src", "--fail-on-warning=1"], capsys)
    assert "--fail-on=warn" in text and "warn=1" not in text


@pytest.mark.parametrize("argv", [
    ["docs", "check", "--spec", "s.yaml", "--strict"],  # a hard gate, not a finding level: --strict stays
    ["catalog", "check", "--strict"],
])
def test_strict_stays_on_the_leaves_that_gate_a_verdict(argv):
    assert cli_routes.moved_flags_argv(argv) is None


def test_each_fail_on_leaf_takes_only_the_level_it_gates_on():
    parser = cli.build_parser()
    assert parser.parse_args(["repo", "budget", "src", "--fail-on", "warn"]).fail_on == "warn"
    assert parser.parse_args(["repo", "scan", "src", "--fail-on", "fail"]).fail_on == "fail"
    for leaf in (("eval", "check"), ("repo", "inspect")):  # both levels, as memory lint and repo security take them
        for level in ("warn", "fail"):
            assert parser.parse_args([*leaf, "src", "--fail-on", level]).fail_on == level
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["repo", "scan", "src", "--fail-on", "warn"])
    assert exc.value.code == 2


@pytest.mark.parametrize(("old", "new"), [
    (["answers", "generate", "--product", "p", "--output", "a.json"],
     ["answers", "generate", "--product", "p", "--out", "a.json"]),
    (["eval", "score", "pointwise", "--product", "p", "--output=e.json"],
     ["eval", "score", "pointwise", "--product", "p", "--out=e.json"]),
    (["eval", "judge", "agreement", "--answers", "a.json", "--output", "cj.json"],
     ["eval", "judge", "agreement", "--answers", "a.json", "--out", "cj.json"]),
    (["report", "generate", "--product", "p", "--eval", "e.json", "--output", "r.md"],
     ["report", "generate", "--product", "p", "--eval", "e.json", "--out", "r.md"]),
    # `--view-format` is the render of the view file content novelty analyze writes into --out-dir
    (["content", "novelty", "analyze", "--artifact", "skill:s", "--view-format", "md"],
     ["content", "novelty", "analyze", "--artifact", "skill:s", "--format", "md"]),
])
def test_the_output_and_view_spellings_tombstone_with_the_new_argv(old, new, capsys):
    text = _tombstone(old, capsys)
    assert text.splitlines()[0] == "moved: dokimi " + " ".join(new)


def test_the_short_output_flag_stays_and_parses_as_out():
    parser = cli.build_parser()
    assert parser.parse_args(["eval", "import", "x.jsonl", "-o", "q.json"]).output == "q.json"
    assert parser.parse_args(["eval", "import", "x.jsonl", "--out", "q.json"]).output == "q.json"
    assert cli_routes.moved_flags_argv(["eval", "import", "x.jsonl", "-o", "q.json"]) is None


def test_view_format_is_not_moved_on_a_leaf_that_has_no_view_file():
    # on `arms run` the name is unknown: no tombstone that would name a `--format` the leaf does not take
    assert cli_routes.moved_flags_argv(["arms", "run", "--view-format", "md"]) is None


def test_the_format_of_the_view_parses_as_the_registry_spelling():
    args = cli.build_parser().parse_args(["content", "novelty", "analyze", "--artifact", "skill:s", "--format", "md"])
    assert args.view_format == "md"


# A bare model with a nested litellm route (no openai/ prefix) took the OpenAI default; the
# answer default is Anthropic now, so it is routed there. Decision pending (see the PR body).
_BARE_NESTED_XFAIL = pytest.mark.xfail(strict=True, reason="bare nested litellm route follows the Anthropic answer default")


@pytest.mark.parametrize("route", [pytest.param("deepseek/deepseek-chat", marks=_BARE_NESTED_XFAIL),
                                   pytest.param("groq/llama-3.3-70b-versatile", marks=_BARE_NESTED_XFAIL)])
def test_openai_migration_hint_preserves_nested_litellm_routes(route, capsys):
    from dokimi.llm import resolve_model

    leaf = ["answers", "generate", "--product", "p", "--questions", "q.json"]
    text = _tombstone([*leaf, "--provider", "openai", "--model", route], capsys)
    suggested = shlex.split(text.split("moved: ", 1)[1].strip())
    args = cli.parse_args(suggested[1:])
    assert args.provider == "openai"
    assert resolve_model(args.model, args.provider) == resolve_model(route, "openai") == route


@pytest.mark.parametrize("argv", [
    ["tasks", "run", "--harness", "codex", "--all"],
    ["explore", "run", "--all"],
    ["repo", "run", "repo", "--arm", "guidance:none", "--name", "example"],
])
def test_a_leaf_without_a_migrated_provider_has_no_model_hint(argv, capsys):
    text = _tombstone([*argv, "--provider", "anthropic", "--model", "sonnet"], capsys)
    assert "unrecognized arguments: --provider" in text
    assert "moved:" not in text


def test_migrated_answer_provider_hints_cover_the_model_reference_leaves():
    from dokimi.cli_model_ref import ProviderModelAction

    def model_ref_leaves(parser, path=()):
        model = parser._option_string_actions.get("--model")
        if isinstance(model, ProviderModelAction) and model.provider_dest == "provider":
            yield path
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    yield from model_ref_leaves(child, (*path, name))

    assert set(cli_flags.MODEL_MOVED_LEAVES) == set(model_ref_leaves(cli.build_parser()))


@pytest.mark.parametrize("next_option", ["--model", "--", "-h"])
def test_a_provider_without_a_value_does_not_absorb_the_next_option(next_option):
    argv = ["answers", "generate", "--provider", next_option, "gpt-4o"]
    assert cli_routes.moved_flags_argv(argv) is None
