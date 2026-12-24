# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check a reviewed revision, repeat a development pilot and compare the results."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from dokimi.artifacts import load_artifact
from dokimi.cli import parse_args
from dokimi.cli_types import positive_usd
from dokimi.console import tolerate_console_encoding
from dokimi.digest import key_bytes
from dokimi.eval.arms_run import ArmsRunConfig
from dokimi.files import InputError
from dokimi.skills.loader import load_skill
from scripts import compare_skill_pilots as compare


def _run(*argv: str) -> None:
    command = parse_args(list(argv))
    command.func(command)


def _verify_snapshot(pilot: compare.Pilot, original: object) -> None:
    """Match the arms plan's suite fingerprint, including prompt style and question order."""
    plan = load_artifact("plan", pilot.path / "arms/plan.v1.json")
    if not isinstance(original, str) or not plan.get("run_id") or plan["run_id"] != pilot.run.meta.get("run_id"):
        raise InputError("The earlier pilot needs its matching answer plan and question metadata.")
    # arms_plan hashes the original path label and the file bytes via scorecard._digest_values.
    # Treat that label strictly as data so a copied pilot can never direct us to another file.
    label = hashlib.sha256(key_bytes(original)).digest()
    contents = hashlib.sha256((pilot.path / "questions.json").read_bytes()).digest()
    fingerprint = "sha256:" + hashlib.sha256(label + b"f" + contents).hexdigest()
    if [suite["hash"] for suite in plan["suites"]] != [fingerprint]:
        raise InputError("Question snapshot differs from the answer plan. Restore the original questions.json.")


def _retest(args: argparse.Namespace) -> None:
    older = compare._load(args.pilot)
    meta = older.run.meta
    reference = meta.get("reference_scoring")
    if not isinstance(reference, dict) or not reference.get("questions_sha256"):
        raise InputError("Choose a reference-scored pilot with a verified question snapshot.")
    _verify_snapshot(older, reference.get("questions"))
    bundle = args.skill.resolve()
    name = load_skill(bundle).name
    if older.candidate != f"skill:{name}":
        raise InputError("The revision must have the same skill name as the earlier pilot.")
    # Require explicit routes even when the user imports a pilot from another machine.
    for flag, prefix in (("model", ""), ("judge", "judge_")):
        route = (meta.get(prefix + "provider"), meta.get(prefix + "model"))
        if tuple(getattr(args, flag).split("/", 1)) != route:
            raise InputError(f"--{flag} must match the earlier pilot.")
    config = meta.get("run_config")
    limit = config.get("max_tokens") if isinstance(config, dict) else None
    if type(limit) is not int or limit <= 0:
        raise InputError("Cannot repeat the pilot without its positive answer token limit.")
    # skill pilot sets only the token limit; every other recorded setting is the arms run default.
    fresh = ArmsRunConfig(product=name, max_tokens=limit)
    if config != {key: getattr(fresh, key) for key in
                  ("max_tokens", "max_iterations", "grounded_from_topics", "temperature", "seed")}:
        raise InputError("The earlier pilot's run_config differs from what skill pilot records.")
    questions = str(args.pilot / "questions.json")
    _run("skill", "check", name, "--root", str(bundle), "--strict")
    _run("eval", "leak", str(bundle), questions)
    options = ["--max-usd", str(args.max_usd)] if args.max_usd is not None else []
    if args.execute:
        options.append("--execute")
    _run("skill", "pilot", "--skill", str(bundle), "--questions", questions, "--model", args.model,
         "--judge", args.judge, "--max-output-tokens", str(limit), "--out-dir", str(args.out_dir), *options)
    if args.execute:
        print(compare._report(older, compare._load(args.out_dir)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--pilot", type=Path, required=True, help="Earlier development pilot directory")
    parser.add_argument("--skill", type=Path, required=True, help="Reviewed revision bundle")
    parser.add_argument("--model", required=True, help="Earlier answer route PROVIDER/MODEL")
    parser.add_argument("--judge", required=True, help="Earlier judge route PROVIDER/MODEL")
    parser.add_argument("--out-dir", required=True, type=Path, help="Fresh pilot directory")
    parser.add_argument("--execute", action="store_true", help="Run the paid pilot and print the comparison")
    parser.add_argument("--max-usd", type=positive_usd, help="Limit on the preflight estimate")
    args = parser.parse_args(argv)
    if args.execute and args.max_usd is None:
        parser.error("--execute requires --max-usd")
    tolerate_console_encoding()
    try:
        _retest(args)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
