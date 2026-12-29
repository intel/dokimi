# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import csv
import json

import pytest

from dokimi.cli import build_parser
from dokimi.digest import json_hex
from dokimi.files import InputError
from dokimi.novelty.audit import calibration, read_labels, review_items, worksheet


def sample():
    atoms = {"bundle": {"measured_digest": "abc"},
             "atoms": [{"id": "a", "statement": "use 7", "answer": "use 7", "span_ids": ["s"]}],
             "spans": [{"id": "s", "text": "use 8"}]}
    probes = {"model": "hidden_model", "atoms_ref_digest": "abc", "runs": [
        {"atom_id": "a", "probe_kind": kind, "question": "how?", "arm": "hidden_arm",
         "response": response, "verdict": verdict}
        for kind, response, verdict in [
            ("direct", "=hidden()", "correct_complete"),
            ("reversal", "no", "wrong_other"),
            ("direct", "  ", "wrong_other"),
            ("direct", "truncated", "error"),
        ]
    ]}
    return atoms, probes


def test_review_round_trip(tmp_path, capsys):
    atoms, probes = sample()
    for name, obj in (("atoms", atoms), ("probes", probes)):
        (tmp_path / name).write_text(json.dumps(obj))

    def run(*options):
        args = build_parser().parse_args(["content", "novelty", "audit", "--atoms", str(tmp_path / "atoms"),
                                          "--probes", str(tmp_path / "probes"), *options])
        args.func(args)
        return json.loads(capsys.readouterr().out)

    paths = [tmp_path / "a.csv", tmp_path / "b.csv"]
    for idx, path in enumerate(paths):
        result = run("--out", str(path), "--seed", str(idx))
        assert result["exported"] == 2
        assert list(result["unmatched_anchors"].values()) == [["7"], ["7"]]
        text = path.read_text()
        assert "hidden_arm" not in text and "hidden_model" not in text
        assert "correct_complete" not in text and "'=hidden()" in text
        with path.open() as stream:
            header, *rows = csv.reader(stream)
        with path.open("w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            for row in rows:
                grade = "correct_complete" if "Refuse" in row[3] else "partially_correct"
                writer.writerow(row[:-2] + ["yes", grade])
    report = run("--json", "--reviews", *map(str, paths))
    assert report["schema_version"] == "cli_output.v1"
    assert report["kind"] == "content novelty audit"
    result = report["data"]
    assert result["support_unanimous"] == result["grade_unanimous"] == 2
    assert result["strict"]["false_fail_rate"] == result["strict"]["false_pass_rate"] == 1
    assert result["lenient"]["false_pass_rate"] is None
    assert result["lenient"]["false_fail_rate"] == 0.5
    paths[0].write_text(paths[0].read_text().replace("yes", "unclear"))
    assert run("--reviews", *map(str, paths))["support"] == {"disagreement": 2}
    paths[1].write_text(paths[1].read_text().replace("how?", "when?"))
    with pytest.raises(InputError, match="changed or foreign"):
        run("--reviews", *map(str, paths))
    with pytest.raises(InputError, match="distinct reviewer"):
        run("--reviews", str(paths[0]), str(paths[0]))


def test_audit_rejects_an_unreadable_field_before_export(tmp_path):
    atoms, probes = sample()
    limit = csv.field_size_limit()
    # The leading quote added for spreadsheets must fit too.
    atoms["spans"][0]["text"] = "=" + "x" * (limit - 1)
    items = review_items(atoms, probes)
    path = tmp_path / "sheet.csv"

    with pytest.raises(ValueError, match=rf"source exceeds the CSV field limit of {limit} characters"):
        worksheet(items, path, 0)
    assert not path.exists()


def test_audit_reports_an_overlong_review_field_as_invalid_input(tmp_path):
    atoms, probes = sample()
    atoms_path, probes_path = tmp_path / "atoms.json", tmp_path / "probes.json"
    atoms_path.write_text(json.dumps(atoms), encoding="utf-8")
    probes_path.write_text(json.dumps(probes), encoding="utf-8")
    long_review = tmp_path / "long.csv"
    long_review.write_text("source\n" + "x" * (csv.field_size_limit() + 1), encoding="utf-8")
    args = build_parser().parse_args([
        "content", "novelty", "audit", "--atoms", str(atoms_path), "--probes", str(probes_path),
        "--reviews", str(long_review), str(tmp_path / "other.csv"),
    ])

    with pytest.raises(InputError, match="novelty audit: field larger than field limit"):
        args.func(args)


def test_audit_rejects_empty_export_path(tmp_path):
    atoms, probes = sample()
    atoms_path, probes_path = tmp_path / "atoms.json", tmp_path / "probes.json"
    atoms_path.write_text(json.dumps(atoms), encoding="utf-8")
    probes_path.write_text(json.dumps(probes), encoding="utf-8")
    args = build_parser().parse_args([
        "content", "novelty", "audit", "--atoms", str(atoms_path), "--probes", str(probes_path), "--out", "",
    ])
    with pytest.raises(InputError, match="--out must name a file"):
        args.func(args)


@pytest.mark.parametrize(("key", "value"), [("atoms", None), ("spans", [None]), ("runs", None)])
def test_review_rejects_invalid_record_lists(key, value):
    atoms, probes = sample()
    document = probes if key == "runs" else atoms
    document[key] = value
    with pytest.raises(ValueError, match=f"{key} must be a list of objects"):
        review_items(atoms, probes)


@pytest.mark.parametrize("key", ["atoms", "spans"])
def test_review_rejects_duplicate_ids(key):
    atoms, probes = sample()
    duplicate = dict(atoms[key][0])
    atoms[key].append(duplicate)

    with pytest.raises(ValueError, match=rf"{key} has duplicate id '{duplicate['id']}'"):
        review_items(atoms, probes)


def test_review_rejects_invalid_bundle_and_row_fields():
    atoms, probes = sample()
    bundle = atoms.pop("bundle")
    atoms["bundle"] = None
    with pytest.raises(ValueError, match="bundle must be an object"):
        review_items(atoms, probes)
    atoms["bundle"] = bundle
    probes["runs"][0]["response"] = 3
    with pytest.raises(ValueError, match=r"runs\.response must be a string"):
        review_items(atoms, probes)


def test_audit_rejects_a_changed_answer_key_at_the_same_source_revision():
    atoms, probes = sample()
    probes["answer_key_sha256"] = json_hex(atoms["atoms"])
    assert len(review_items(atoms, probes)) == 2

    atoms["atoms"][0]["answer"] = "use 8"
    with pytest.raises(ValueError, match="different answer key"):
        review_items(atoms, probes)


def test_mismatched_source_and_invalid_sheets(tmp_path):
    atoms, probes = sample()
    items = review_items(atoms, probes)
    probes["atoms_ref_digest"] = "wrong"
    with pytest.raises(ValueError, match="digests"):
        review_items(atoms, probes)
    path = tmp_path / "sheet.csv"
    with pytest.raises(ValueError, match="unique"):
        worksheet(items * 2, path, 0)
    worksheet(items, path, 0)
    with pytest.raises(FileExistsError):
        worksheet(items, path, 0)
    with pytest.raises(ValueError, match="label"):
        read_labels(items, path)
    path.write_text("id,supported,grade\n")
    with pytest.raises(ValueError, match="IDs"):
        read_labels(items, path)
    with pytest.raises(ValueError, match="distinct"):
        calibration(items, [path])
