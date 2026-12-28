# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Import annotated visibility queries and their optional split manifest."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from dokimi import cli_output
from dokimi.artifacts import load_artifact, save_artifact, validate_artifact
from dokimi.atomic_write import write_text_atomic
from dokimi.exit_codes import EXIT_INCONCLUSIVE
from dokimi.files import InputError, refuse_device


_QUERY_FAMILIES = 'query-families.json'
HOLDOUT_INTENTS = 'holdout-intents.json'
SPLIT_MANIFEST = 'split-manifest.json'


def _prepare_import(args: argparse.Namespace, raw: bytes
                    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    from dokimi.visibility_queries import prepare_queries

    frozen = args.write_manifest is not None or args.reuse_manifest is not None
    if not frozen:
        if any(value is not None for value in (args.new_intents, args.market, args.lineage, args.fixed_weights)):
            raise ValueError('Split policy flags require --write-manifest or --reuse-manifest')
        plan, holdout = prepare_queries(raw, args.product, args.source, args.holdout_percent or 30,
                                        split_by_family=bool(args.split_by_family))
        return plan, holdout, None

    from dokimi.visibility_split import frozen_split

    prior = (load_artifact('visibility_split_manifest', args.reuse_manifest)
             if args.reuse_manifest is not None else None)
    return frozen_split(
        raw, args.product, args.source, holdout_percent=args.holdout_percent,
        split_by_family=args.split_by_family, market=args.market, lineage=args.lineage,
        prior=prior, new_intents=args.new_intents or 'quarantine', fixed_weights=args.fixed_weights)


def _write_query_import(args: argparse.Namespace, output: Path, plan: dict[str, Any],
                        holdout: dict[str, Any] | None, manifest: dict[str, Any] | None) -> dict[str, Any]:
    if output.exists():
        raise ValueError('--out-dir must be a new directory')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.visibility-import-', dir=output.parent) as tmp:
        staged = Path(tmp) / output.name
        staged.mkdir(mode=0o700)
        saved = save_artifact('visibility_query_families', plan, staged / _QUERY_FAMILIES)
        if holdout is not None:
            save_artifact('visibility_intents', holdout, staged / HOLDOUT_INTENTS)
        external = None
        if manifest is not None:
            validate_artifact('visibility_split_manifest', manifest)
            text = json.dumps(manifest, ensure_ascii=True, indent=2) + '\n'
            write_text_atomic(staged / SPLIT_MANIFEST, text, new_mode=0o600)
            if args.write_manifest is not None:
                external = _export_split_manifest(args.write_manifest, output, text)
        try:
            staged.rename(output)
        except OSError:
            if external is not None:
                external.unlink()
            raise
    return saved


def import_queries(args: argparse.Namespace) -> None:
    try:
        refuse_device(args.requests)
        plan, holdout, manifest = _prepare_import(args, args.requests.read_bytes())
        output = args.out_dir.resolve()
        saved = _write_query_import(args, output, plan, holdout, manifest)
    except (OSError, ValueError) as exc:
        raise InputError(str(exc)) from exc
    if args.json:
        summary = None
        if manifest is not None:
            summary = {'split': {
                'revision': manifest['revision'], 'reference_comparable': manifest['reference_comparable'],
                'weighted_comparable': manifest['weighted_comparable'], 'reference_available': holdout is not None,
            }}
        cli_output.emit_leaf(args.cli_kind, saved, summary=summary,
                             status='partial' if holdout is None else 'complete')
    else:
        count = len(holdout['intents']) if holdout is not None else 0
        print(f'Saved {len(plan["families"])} development families and {count} held-out intents to {output} '
              f'({plan["actual_holdout_percent"]:.1f}% held out, requested {plan["holdout_percent"]}%)')
        if manifest is not None and not manifest['weighted_comparable']:
            print('The revised split cannot be compared to the baseline at the original weights.')
    if holdout is None:
        raise SystemExit(EXIT_INCONCLUSIVE)


def _export_split_manifest(path: Path, output: Path, text: str) -> Path | None:
    target = path.resolve()
    if target == output / SPLIT_MANIFEST:
        return None
    if target.is_relative_to(output):
        raise ValueError('--write-manifest within --out-dir must name split-manifest.json')
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.visibility-manifest-', dir=target.parent) as tmp:
        staged = Path(tmp) / SPLIT_MANIFEST
        write_text_atomic(staged, text, new_mode=0o600)
        os.link(staged, target)  # atomic publication that refuses an existing baseline
    return target
