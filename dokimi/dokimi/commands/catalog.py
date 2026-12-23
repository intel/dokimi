# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""catalog subcommand group: scan external skill/task catalogs before use.

Points at a local checkout the caller already produced (e.g.
``git clone https://github.com/uxlfoundation/skills`` or
``https://github.com/intel/skills``) -- nothing here
fetches anything over the network, except ``catalog check --online``
(``dokimi.external.online_checks``), which requests PyPI, npm and the
links of each skill. See ``dokimi.external.catalog``
for the manifest formats understood.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
from pathlib import Path

from dokimi.cli_model_ref import add_model_flag
from dokimi.cli_types import positive_usd
from dokimi.commands.catalog_rewrite import build_queries
from dokimi.commands.catalog_scan import (
    ROW_STATES, fail_on_reason, fails_on_finding, is_plain_markdown, listing_failed, listing_message, listing_tally, not_checked, row_ignore,
    ok_text, plain_note, print_skill_row, skill_row, skipped_note, unrestricted_and_risky,
)
from dokimi.exit_codes import EXIT_FAILURE
from dokimi.external.catalog_rates import RateTally, text_lines
from dokimi.files import InputError
from dokimi.llm import ANSWER_PROVIDERS, PROVIDER_ALIASES, is_litellm_route


def _print_strict_reasons(rows: list, strict: bool) -> None:
    """Print the ``strict:`` line of each row that --strict fails only for unrestricted Bash with a risky command."""
    from dokimi.commands import catalog_scan

    for row in rows if strict else []:
        reason = catalog_scan.strict_reason(row)
        if reason is not None:
            print(reason)


def _print_fail_on_reasons(rows: list, fail_on: frozenset[str]) -> None:
    """Print the ``fail-on-code:`` line of each row with a finding selected by --fail-on-code (#942)."""
    for row in rows:
        reason = fail_on_reason(row, fail_on)
        if reason is not None:
            print(reason)


def _scan_skills(args: argparse.Namespace, root: Path, report: dict, as_json: bool) -> tuple[bool, int]:
    """Review the skills under *root* into ``report``; (True when the scan must exit 1, skills declared)."""
    from dokimi.commands import catalog_scan
    from dokimi.external import read_skill_manifest
    from dokimi.external.validate import review_skills

    try:
        manifest = read_skill_manifest(root)
    except ValueError as exc:
        raise InputError(f"skills.yaml: {exc}") from exc
    pairs = catalog_scan.mark_nested(args, manifest, root)
    if args.per_skill:
        return catalog_scan.scan_per_skill(args, root, report, as_json, pairs)
    skills = [entry for entry, _ in pairs]
    reviews = review_skills(skills)  # every skill is reviewed: the cross-catalog checks need them all
    _upstream_findings(args, skills, reviews)
    online = _online_checks(args, skills, reviews, report)
    only = getattr(args, "only", None)  # `skill check SKILL` reports this one skill (#94 M3)
    if only is not None and only not in {entry.name for entry in skills}:
        raise InputError(f"no skill named {only!r} under {root}")
    counts = {"ok": 0, "warn": 0, "error": 0, "skipped": 0}
    plain = 0
    unchecked = 0
    failed = False
    ignore = row_ignore(args)
    rates = RateTally(root)
    fail_on = frozenset(args.fail_on or ())
    for (skill, nested_in), review in zip(pairs, reviews, strict=True):
        if only is not None and skill.name != only:
            continue
        row = skill_row(skill, review, nested_in, ignore=ignore)
        counts[row["state"]] += 1
        plain += is_plain_markdown(row)
        unchecked += not_checked(row)
        rates.add(row)
        report["skills"].append(row)
        # A load error, or a SKILL.md the OS will not read, always fails; a spec error, or unrestricted Bash with a risky command, only with --strict;
        # a finding selected by --fail-on-code (#942) fails whatever its level.
        unreadable = review is not None and any(f.code == "unreadable" for f in review.findings)
        load_failed = row["error"] is not None  # None for a skill_format exemption, decided before --ignore (skill_row)
        if load_failed or unreadable or fails_on_finding(row, fail_on) or (args.strict and (row["state"] == "error" or unrestricted_and_risky(row))):
            failed = True
    report["rates"] = rates.summary()
    if not as_json:
        shown = f"{sum(counts.values())} of {len(skills)}" if only is not None else f"{len(skills)}"
        print(
            f"# skills ({shown} declared under {root}; "
            f"{ok_text(counts['ok'], unchecked)}, {counts['warn']} warn, {counts['error']} error{plain_note(plain)}"
            f"{skipped_note(counts['skipped'])})"
        )
        for row in report["skills"]:
            print_skill_row(row)
        _print_strict_reasons(report["skills"], args.strict)
        _print_fail_on_reasons(report["skills"], frozenset(args.fail_on or ()))
        _print_online(online)
        for line in text_lines(report["rates"]):
            print(line)
        print()
    total = listing_tally(report["skills"])
    report["listing"] = {"chars": total.total()}
    failed = listing_failed(args, report, as_json, total) or failed  # before the granularity section: after the counts
    _granularity_section(skills, reviews, root, report, as_json)
    return failed, len(skills)


def _upstream_findings(args: argparse.Namespace, skills, reviews) -> None:
    """Add the ``--upstream`` / ``--upstream-manifest`` findings to the reviews; nothing is added without those flags."""
    if not (getattr(args, "upstream", None) or getattr(args, "upstream_manifest", None)):
        return
    from dokimi.external import upstream
    from dokimi.external.upstream_findings import add_upstream_findings

    index = upstream.build(getattr(args, "upstream", None) or (), getattr(args, "upstream_manifest", None) or ())
    add_upstream_findings(index, skills, reviews, ignore=frozenset(getattr(args, "ignore", None) or ()))


def _online_checks(args: argparse.Namespace, skills, reviews, report: dict) -> dict | None:
    """The ``--online`` network checks of the loaded skills, their summary into ``report``; None without the flag."""
    if not args.online:
        return None
    from dokimi.external.online_checks import add_online_findings

    online = add_online_findings([(e.skill, r) for e, r in zip(skills, reviews, strict=True)
                                  if e.loaded and r is not None])
    report["online"] = online
    return online


def _print_online(online: dict | None) -> None:
    """The one summary line of ``--online``, printed after the skill rows."""
    if online is not None:
        from dokimi.external.online_checks import format_summary

        print(format_summary(online))


def _granularity_section(skills, reviews, root: Path, report: dict, as_json: bool) -> None:
    """The free granularity hints (#424) over the skills a harness would offer: into ``report``, and printed unless JSON.

    Offered is ``listing.in_field`` (what the routing field lists), one copy per identical SKILL.md:
    one skill counted twice is not a merge candidate. The original is the copy nearest the root
    whether or not it is in the field, so an in-field copy stands in when the original is not.
    """
    from dokimi.external import granularity
    from dokimi.external.listing import in_field

    candidates = [
        (entry.skill, review) for entry, review in zip(skills, reviews, strict=True)
        if entry.loaded and entry.skill is not None and review is not None and in_field(review)
    ]
    candidates.sort(key=lambda pair: pair[1].duplicate_of is not None)  # an original before its copies
    offered, digests = [], set()
    for skill, review in candidates:
        if review.content_sha256 not in digests:
            digests.add(review.content_sha256)
            offered.append(skill)
    result = granularity.hints(offered, root=str(root))
    report["granularity"] = result.to_dict()
    if not as_json and skills:  # an empty root fails with its own message; no 0-skill section before it
        print("\n".join(granularity.format_text(result)))
        print()


def _task_row(task) -> dict:
    return {
        "name": task.name,
        "manifest_status": None if task.status is None else str(task.status),
        "track": task.track,
        "path": str(task.path) if task.path else None,
        "state": "ok" if task.loaded else "skipped" if task.skipped else "error",
        "reason": task.reason,
    }


def _scan_tasks(args: argparse.Namespace, root: Path, report: dict, as_json: bool) -> bool:
    """List the tasks under *root* into ``report``; True when the scan must exit 1."""
    from dokimi.external import read_task_manifest

    try:
        tasks = read_task_manifest(root, tasks_subdir=args.tasks_subdir)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    if not as_json:
        print(f"# tasks ({len(tasks)} declared under {root})")
    failed = False
    for task in tasks:
        row = _task_row(task)
        report["tasks"].append(row)
        failed = failed or row["state"] == "error"
        if not as_json:
            state = {"ok": "ok", "skipped": f"skipped: {task.reason}"}.get(
                row["state"], f"ERROR: {task.reason}"
            )
            print(f"{task.name}\t{task.status or '-'}\t{task.track or '-'}\t{state}")
    return failed


def _refuse_json_conflicts(args: argparse.Namespace) -> None:
    if not getattr(args, "json", False):
        return
    if args.format == "json":
        raise InputError("--json prints cli_output.v1 with the report under data; drop --format json")
    if args.jsonl:
        raise InputError("--jsonl writes one row per skill to a file, so --json would carry none; drop one of them")


def _refuse_unknown_codes(args: argparse.Namespace, codes: tuple) -> None:
    """Raise InputError when --ignore or --fail-on-code (#942) names a code that is not a finding code."""
    for flag, given in (("--ignore", args.ignore), ("--fail-on-code", args.fail_on)):
        unknown = sorted(set(given or ()) - set(codes))
        if unknown:
            raise InputError(f"{flag} {', '.join(unknown)}: not a finding code; the codes are {', '.join(codes)}")


# Codes only the whole-catalog scan reports, and the codes only --online reports: a gate on one the scan
# does not check would read "not checked" as a pass.
CROSS_CATALOG_CODES = ("description-near-duplicate", "duplicate", "mirror-drift", "name-conflict", "similar-skills-exist")
ONLINE_CODES = ("link-dead", "package-not-found")


def _refuse_unchecked_fail_on(args: argparse.Namespace) -> None:
    """Raise InputError when --fail-on-code names, and --ignore does not, a code this scan mode never reports."""
    given = set(args.fail_on or ()) - set(args.ignore or ())  # --ignore filters first: a code in both is not checked
    cross = sorted(given & set(CROSS_CATALOG_CODES))
    if cross and args.per_skill:
        raise InputError(f"--fail-on-code {', '.join(cross)}: --per-skill does not run the cross-catalog checks, "
                         "so the code is never reported; drop --per-skill")
    online = sorted(given & set(ONLINE_CODES))
    if online and not args.online:
        raise InputError(f"--fail-on-code {', '.join(online)}: only --online reports it; add --online")


def _check_scan_flags(args: argparse.Namespace) -> None:
    """Raise InputError on a flag combination the scan cannot honour; the per-skill flags need --per-skill."""
    from dokimi.external.validate import FINDING_CODES

    _refuse_unknown_codes(args, FINDING_CODES)
    if "frontmatter-parse" in (args.ignore or ()):
        # The skill did not load, so its state is error whatever is ignored: refuse rather than hide the cause.
        raise InputError("--ignore frontmatter-parse: a skill whose frontmatter is not valid YAML does not load, "
                         "and a load error always fails")
    if "not-a-skill-no-frontmatter" in (args.ignore or ()):
        raise InputError("--ignore not-a-skill-no-frontmatter: a SKILL.md with no frontmatter does not load, "
                         "and a load error always fails; a narrower --root leaves it out")
    if "unreadable" in (args.ignore or ()):
        # The whole-catalog exit reads the unfiltered findings, --per-skill the filtered rows: ignoring it splits them.
        raise InputError("--ignore unreadable: a SKILL.md the OS will not read always fails the scan, as a load error does")
    _refuse_json_conflicts(args)
    if args.jsonl and args.format == "json":
        raise InputError("--jsonl writes one row per skill to a file; drop --format json")
    if args.resume and not args.jsonl:
        raise InputError("--resume needs --jsonl: the rows it skips are read from that file")
    if (args.jsonl or args.jobs is not None) and not args.per_skill:
        raise InputError("--jsonl and --concurrency need --per-skill: cross-catalog checks need every skill loaded at once")
    if args.online and args.per_skill:
        # Each worker would open its own connections and cache, and --resume would keep rows that no network check made.
        raise InputError("--online checks the whole catalog at once and does not combine with --per-skill")
    if args.kind == "tasks" and (args.per_skill or args.skip_nested or args.jsonl or args.resume
                                 or args.jobs is not None or args.online or args.ignore or args.fail_on
                                 or args.listing_budget):
        # --fail-on-code (#942) reads skill findings, so like --ignore it has no meaning for tasks.
        raise InputError("--per-skill, --skip-nested, --ignore, --fail-on-code, --jsonl, --concurrency, --resume, --online and "
                         "--listing-budget apply to skills; drop them or use --kind skills|all")
    _refuse_unchecked_fail_on(args)
    _refuse_upstream_with(args)


def _refuse_upstream_with(args: argparse.Namespace) -> None:
    """``--upstream`` and ``--upstream-manifest`` check the skills of the whole catalog, in this process: not per-skill, not tasks."""
    if not (getattr(args, "upstream", None) or getattr(args, "upstream_manifest", None)):
        from dokimi.external.upstream_codes import UPSTREAM_FINDING_CODES

        upstream = sorted(set(args.fail_on or ()) & set(UPSTREAM_FINDING_CODES))
        if upstream:
            raise InputError(f"--fail-on-code {', '.join(upstream)}: only --upstream or --upstream-manifest reports it; "
                             "add one of them")
        return
    if args.per_skill:
        # The upstream index is built once here; --jobs workers would each need their own copy of it.
        raise InputError("--upstream and --upstream-manifest check the whole catalog at once and do not combine with --per-skill")
    if args.kind == "tasks":
        raise InputError("--upstream and --upstream-manifest apply to skills; drop them or use --kind skills|all")


def cmd_catalog_scan(args: argparse.Namespace) -> None:
    root = Path(args.root)
    if not root.is_dir():
        raise InputError(f"--root is not a directory: {root}")
    try:
        with os.scandir(root):  # a root that cannot be listed: Path.is_file() under it raises before Python 3.14
            pass
        os.stat(root / "skills.yaml")  # a root that cannot be searched: listable, but its children cannot be statted
    except FileNotFoundError:
        pass
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise InputError(f"cannot read --root {root}: {exc.strerror or exc}") from exc
        raise InputError(f"cannot read {exc.filename or root}: {exc.strerror or exc}") from exc  # e.g. a skills.yaml symlink loop
    _check_scan_flags(args)

    as_json = args.format == "json" or getattr(args, "json", False)
    report: dict = {"root": str(root), "skills": [], "tasks": []}
    any_failure = False
    declared = 0
    if args.kind in ("skills", "all"):
        any_failure, declared = _scan_skills(args, root, report, as_json)
    if args.kind in ("tasks", "all"):
        any_failure = _scan_tasks(args, root, report, as_json) or any_failure
    if args.kind in ("skills", "all") and not declared:
        # Nothing to scan is a wrong root or an empty checkout, so a skills scan fails on it. A
        # --kind all scan of a tasks-only catalog is a warning, which --strict makes a failure.
        if (root / "skills.yaml").is_file():
            print(f"skills.yaml under {root} has no skill that can be scanned", file=sys.stderr)
        else:
            print(f"no SKILL.md found under {root}", file=sys.stderr)
        if args.kind == "skills" or args.strict or not report["tasks"]:
            any_failure = True
    _finish_scan(args, report, as_json, any_failure)


def _finish_scan(args: argparse.Namespace, report: dict, as_json: bool, failed: bool) -> None:
    """Print the JSON report or the cli_output.v1 document, then exit 1 when the scan failed."""
    if getattr(args, "json", False):
        _emit_check(args, report, failed)
    elif as_json:
        print(json.dumps(report, indent=2))
    if failed:
        raise SystemExit(EXIT_FAILURE)


def _emit_check(args: argparse.Namespace, report: dict, failed: bool) -> None:
    """The cli_output.v1 document of `catalog check --json`: one subject per skill and per task, with its findings.

    A subject's verdict is ``fail`` when it alone fails the exit: a skill that does not load, or with
    --strict one in ``error`` or granting unrestricted Bash with a risky command, or any skill with a
    finding selected by --fail-on-code; else ``pass``.
    """
    from dokimi import cli_output

    subjects = []
    fail_on = frozenset(args.fail_on or ())
    for row in report["skills"]:
        file = f"{row['relpath']}/SKILL.md" if row.get("relpath") else row.get("path")
        bad = bool(row["error"]) or any(f["code"] == "unreadable" for f in row["findings"]) or (
            fails_on_finding(row, fail_on)) or (
            args.strict and (row["state"] == "error" or unrestricted_and_risky(row)))
        findings = [cli_output.finding(f["level"], f["code"], f["message"], file, f.get("line"),
                                      script=f.get("script"), path=f.get("path"), sparse=True) for f in row["findings"]]
        if row["error"]:
            findings.insert(0, cli_output.finding("error", "load-error", str(row["error"]), file))
        subjects.append({"subject": row["name"], "verdict": "fail" if bad else "pass", "findings": findings})
    for row in report["tasks"]:
        findings = [cli_output.finding("error", "task-load-error", str(row["reason"]), row["path"])] \
            if row["state"] == "error" else []
        subjects.append({"subject": f"task:{row['name']}", "verdict": "fail" if row["state"] == "error" else "pass",
                         "findings": findings})
    listing = report.get("listing") or {}
    if listing.get("over_budget") and "listing-over-budget" not in (args.ignore or ()):
        # The cap is on the whole listing, not on one skill: its own subject, so the warning and, with --strict, the
        # failure have a name (#966).
        message = listing_message(listing)
        subjects.append({"subject": "catalog:listing", "verdict": "fail" if args.strict or "listing-over-budget" in (args.fail_on or ()) else "pass",
                         "findings": [cli_output.finding("warn", "listing-over-budget", message, None)]})
    counts = {state: sum(r["state"] == state for r in report["skills"]) for state in ROW_STATES}
    reason = None
    if failed:
        n = sum(s["verdict"] == "fail" for s in subjects)
        gates = [flag for flag, on in (("--strict", args.strict), ("--fail-on-code", args.fail_on)) if on]
        reason = f"{n} subject(s) fail" + (f" under {' and '.join(gates)}" if gates else "") if n else "nothing to scan"
    cli_output.emit_leaf("catalog check", report, verdict="fail" if failed else "pass", reason=reason,
                         summary={"skills": counts, "tasks": len(report["tasks"])}, subjects=subjects)


def _write_trigger_set(args: argparse.Namespace, queries, catalog_root: Path) -> None:
    """Write the query set to ``--out`` in ``--format``, or exit 2 naming ``--out`` when it cannot be written."""
    import json

    from dokimi.artifacts import ArtifactValidationError
    from dokimi.external import trigger_set as ts

    try:
        if args.format == "questions":
            from dokimi.questions.artifact import save_questions_artifact

            save_questions_artifact(ts.to_questions(queries), args.out)
        else:
            # External tools' formats: no schema of ours to hold them to.
            payload = (ts.to_reach(queries, catalog_id=str(catalog_root)) if args.format == "reach"
                       else ts.to_skill_creator(queries, args.target))
            Path(args.out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", errors="replace")
    except ArtifactValidationError as exc:  # the path was writable; the payload failed the schema
        raise InputError(f"questions set rejected: {exc}") from exc
    except (OSError, ValueError) as exc:  # unwritable --out: a directory, a file as parent, no permission, empty path (pathlib ValueError)
        raise InputError(f"cannot write --out {args.out}: {exc}") from exc


def _discover_catalog_skills(catalog_root: Path) -> list:
    from dokimi.skills import discover_skills

    try:
        return discover_skills(catalog_root)
    except (OSError, ValueError, RecursionError) as exc:  # unreadable, non-UTF-8, bad frontmatter or nesting too deep
        raise InputError(f"--catalog {catalog_root}: {exc}") from exc


def _trigger_rewrite_model(model: str, provider: str, *, named: bool) -> tuple[str, str]:
    """Resolve external providers after input validation, without importing LiteLLM at parse time."""
    prefix, slash, name = model.partition("/")
    if not named and slash and is_litellm_route(prefix):
        if not name.strip():
            raise InputError(f"--model {prefix}/ has no model: pass --model {prefix}/<MODEL>")
        # LiteLLM needs its provider prefix on model names that already contain a slash.
        return (model if "/" in name else name), prefix
    return model, provider


def cmd_catalog_trigger_set(args: argparse.Namespace) -> None:
    import json

    from dokimi.external import trigger_set as ts

    catalog_root = Path(args.catalog)
    if not catalog_root.is_dir():
        raise InputError(f"--catalog is not a directory: {catalog_root}")
    catalog = _discover_catalog_skills(catalog_root)
    # Checked before any --rewrite call, so a bad invocation costs no LLM calls.
    if args.format == "skill-creator":
        if not args.target:
            raise InputError("--format skill-creator needs --target <skill>")
        if args.target not in {s.name for s in catalog}:
            raise InputError(f"--target {args.target!r} is not a skill in --catalog "
                             f"(have: {', '.join(sorted(s.name for s in catalog))})")
    sources = _question_sources(args.questions or [])
    sources += _trigger_set_sources(args.trigger_set or [], catalog)
    if not sources:
        raise InputError("give --questions PATH=LABEL or --trigger-set PATH[=TARGET]")
    # A --trigger-set file with no labels is valid only for --format questions; reach and
    # skill-creator drop unlabelled queries, so there it would write an empty set.
    specs = list(args.questions or []) + [
        None if args.format == "questions" else spec for spec in (args.trigger_set or [])]

    try:
        queries = build_queries(args, sources, catalog, specs, _trigger_rewrite_model)
    except (ts.TriggerSetInputError, InputError) as exc:
        raise InputError(str(exc)) from exc
    except ValueError as exc:
        # A --rewrite that returned nothing: a runtime failure, not a bad invocation.
        print(str(exc), file=sys.stderr)
        sys.exit(EXIT_FAILURE)
    summary = ts.lint_summary(queries)
    if summary["label_unresolved"]:
        print(f"warning: {summary['label_unresolved']} questions have an unresolved @field label; "
              "they are left unlabelled and dropped from --format reach/skill-creator", file=sys.stderr)
    if summary["unknown_expected"] or (
        args.fail_on == "warn" and (summary["names_skill"] or summary["exam_framing"] or summary["label_unresolved"])
    ):
        # Refuse before writing, so a pipeline that only checks for the file
        # cannot pick up a set with a mistyped label. A lint gate verdict: exit 1, as on main.
        print(json.dumps(summary, indent=2))
        sys.exit(EXIT_FAILURE)
    _write_trigger_set(args, queries, catalog_root)

    print(json.dumps(summary, indent=2))
    multi = sum(len(q.acceptable) > 1 for q in ts.labelled(queries))
    if args.format == "reach" and multi:
        print(f"note: {multi} queries list several acceptable skills; skill-reach credits only "
              "the first (the rest become neutral acceptable_skills), while the skill-catalog: "
              "arm credits any of them")
    n_out = len(queries) if args.format == "questions" else len(ts.labelled(queries))
    print(f"wrote {args.out} ({args.format}, {n_out} queries, catalog of {len(catalog)})")


def cmd_catalog_formats(args: argparse.Namespace) -> None:
    from dokimi.skills import formats

    root = Path(args.root)
    if not root.is_dir():
        raise InputError(f"--root is not a directory: {root}")
    try:
        packages = formats.detect_skill_packages(root)
    except OSError as exc:  # a directory that cannot be listed: the table would miss its packages
        raise InputError(f"--root: {exc}") from exc
    summary = formats.summarize(packages)
    if args.json:
        from dokimi import cli_output

        cli_output.emit_leaf("catalog formats", {"root": str(root), "summary": summary,
                                                 "packages": [p.to_dict(root) for p in packages]})
        return
    for p in packages:
        problems = "; ".join(p.problems) or "ok"
        print(f"{p.format}\t{p.name or '-'}\t{p.selected_by}\t{p.host or '-'}\t"
              f"{p.path.relative_to(root).as_posix()}\t{problems}")
    print()
    for fmt, row in summary.items():
        print(f"# {fmt}: {row['n']} ({row['loadable']} loadable as skills, "
              f"{row['with_problems']} with problems); selected by {row['selected_by']}")


def _question_sources(specs: list) -> list:
    """Each ``--questions PATH=LABEL`` as a (questions, rule) source."""
    from dokimi.files import read_json_input

    sources = []
    for spec in specs:
        path, _, rule = spec.rpartition("=")  # labels never contain '=', paths may
        if not path or not rule:
            raise InputError(f"--questions needs PATH=LABEL (a skill name, 'none' or '@field'): {spec}")
        data = read_json_input(path, flag="--questions")
        questions = data.get("questions", data) if isinstance(data, dict) else data
        if not isinstance(questions, list) or not all(isinstance(q, dict) for q in questions):
            raise InputError(f"{path}: expected a list of question objects")
        sources.append((questions, rule))
    return sources


def _trigger_set_sources(specs: list, catalog) -> list:
    """Each ``--trigger-set PATH[=TARGET]`` read back as a (questions, rule) source.

    The set is read into the canonical trigger model and handed on as questions
    labelled by their own ``expected_skill``, so it is linted (and rewritten) like
    any other source. TARGET names the skill a skill-creator set was written for.
    """
    from dokimi.external import trigger_set as ts
    from dokimi.files import read_json_input

    names = {s.name for s in catalog}
    out = []
    for spec in specs:
        path, target = spec, None
        if not Path(spec).exists() and "=" in spec:
            path, _, target = spec.rpartition("=")
        data = read_json_input(path, flag="--trigger-set")
        try:
            fmt, queries = ts.read_trigger_set(data, target=target)
        except ValueError as exc:
            raise InputError(f"{path}: {exc}") from exc
        if fmt == ts.FORMAT_SKILL_CREATOR:
            if target not in names:
                raise InputError(f"{spec}: skill-creator target {target!r} is not a skill in "
                                 f"--catalog (have: {', '.join(sorted(names))})")
            if len(names) > 1:
                print(f"note: {path}: skill-creator negatives are read as 'no skill loads'; in a "
                      f"catalog of {len(names)} a rival load counts as a false trigger", file=sys.stderr)
        elif target:
            raise InputError(f"{spec}: =TARGET applies to skill-creator sets only, this is {fmt}")
        print(f"read {path} as {fmt} ({len(queries)} queries)", file=sys.stderr)
        rows = ts.to_questions(queries)["questions"]
        for row, q in zip(rows, queries, strict=True):
            if q.reach:
                row[ts.REACH_FIELDS] = q.reach
        out.append((rows, "@expected_skill"))
    return out


# Flags that only one --kind reads: given with the other kind, they are refused, not ignored.
_KIND_FLAGS = {"product": ("registry", "intents", "domain"), "subject": ("subjects_root",)}


def _refuse_other_kind_flags(args: argparse.Namespace) -> None:
    for kind, dests in _KIND_FLAGS.items():
        if args.kind == kind:
            continue
        for dest in dests:
            if getattr(args, dest, None) is not None:
                raise InputError(f"--{dest.replace('_', '-')} is for --kind {kind}")


def cmd_catalog_list(args: argparse.Namespace) -> None:
    """`catalog list --kind product|subject` (#94 M3): the registry or the subject descriptors."""
    from dokimi.commands import library, subjects

    _refuse_other_kind_flags(args)
    if args.kind == "product":
        library.cmd_library_list(args)
    else:
        subjects.cmd_subjects_list(args)


def cmd_catalog_show(args: argparse.Namespace) -> None:
    """`catalog show NAME --kind product|subject` (#94 M3): one product key or one subject descriptor path."""
    from dokimi.commands import library, subjects

    _refuse_other_kind_flags(args)
    if args.kind == "product":
        library.cmd_library_show(args)
    else:
        args.subject = args.name
        subjects.cmd_subjects_show(args)


def register(sub, positive_int, eval_sub) -> None:
    """Add the `catalog` subcommand group, and `eval triggers generate` under `eval` (#94 M1)."""

    catalog_p = sub.add_parser(
        "catalog",
        help="Scan an external skill/task catalog (e.g. a local uxlfoundation/skills or intel/skills checkout)",
    )
    catalog_sub = catalog_p.add_subparsers(dest="catalog_cmd", required=True)

    from dokimi.commands import catalog_eval, library, subjects

    catalog_eval.register(catalog_sub)
    library.add_intents(catalog_sub)  # catalog intents (#94 M2)
    from dokimi.commands.routing_parser import add_catalog_routing

    add_catalog_routing(catalog_sub, positive_int)  # catalog routing: all-vs-all (#94 M3)
    from dokimi.commands.routing_compare import add_routing_compare

    add_routing_compare(catalog_sub)  # catalog routing-compare: two saved runs (#710)
    from dokimi.commands.repair_receipt import add_repair_receipt

    add_repair_receipt(catalog_sub)  # catalog repair-receipt: two saved scans (#960)

    from dokimi.commands import catalog_novelty

    catalog_novelty.register(catalog_sub, positive_int)  # catalog novelty: the corpus sweep

    from dokimi.commands import catalog_similar

    catalog_similar.register(catalog_sub, positive_int)  # catalog similar: candidate clusters (#424)

    kinds = ["product", "subject"]
    list_p = catalog_sub.add_parser(
        "list", help="List products (--kind product) or subject descriptors (--kind subject)"
    )
    list_p.add_argument("--kind", required=True, choices=kinds, help="What to list")
    list_p.set_defaults(func=cmd_catalog_list)
    show_p = catalog_sub.add_parser(
        "show", help="Show one product (--kind product) or one subject descriptor (--kind subject)"
    )
    show_p.add_argument("--kind", required=True, choices=kinds, help="What the name is")
    show_p.add_argument("name", help="Product key (e.g. onetbb), or a subject descriptor path with --kind subject")
    show_p.set_defaults(func=cmd_catalog_show)
    library.add_list_show_product(list_p, show_p)
    subjects.add_list_show_subject(list_p)

    from dokimi import cli_flags

    scan_p = catalog_sub.add_parser(
        "check", help="Report which skills/tasks under --root load cleanly",
        description="Check skills and tasks under --root [free].",
    )
    scan_p.add_argument("--root", required=True, help="Local checkout to scan")
    scan_p.add_argument(
        "--kind", choices=["skills", "tasks", "all"], default="all",
        help="Restrict the scan to skills, tasks, or both (default: all)",
    )
    scan_p.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 on a skill spec error (name not the directory name or not kebab-case, "
        "description over 1024 characters) as well as on a skill that does not load, and on a skill "
        "that grants unrestricted Bash and has a pipe-to-shell or permission-bypass-flag finding; with "
        "--kind all, also on a tasks-only root with no SKILL.md",
    )
    scan_p.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="text: one line per entry; json: one object with a row per skill and task (default: text)",
    )
    scan_p.add_argument(
        "--tasks-subdir", default="evaluation/harbor/tasks",
        help="Task directory relative to --root (default: evaluation/harbor/tasks, "
             "the uxlfoundation/skills convention)",
    )
    scan_p.add_argument(
        "--per-skill", action="store_true",
        help="Review each skill alone: the cross-catalog checks (duplicate, name-conflict, "
             "mirror-drift, description-near-duplicate, similar-skills-exist) do not fire between skills",
    )
    scan_p.add_argument(
        "--skip-nested", action="store_true",
        help="Leave out a SKILL.md nested inside another skill's directory (every row marks "
             "it with nested_in either way)",
    )
    scan_p.add_argument(
        "--ignore", action="append", default=None, metavar="CODE",
        help="Leave the findings with this code out of the scan: they are not printed, and they "
             "do not set the state or --strict's exit. Repeatable; an unknown code is a usage error",
    )
    cli_flags.add(
        scan_p, "upstream", "--upstream", action="append", default=None, metavar="CHECKOUT",
        help="Match each skill to a local git checkout of an upstream (see `catalog provenance`) and add the "
             "upstream-stale, license-dropped-from-upstream and risk-inherited-from-upstream findings. Repeatable; "
             "ties favor checkouts before manifests, then the first listed within each type. Offline. Not with --per-skill",
    )
    cli_flags.add(
        scan_p, "upstream", "--upstream-manifest", action="append", default=None, metavar="FILE",
        help="The same as --upstream, for a dokimi.upstream.v1 JSON manifest of one upstream. Repeatable. "
             "Ties favor checkouts before manifests, then the first listed within each type",
    )
    scan_p.add_argument(
        "--fail-on-code", dest="fail_on", action="append", default=None, metavar="CODE",
        help="Exit 1 when a finding with this code is left after --ignore, whatever its level. "
             "Repeatable; an unknown code is a usage error",
    )
    scan_p.add_argument(
        "--jsonl", metavar="PATH",
        help="--per-skill: write one JSON row per skill to PATH as each is reviewed, and print "
             "only the counts",
    )
    cli_flags.add(
        scan_p, "concurrency", "--concurrency", type=positive_int, default=None, dest="jobs", metavar="N",
        help="--per-skill: review this many skills in parallel worker processes (default 1)",
    )
    scan_p.add_argument(
        "--resume", action="store_true",
        help="With --jsonl: keep the rows already in PATH and review only the skills without one",
    )
    scan_p.add_argument(
        "--listing-budget", type=positive_int, default=None, metavar="CHARS",
        help="Warn with listing-over-budget when the skills the routing field lists (name, description and "
             "when_to_use) total more than CHARS characters; with --strict, exit 1. The total is in the "
             "report under listing",
    )
    scan_p.add_argument(
        "--online", action="store_true",
        help="Opt in to network checks of the skills: a pip/npm/npx package missing from PyPI or the "
             "npm registry, and an http(s) link that answers 404/410, or does not resolve while another "
             "probe got an answer, are warnings; targets not checked are counted in one summary line "
             "(off by default: no request is made without it; not with --per-skill)",
    )
    scan_p.add_argument("--json", action="store_true",
                        help="Print cli_output.v1 on stdout: the report under data, one subject per skill and task "
                             "with its findings; the exit code is unchanged")
    scan_p.set_defaults(func=cmd_catalog_scan, emits_cli_output=True, cli_kind="catalog check")

    fm_p = catalog_sub.add_parser(
        "formats",
        help="List the skill/rule packages under --root by ecosystem (Agent Skills, Cursor "
             "rules, Copilot instructions, Gemini extensions, Claude plugins)",
    )
    fm_p.add_argument("--root", required=True, help="Local checkout to scan")
    fm_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the packages under data)")
    fm_p.set_defaults(func=cmd_catalog_formats, emits_cli_output=True, cli_kind="catalog formats")

    triggers_sub = eval_sub.add_parser("triggers", help="Trigger sets: build them from question sets").add_subparsers(
        dest="eval_triggers_cmd", required=True)
    ts_p = triggers_sub.add_parser(
        "generate",
        help="Build a skill-selection query set (labels + leakage/framing lint) from question sets",
    )
    ts_p.add_argument("--catalog", required=True, help="Directory of the skills the agent will see")
    ts_p.add_argument(
        "--questions", action="append", metavar="PATH=LABEL",
        help="Question file and its label: a skill name, 'none' (no skill should load), or "
             "'@field.path' read per question (e.g. @metadata.skill_under_test). Repeatable.",
    )
    ts_p.add_argument(
        "--trigger-set", action="append", dest="trigger_set", metavar="PATH[=TARGET]",
        help="An existing trigger set to read back: a skill-reach QuerySet, a skill-creator / "
             "agentskills.io [{query, should_trigger}] set (=TARGET names its skill), or questions "
             "with expected_skill. Repeatable; combines with --questions.",
    )
    ts_p.add_argument("--format", choices=["reach", "skill-creator", "questions"], default="reach",
                      help="reach: google/skill-reach QuerySet; skill-creator: one target's "
                           "eval set; questions: a questions artifact for the skill-catalog: arm")
    ts_p.add_argument("--target", help="Target skill for --format skill-creator")
    ts_p.add_argument("--rewrite", action="store_true",
                      help="Rewrite each question into first-person user voice (model sees only the question)")
    ts_p.add_argument("--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                      help=("With --rewrite: refuse before the first call if the cost estimate exceeds the cap or has "
                            "no list price (USD, exit 3). A mid-run stop exits 1 and writes no set."))
    cli_flags.add(ts_p, "dry_run", "--dry-run", action="store_true", dest="dry_run",
                  help="With --rewrite: price the rewrite calls at list prices and print the estimate; call no "
                       "model, build no client, write nothing")
    add_model_flag(
        ts_p, "--model", dest="model", provider_dest="provider",
        providers=(*ANSWER_PROVIDERS, *PROVIDER_ALIASES), named_dest="rewrite_provider_named",
        default_model=None, default_provider="openai",
        help="Model for --rewrite (PROVIDER/MODEL or MODEL; default provider openai)",
    )
    cli_flags.add(ts_p, "fail_on", "--fail-on", choices=("warn",), default=None,
                  help="warn: exit 1 if any query names a skill, keeps exam framing, or has an unresolved @field label")
    ts_p.add_argument("--out", required=True, help="Output JSON path")
    ts_p.set_defaults(func=cmd_catalog_trigger_set)
    from dokimi.commands import eval_triggers_derive
    eval_triggers_derive.register(triggers_sub)

    from dokimi.commands import catalog_probe, catalog_provenance

    catalog_probe.register(catalog_sub, positive_int)
    catalog_provenance.register(catalog_sub)
