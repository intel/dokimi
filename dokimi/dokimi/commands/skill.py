# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""skill subcommand group: measure one skill (#94 M2, M3).

``skill novelty`` (analyze, atoms, probe, items) and ``skill shorten`` are the moved leaves;
``skill check SKILL`` is the catalog check scoped to one skill (#94 M3), and ``skill routing SKILL``
is the one-skill routing that ``novelty routing`` used to be (#94 M3).
"""

from __future__ import annotations

from dokimi.cli_model_ref import add_model_flag
from dokimi import cli_flags
import argparse


def register(sub, positive_int) -> None:
    """Add the `skill` subcommand group."""
    skill_p = sub.add_parser(
        "skill",
        help="Measure, shorten, or propose improvements to one skill",
    )
    skill_sub = skill_p.add_subparsers(dest="skill_cmd", required=True)
    register_skill(skill_sub, positive_int)
    register_check(skill_sub)
    from dokimi.commands.routing_parser import add_skill_routing, add_skill_sensitivity
    from dokimi.commands.skill_propose import register_propose

    add_skill_routing(skill_sub, positive_int)
    add_skill_sensitivity(skill_sub, positive_int)
    register_propose(skill_sub, positive_int)


def cmd_skill_check(args: argparse.Namespace) -> None:
    """`skill check SKILL --root ROOT`: the `catalog check` of ROOT, reporting SKILL only (#94 M3)."""
    from dokimi.commands.catalog import cmd_catalog_scan

    cmd_catalog_scan(argparse.Namespace(
        root=args.root, kind="skills", strict=args.strict, format=args.format,
        tasks_subdir="evaluation/harbor/tasks", per_skill=False, skip_nested=False,
        jsonl=None, jobs=None, resume=False, online=False, ignore=None, fail_on=None, only=args.skill))


def register_check(skill_sub) -> None:
    """Add `skill check SKILL`: the same checks as `catalog check`, for one skill."""
    check_p = skill_sub.add_parser(
        "check", help="Check one skill under --root: the catalog check's findings for it (same rules)"
    )
    check_p.add_argument("skill", help="The skill's name in the catalog: its skills.yaml name (its directory if the manifest "
                              "omits it), or with no skills.yaml its SKILL.md frontmatter name. "
                              "A skill that fails to load may be named differently")
    check_p.add_argument("--root", required=True, help="Local checkout the skill is under")
    check_p.add_argument("--strict", action="store_true",
                         help="Exit 1 on a spec error of the skill as well as on one that does not load, "
                              "and on a skill that grants unrestricted Bash and has a pipe-to-shell or "
                              "permission-bypass-flag finding")
    check_p.add_argument("--format", choices=["text", "json"], default="text",
                         help="text: one line for the skill; json: the catalog check's row for it")
    check_p.set_defaults(func=cmd_skill_check)


def register_skill(skill_sub, positive_int) -> None:
    """Add `skill novelty` (analyze, atoms, probe, ground, items, view) and `skill shorten` (#94 M2)."""
    from dokimi.commands.novelty_flags import (
        add_bundle_args,
        add_cache_dir_arg,
        add_common_args,
        add_extractor_arg,
        add_model_args,
    )
    from dokimi.commands.novelty import (
        cmd_novelty_analyze,
        cmd_novelty_atoms,
        cmd_novelty_items,
        cmd_novelty_probe,
        cmd_novelty_shorten,
        cmd_novelty_view,
    )
    from dokimi.commands.novelty_retest import cmd_novelty_retest
    from dokimi.commands.novelty_run import add_spend_cap, stops_at_cap
    from dokimi.defaults import DEFAULT_JUDGE_MODEL, DEFAULT_JUDGE_PROVIDER
    from dokimi.llm import ANSWER_PROVIDERS as PROVIDERS
    from dokimi.novelty.tiers import TIERS

    novelty_p = skill_sub.add_parser(
        "novelty",
        help="Content novelty of one skill: what it adds to a model",
    )
    novelty_sub = novelty_p.add_subparsers(dest="skill_novelty_cmd", required=True)

    analyze_p = novelty_sub.add_parser(
        "analyze", help="Full pipeline: atoms → probes → categories → attribution → shortening"
    )
    add_common_args(analyze_p, positive_int)
    add_model_args(analyze_p, positive_int)
    add_cache_dir_arg(analyze_p, reruns_pay_for="every model call except memoized retention adjudications")
    analyze_p.add_argument("--out-dir", default=None, dest="out_dir",
                           help="Directory for novelty.json and the view (default: results/novelty/<artifact>)")
    cli_flags.add(analyze_p, "output", "--out", default=None, dest="out_json",
                  help="novelty.v1 JSON path (default: novelty.json in --out-dir)")
    cli_flags.add(analyze_p, "output", "--format", default="html", choices=["html", "md"],
                  dest="view_format", help="Rendered view format: html or md (default: html)")
    analyze_p.add_argument("--json", action="store_true",
                           help="Print cli_output.v1 on stdout (the novelty result under data; the estimate under "
                                "--dry-run); the summary goes to stderr")
    analyze_p.add_argument("--no-classify", action="store_true", dest="no_classify",
                           help="Skip the judged content categories (cheaper; the artifact "
                                "records the skip as a warning)")
    analyze_p.add_argument("--no-shorten", action="store_true", dest="no_shorten",
                           help="Skip the shortening candidates")
    analyze_p.add_argument("--no-confirm-carriers", action="store_true",
                           dest="no_confirm_carriers",
                           help="Skip checking each atom against the span cited for it; the "
                                "span views then report the extractor's citation as given "
                                "(0.19 of atoms in the study were not recoverable from it)")
    analyze_p.add_argument("--no-verify", action="store_true", dest="no_verify",
                           help="Skip the per-atom faithfulness check")
    analyze_p.add_argument("--tier", default=None, choices=sorted(TIERS),
                           help="Named cost tier. The measurement is probe-budget bound "
                                "(~4 model calls per paired probe), so a tier is mostly a "
                                "statement about atoms and probe kinds: triage ~100 calls, "
                                "study ~1000 on the same 1,700-word skill. Every tier records "
                                "the claims it forfeits into run_config and the artifact's "
                                "warnings. An explicit flag always wins over the tier")
    cli_flags.add(analyze_p, "dry_run", "--dry-run", action="store_true", dest="estimate_only",
                           help="Print the projected model-call bill and exit without "
                                "spending anything")
    add_bundle_args(analyze_p, positive_int)
    analyze_p.set_defaults(func=stops_at_cap(cmd_novelty_analyze), emits_cli_output=True,
                           cli_kind="skill novelty analyze")

    atoms_p = novelty_sub.add_parser("atoms", help="Extract knowledge atoms and spans only")
    add_common_args(atoms_p, positive_int)
    # The extractor writes the answer key; `analyze` gives that role to the judge, so the
    # two paths default to the same model and a saved atom set matches an analyze run.
    add_model_flag(
        atoms_p, "--model", dest="model", provider_dest="provider",
        providers=PROVIDERS, default_model=DEFAULT_JUDGE_MODEL, default_provider=DEFAULT_JUDGE_PROVIDER,
        help="Extractor model when --extract-model is not given "
                              f"(default: {DEFAULT_JUDGE_MODEL}, the default judge)",
    )
    add_extractor_arg(atoms_p, "Extractor model override (a bare model uses the --model provider)")
    cli_flags.add(atoms_p, "tokens", "--max-output-tokens", metavar="N", type=positive_int, default=None, dest="max_tokens",
                  help="Output-token ceiling per extraction call; raise it for reasoning models")
    atoms_p.add_argument("--no-verify", action="store_true", dest="no_verify",
                         help="Skip the per-atom faithfulness check")
    atoms_p.add_argument("--out", default=None, help="atoms.json output path")
    add_spend_cap(atoms_p)
    add_bundle_args(atoms_p, positive_int)
    atoms_p.set_defaults(func=stops_at_cap(cmd_novelty_atoms))

    probe_p = novelty_sub.add_parser("probe", help="Run paired probes against a saved atom set")
    add_common_args(probe_p, positive_int)
    add_model_args(probe_p, positive_int)
    probe_p.add_argument("--atoms", required=True, help="atoms.json from `skill novelty atoms`")
    probe_p.add_argument("--out", default=None, help="probes.json output path")
    probe_p.set_defaults(func=stops_at_cap(cmd_novelty_probe))

    ground_p = novelty_sub.add_parser(
        "ground", help="Add identifier vetoes from a tool's --help or a C API to an atoms file"
    )
    ground_p.add_argument("--atoms", required=True, help="atoms.json from `skill novelty atoms`")
    ground_p.add_argument("--tool", action="append", default=None,
                          help="Command whose --help lists the valid options, e.g. "
                               "'perf report'. Repeatable; an atom gets the check of each "
                               "tool it names")
    ground_p.add_argument("--tool-version", default=None, dest="tool_version",
                          help="Version recorded with the help snapshot")
    ground_p.add_argument("--header", action="append", default=None, metavar="PATH",
                          help="C header whose API names are known (glob ok; a directory it cannot "
                               "list is an error). Repeatable; needs --prefix")
    ground_p.add_argument("--shared-lib", action="append", default=None, dest="shared_lib", metavar="PATH",
                          help="Shared library whose exported symbols (nm -D) are known. "
                               "Repeatable; needs --prefix")
    ground_p.add_argument("--prefix", action="append", default=None, metavar="PREFIX",
                          help="C identifier prefix ending in '_' (e.g. cblas_) that scopes "
                               "--header and --shared-lib: only names with it are checked. Repeatable")
    ground_p.add_argument("--out", default=None, help="Default: rewrite --atoms in place")
    from dokimi.commands.novelty_ground import cmd_novelty_ground

    ground_p.set_defaults(func=cmd_novelty_ground)

    items_p = novelty_sub.add_parser(
        "items", help="Item analysis across saved probe runs: which atoms separate the models"
    )
    items_p.add_argument("--probes", nargs="+", required=True,
                         help="probes.json files from `skill novelty probe`, one per model. "
                              "Point-biserial discrimination needs at least three, since the "
                              "models are the respondents")
    items_p.add_argument("--arm", default="full",
                         help="Arm to score discrimination and check probe-kind agreement in "
                              "(default: the artifact arm)")
    items_p.add_argument("--out", default=None, help="Item-analysis JSON output path")
    items_p.set_defaults(func=cmd_novelty_items)

    # Was `novelty view` (#94 M3 tail): re-render the saved artifact; no model calls.
    view_p = novelty_sub.add_parser("view", help="Re-render the annotated artifact view")
    view_p.add_argument("--novelty", required=True, help="novelty.json from `skill novelty analyze`")
    view_p.add_argument("--atoms", required=True,
                        help="atoms.json from `skill novelty atoms`, or the <out stem>.atoms.json "
                             "`skill novelty analyze` writes beside novelty.json (the one to pass "
                             "with --atom-verdicts)")
    view_p.add_argument("--atom-verdicts", default=None, dest="atom_verdicts", metavar="FILE",
                        help="<out stem>.atom_verdicts.json written beside novelty.json by `skill "
                             "novelty analyze`: colours spans by the measured outcome and category "
                             "of each atom. Refused when it is another analysis's or names atoms "
                             "--atoms does not hold")
    view_p.add_argument("--atom-labels", default=None, dest="atom_labels", metavar="FILE",
                        help="Your labels per atom, JSON lines or CSV (.csv) with skill, atom_id "
                             "and label columns; joined to --atom-verdicts, prints the known and new "
                             "shares per label. Nothing is written back")
    view_p.add_argument("--format", default="html", choices=["html", "md"],
                        help="Rendered view format: html or md")
    view_p.add_argument("--out", default=None, help="View output path")
    view_p.set_defaults(func=cmd_novelty_view)

    # Noise floor from two runs of the same items (no model calls): see docs/skill-novelty.md.
    retest_p = novelty_sub.add_parser(
        "retest", help="Noise floor from two analyze runs of the same items (no model calls)")
    retest_p.add_argument("--baseline", required=True,
                          help="The baseline: a directory of `skill novelty analyze` output, or one "
                               "file, read whatever its name. In a directory only files named "
                               "novelty.json are read (not an --out-json under another name)")
    retest_p.add_argument("--retest", required=True,
                          help="The retest: same items, another --seed, a fresh --cache-dir, and no "
                               "DOKIMI_RESPONSE_CACHE replay (a replayed call warns)")
    retest_p.add_argument("--scoring", default="lenient", choices=["lenient", "strict"],
                          help="Outcome scoring: lenient or strict (default: lenient)")
    retest_p.add_argument("--out-dir", default=None, dest="out_dir",
                          help="Write retest.json and retest.md here")
    retest_p.set_defaults(func=cmd_novelty_retest)

    shorten_p = skill_sub.add_parser(
        "shorten", help="Score shortening candidates on tokens/knowledge/value/protection/routing"
    )
    add_common_args(shorten_p, positive_int)
    add_cache_dir_arg(shorten_p, reruns_pay_for="retention adjudications missing from the memo")
    shorten_p.add_argument("--atoms", required=True, help="atoms.json from `skill novelty atoms`")
    # Same model as the retention oracle inside `analyze` (its extractor, i.e. the judge):
    # adjudications are cached per model, and a different one would score other verdicts.
    add_model_flag(
        shorten_p, "--model", dest="model", provider_dest="provider",
        providers=PROVIDERS, default_model=DEFAULT_JUDGE_MODEL, default_provider=DEFAULT_JUDGE_PROVIDER,
        help="Retention adjudicator model "
                                f"(default: {DEFAULT_JUDGE_MODEL}, the default judge)",
    )
    add_extractor_arg(shorten_p, "Retention adjudicator override (a bare model uses the --model provider)")
    cli_flags.add(shorten_p, "tokens", "--max-output-tokens", metavar="N", type=positive_int, default=None, dest="max_tokens",
                  help="Output-token ceiling per shortening adjudication; raise it for reasoning models")
    shorten_p.add_argument("--lexical-only", action="store_true", dest="lexical_only",
                           help="Run the retention oracle without an LLM adjudicator. Cheap and "
                                "reproducible, but blind to contradictions")
    shorten_p.add_argument("--allow-unsafe", action="store_true", dest="allow_unsafe",
                           help="Allow a best-candidate pick that drops protected spans")
    shorten_p.add_argument("--out", default=None, help="Write the chosen candidate here")
    add_spend_cap(shorten_p)
    shorten_p.set_defaults(func=stops_at_cap(cmd_novelty_shorten))
