# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`runs export | import` (#94 §2.3, R3): a run directory moves between machines as one bundle,
and import checks it before it writes anything (docs/runs.md, "Moving a run")."""

from __future__ import annotations

import dataclasses
import gzip
import io
import json
import os
import sys
import tarfile
import threading
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.artifacts import save_artifact
from dokimi.runs import baseline, bundle
from dokimi.runs.rundir import open_run
from dokimi.runs.scan import RunsRoot, scan
from dokimi.utils import InputError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "artifacts"
RUN = "20261123T101500Z-1a2b3c4d"
OTHER = "20261124T101500Z-0000000b"


def _fixture(version: str) -> dict:
    return json.loads((FIXTURES / f"{version}.json").read_text(encoding="utf-8"))


def _make_run(results: Path, monkeypatch, run_id: str = RUN, name: str | None = "nightly-7",
              plan: bool = True) -> Path:
    """A run directory as docs/run-directories.md lays it out: run.json, plan, result, arms."""
    monkeypatch.setenv("DOKIMI_RUN_ID", run_id)
    with open_run(results, name=name) as run:
        if plan:
            planned = run.write_plan(_fixture("plan.v1"))
            for cell in planned["cells"]:
                run.record_cell(cell["cell_id"], "pass")
        save_artifact("arms", _fixture("arms.v1"), run.artifact_path("arms"))
    monkeypatch.delenv("DOKIMI_RUN_ID")
    return run.path


@pytest.fixture
def src(tmp_path, monkeypatch):
    """A runs root with the run ``RUN`` in ``nightly-7/``; DOKIMI_RUNS_DIR names it."""
    results = tmp_path / "src"
    _make_run(results, monkeypatch)
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(results))
    return results


@pytest.fixture
def dst(tmp_path):
    """A fresh working directory, as on a new CI runner: no ``results/`` yet."""
    work = tmp_path / "dst"
    work.mkdir()
    return work


def _run(monkeypatch, capsysbinary, *argv: str) -> tuple[int, bytes, str]:
    monkeypatch.setattr("sys.argv", ["dokimi", "runs", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    captured = capsysbinary.readouterr()
    return code, captured.out, captured.err.decode("utf-8")


def _export(monkeypatch, capsysbinary, tmp_path, target: str = RUN) -> Path:
    code, out, err = _run(monkeypatch, capsysbinary, "export", target)
    assert code == 0, err
    path = tmp_path / "bundle.tgz"
    path.write_bytes(out)
    return path


def _import(monkeypatch, capsysbinary, dst: Path, path: Path, *flags: str) -> tuple[int, bytes, str]:
    monkeypatch.delenv("DOKIMI_RUNS_DIR", raising=False)
    monkeypatch.chdir(dst)
    return _run(monkeypatch, capsysbinary, "import", str(path), *flags)


def _tree(directory: Path) -> dict[str, bytes]:
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


Member = tuple[str, bytes, bytes]  # name, data, tar type


def _tar(members: list[Member], links: dict[str, str] | None = None) -> bytes:
    """A gzipped tar of ``members`` as given, with no check: what a hostile bundle can hold."""
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as zipped, \
            tarfile.open(fileobj=zipped, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.linkname = (links or {}).get(name, "")
            info.size = len(data) if kind == tarfile.REGTYPE else 0
            tar.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
    return out.getvalue()


def _rebuilt(found: bundle.Bundle, files: dict[str, bytes], extra: list[Member] = ()) -> bytes:
    """A bundle of ``files`` whose bundle.json lists them with their own hashes: one re-signed
    after an edit, so only the checks past the hashes can catch it."""
    listing = bundle.manifest(dataclasses.replace(found, files=files))
    members = [(bundle.MANIFEST, json.dumps(listing).encode(), tarfile.REGTYPE)]
    members += [(bundle.PREFIX + path, data, tarfile.REGTYPE) for path, data in sorted(files.items())]
    return _tar(members + list(extra))


def test_a_run_round_trips_and_its_bundle_is_the_same_bytes_again(src, dst, tmp_path, monkeypatch,
                                                                   capsysbinary):
    # docs/runs.md "Moving a run": export, import on a runner with no results/, --as names it; one run, one bundle
    path = _export(monkeypatch, capsysbinary, tmp_path)

    code, out, err = _import(monkeypatch, capsysbinary, dst, path, "--as", "main")

    assert code == 0, err
    lines = out.decode().splitlines()
    assert lines[0].startswith(f"imported run {RUN} into results/nightly-7/: 4 files, ")
    assert lines[1] == f"saved baseline main -> {RUN}; before: none"
    assert _tree(dst / "results" / "nightly-7") == _tree(src / "nightly-7")
    assert (dst / "results" / ".baselines" / "main").read_text(encoding="utf-8") == RUN + "\n"
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(dst / "results"))
    assert _run(monkeypatch, capsysbinary, "export", "baseline:main")[1] == path.read_bytes()


def test_export_prints_the_address_on_stderr_and_keeps_stdout_for_the_bundle(src, monkeypatch, capsysbinary):
    code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)

    found = bundle.collect(src, RUN).bundle
    assert code == 0
    assert out[:2] == b"\x1f\x8b"  # gzip
    assert err == (f"exported run {RUN} from nightly-7/: 4 files, {found.size_bytes:,} bytes; plan "
                   f"{found.plan_digest}, result sha256:{found.result_sha256}\n")
    assert found.plan_digest == json.loads((src / "nightly-7" / "result.v1.json").read_text())["plan_digest"]


def test_export_names_the_artifacts_of_the_run_it_leaves_out(src, monkeypatch, capsysbinary):
    # docs/runs.md: an artifact with the run_id that run.json does not list is not moved, and is named
    monkeypatch.setenv("DOKIMI_RUN_ID", RUN)
    save_artifact("eval", _fixture("eval.v1"), src / "loose" / "eval.json")
    monkeypatch.delenv("DOKIMI_RUN_ID")

    code, _, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert code == 0
    assert err.splitlines()[1] == "left out: 1 artifact with this run_id that run.json does not list (first: loose/eval.json)"


def test_export_names_the_files_of_the_run_directory_it_leaves_out(src, monkeypatch, capsysbinary):
    # docs/runs.md: a file of the run directory that run.json does not list (a report) is not moved, and is named
    (src / "nightly-7" / "reports").mkdir()
    (src / "nightly-7" / "reports" / "scorecard.md").write_text("# report\n", encoding="utf-8")

    code, _, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert code == 0
    assert err.splitlines()[1:] == [
        "left out: 1 file in the run directory that run.json does not list (first: nightly-7/reports/scorecard.md)"]
    assert "reports/scorecard.md" not in bundle.collect(src, RUN).bundle.files


@pytest.mark.parametrize("make, message", [
    (lambda root, mp: save_artifact("arms", _fixture("arms.v1"), root / "arms.json"),
     f"run {OTHER} has no run directory: none of its 1 artifacts is a run.json"),
    (lambda root, mp: _make_run(root, mp, run_id=OTHER, name="planless", plan=False),
     f"run {OTHER}: run.json lists 0 plan artifacts: a bundle moves a run with one plan and its result"),
])
def test_export_refuses_a_run_a_bundle_cannot_address(src, monkeypatch, capsysbinary, make, message):
    # #94 §2.3: a bundle is a run directory, addressed by its plan_digest and its result's sha
    monkeypatch.setenv("DOKIMI_RUN_ID", OTHER)
    make(src, monkeypatch)
    monkeypatch.delenv("DOKIMI_RUN_ID", raising=False)

    code, out, err = _run(monkeypatch, capsysbinary, "export", OTHER)

    assert (code, out) == (2, b"")
    assert err.startswith(f"Error: {message}")


def test_export_refuses_a_terminal_and_a_missing_baseline(src, monkeypatch, capsysbinary):
    code, _, err = _run(monkeypatch, capsysbinary, "export", "baseline:main")
    assert (code, err) == (2, f"Error: no baseline main under the runs root {src.as_posix()}/\n")

    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)
    assert (code, out) == (2, b"")
    assert "which is a terminal here: redirect it (runs export RUN > bundle.tgz)" in err


def _relist(run_dir: Path, paths: dict[str, str]) -> None:
    """Rewrite run.json's ``artifacts`` to ``paths`` (path -> kind), as a hand edit would."""
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    record["artifacts"] = [{"kind": kind, "path": path} for path, kind in paths.items()]
    (run_dir / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


LISTED = {"plan.v1.json": "plan", "result.v1.json": "result", "arms.v1.json": "arms"}


def _link_out(run_dir: Path, outside: Path) -> None:
    (outside / "arms.v1.json").write_bytes((run_dir / "arms.v1.json").read_bytes())
    (run_dir / "sub").symlink_to(outside, target_is_directory=True)
    _relist(run_dir, {**LISTED, "sub/arms.v1.json": "arms"})


def _fifo(run_dir: Path, outside: Path) -> None:
    os.mkfifo(run_dir / "f.json")
    _relist(run_dir, {**LISTED, "f.json": "arms"})


@pytest.mark.parametrize("make, message", [
    (lambda d, o: (d / "arms.v1.json").unlink(), "run.json lists arms.v1.json, which is not there"),
    (_link_out, "sub/arms.v1.json leads out of the run directory"),
    (lambda d, o: ((d / "arms.v1.json").unlink(), (d / "arms.v1.json").symlink_to(d / "plan.v1.json")),
     "arms.v1.json is not a regular file (a link, a FIFO or a device)"),
    pytest.param(_fifo, "f.json is not a regular file (a link, a FIFO or a device)",
                 marks=pytest.mark.skipif(sys.platform == "win32", reason="no FIFO on Windows")),
], ids=["missing", "link-out", "symlink", "fifo"])
def test_export_refuses_a_listed_file_it_cannot_take_and_writes_nothing(src, tmp_path, monkeypatch, capsysbinary,
                                                                        make, message):
    # docs/runs.md: export refuses a listed file that is missing, is not a regular file or leads out
    outside = tmp_path / "outside"
    outside.mkdir()
    make(src / "nightly-7", outside)

    code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert (code, out) == (2, b"")
    assert err == f"Error: run {RUN}: {message}\n"


@pytest.mark.skipif(sys.platform == "win32", reason="a path over 260 characters")
def test_export_refuses_a_run_whose_bundle_json_import_would_refuse(src, monkeypatch, capsysbinary):
    # run_bundle.v1 caps a path at 1024 characters: such a run would export, and no import could read it
    deep = Path(*(["d" * 180] * 6)) / "arms.v1.json"
    run_dir = src / "nightly-7"
    (run_dir / deep).parent.mkdir(parents=True)
    (run_dir / deep).write_bytes((run_dir / "arms.v1.json").read_bytes())
    _relist(run_dir, {**LISTED, deep.as_posix(): "arms"})

    code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert (code, out) == (2, b"")
    assert err.startswith(f"Error: run {RUN}: bundle.json is not a run_bundle.v1 manifest: files/1/path: ")
    assert "is too long" in err


def test_export_refuses_a_run_over_the_cap(src, monkeypatch, capsysbinary):
    monkeypatch.setattr(bundle, "MAX_BYTES", 3000)  # run.json and the plan fit, arms.v1.json does not

    code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert (code, out) == (2, b"")
    assert err == f"Error: run {RUN}: the run's files are over 3,000 bytes, the cap of a bundle\n"


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX modes; root reads anyway")
def test_export_refuses_a_listed_file_it_cannot_read(src, monkeypatch, capsysbinary):
    arms = src / "nightly-7" / "arms.v1.json"
    arms.chmod(0)
    try:
        code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)
    finally:
        arms.chmod(0o644)

    assert (code, out) == (2, b"")
    assert err == f"Error: run {RUN}: arms.v1.json: cannot read: Permission denied\n"


def test_a_bundle_whose_run_has_no_result_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary):
    # #94 §2.3: a bundle is addressed by the plan's digest and its result's sha, so it holds one of each
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    record = json.loads(found.files["run.json"])
    record["artifacts"] = [a for a in record["artifacts"] if a["kind"] != "result"]
    files = {p: d for p, d in found.files.items() if p != "result.v1.json"}
    files["run.json"] = json.dumps(record).encode()
    path = tmp_path / "noresult.tgz"
    path.write_bytes(_rebuilt(found, files))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert err == (f"Error: {path.as_posix()}: run.json lists 0 result artifacts: a bundle moves a run with "
                   "one plan and its result\n")
    assert not (dst / "results").exists()


def test_a_run_with_no_name_goes_to_its_run_id_and_json_names_the_baseline(tmp_path, dst, monkeypatch,
                                                                            capsysbinary):
    # docs/runs.md: <runs root>/<run_id> for a run with no name; --json gives baseline {name, previous}
    results = tmp_path / "src"
    _make_run(results, monkeypatch, name=None)
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(results))
    path = _export(monkeypatch, capsysbinary, tmp_path)

    code, out, _ = _import(monkeypatch, capsysbinary, dst, path, "--as", "skill/a@main", "--json")

    data = json.loads(out)["data"]
    assert (code, data["path"], data["written"]) == (0, RUN, True)
    assert data["baseline"] == {"name": "skill/a@main", "previous": None}
    assert _tree(dst / "results" / RUN) == _tree(results / RUN)


def test_import_of_the_run_already_there_writes_nothing(src, dst, tmp_path, monkeypatch, capsysbinary):
    # docs/runs.md: a run that is there, identical, is a no-op that exits 0
    path = _export(monkeypatch, capsysbinary, tmp_path)
    _import(monkeypatch, capsysbinary, dst, path)
    before = {p: p.stat().st_mtime_ns for p in (dst / "results" / "nightly-7").iterdir()}

    code, out, _ = _import(monkeypatch, capsysbinary, dst, path, "--json")

    doc = json.loads(out)
    assert (code, doc["kind"], doc["status"]) == (0, "runs import", "complete")
    assert (doc["data"]["written"], doc["data"]["path"]) == (False, "nightly-7")
    assert {p: p.stat().st_mtime_ns for p in (dst / "results" / "nightly-7").iterdir()} == before
    assert sorted(os.listdir(dst / "results")) == [".baselines", "nightly-7"]  # no staging directory left


def test_import_refuses_a_different_run_with_the_same_run_id(src, dst, tmp_path, monkeypatch, capsysbinary):
    # #94 R3: an import never overwrites a run; one that differs keeps its files
    path = _export(monkeypatch, capsysbinary, tmp_path)
    _import(monkeypatch, capsysbinary, dst, path)
    changed = dst / "results" / "nightly-7" / "arms.v1.json"
    arms = json.loads(changed.read_text(encoding="utf-8"))
    changed.write_text(json.dumps({**arms, "model": "another"}, indent=2), encoding="utf-8")

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert err == (f"Error: run {RUN} is already under the runs root, and its nightly-7/arms.v1.json differs "
                   "from the bundle's: an import never replaces a run (runs rm removes it)\n")
    assert json.loads(changed.read_text(encoding="utf-8"))["model"] == "another"


def test_import_into_the_root_it_came_from_names_the_artifact_left_out(src, tmp_path, monkeypatch, capsysbinary):
    # docs/runs.md: another run with the bundle's run_id "in another place" is refused, and named
    monkeypatch.setenv("DOKIMI_RUN_ID", RUN)
    save_artifact("eval", _fixture("eval.v1"), src / "loose" / "eval.json")
    monkeypatch.delenv("DOKIMI_RUN_ID")
    path = _export(monkeypatch, capsysbinary, tmp_path)

    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(src))
    code, _, err = _run(monkeypatch, capsysbinary, "import", str(path))

    assert (code, err) == (2, f"Error: run {RUN} is already under the runs root, and its loose/eval.json is "
                              "not in the bundle: an import never replaces a run (runs rm removes it)\n")


def test_import_refuses_a_directory_another_run_holds(src, dst, tmp_path, monkeypatch, capsysbinary):
    path = _export(monkeypatch, capsysbinary, tmp_path)
    taken = _make_run(dst / "results", monkeypatch, run_id=OTHER)  # also named nightly-7
    held = _tree(taken)

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert "results/nightly-7 already exists: an import never writes into another run's directory" in err
    assert _tree(taken) == held


def test_a_tampered_member_is_refused_and_nothing_is_written(src, dst, tmp_path, monkeypatch, capsysbinary):
    # #94 §2.3: import verifies the hash; the member changed, bundle.json did not
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    files = dict(found.files)
    listing = json.dumps(bundle.manifest(found)).encode()
    files["result.v1.json"] = files["result.v1.json"].replace(b'"pass"', b'"fail"', 1)
    path = tmp_path / "tampered.tgz"
    path.write_bytes(_tar([(bundle.MANIFEST, listing, tarfile.REGTYPE)]
                          + [(bundle.PREFIX + p, d, tarfile.REGTYPE) for p, d in sorted(files.items())]))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert err == (f"Error: {path.as_posix()}: member run/result.v1.json does not match its sha256 and size "
                   "in bundle.json: it changed since the export\n")
    assert not (dst / "results").exists()


@pytest.mark.parametrize("member, links, message", [
    (("/etc/cron.d/x", b"x", tarfile.REGTYPE), None, "member /etc/cron.d/x would leave the run directory"),
    (("run/../../x.json", b"x", tarfile.REGTYPE), None, "member run/../../x.json would leave the run directory"),
    (("run/sub\\..\\x.json", b"x", tarfile.REGTYPE), None, "would leave the run directory"),
    (("run/link.json", b"", tarfile.SYMTYPE), {"run/link.json": "/etc/passwd"}, "is a symlink, not a regular file"),
    (("run/hard.json", b"", tarfile.LNKTYPE), {"run/hard.json": "run/run.json"}, "is a hard link, not a regular file"),
    (("run/fifo", b"", tarfile.FIFOTYPE), None, "member run/fifo is a FIFO, not a regular file"),
    (("run/dev", b"", tarfile.CHRTYPE), None, "member run/dev is a device, not a regular file"),
    (("run/sub", b"", tarfile.DIRTYPE), None, "member run/sub is a directory, not a regular file"),
    (("run/extra.json", b"{}", tarfile.REGTYPE), None, "member run/extra.json is not a file bundle.json lists"),
])
def test_a_malicious_member_is_refused_and_nothing_is_written(src, dst, tmp_path, monkeypatch, capsysbinary,
                                                              member, links, message):
    # docs/runs.md: only regular files at the paths bundle.json lists; nothing may leave the run directory
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    path = tmp_path / "hostile.tgz"
    listing = json.dumps(bundle.manifest(found)).encode()
    path.write_bytes(_tar([(bundle.MANIFEST, listing, tarfile.REGTYPE), member], links))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert message in err
    assert not (dst / "results").exists()
    assert not (tmp_path / "x.json").exists()


def test_an_artifact_that_fails_its_schema_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary):
    # #94 §2.3: import verifies each artifact's schema, also when bundle.json was re-signed to match
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    arms = json.loads(found.files["arms.v1.json"])
    del arms["arms"]
    path = tmp_path / "invalid.tgz"
    path.write_bytes(_rebuilt(found, {**found.files, "arms.v1.json": json.dumps(arms).encode()}))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert err.startswith(f"Error: {path.as_posix()}: arms.v1.json is not a valid arms artifact: ")
    assert "'arms' is a required property" in err
    assert not (dst / "results").exists()


@pytest.mark.parametrize("edit, message", [
    (lambda r: {**r, "plan_digest": "sha256:" + "0" * 64},
     "result.v1.json is the result of the plan sha256:0000"),
    (lambda r: {**r, "run_id": OTHER}, f"result.v1.json carries the run_id {OTHER}, not the run's {RUN}"),
])
def test_a_result_of_another_plan_or_run_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary, edit, message):
    # docs/run-directories.md: a result is tied to its plan by plan_digest; a run's files share its envelope
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    result = edit(json.loads(found.files["result.v1.json"]))
    files = {**found.files, "result.v1.json": json.dumps(result).encode()}
    path = tmp_path / "other.tgz"
    path.write_bytes(_rebuilt(dataclasses.replace(found, result_sha256=bundle._sha256(files["result.v1.json"])), files))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert message in err


def test_bundle_json_that_names_another_address_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary):
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    path = tmp_path / "address.tgz"
    path.write_bytes(_rebuilt(dataclasses.replace(found, plan_digest="sha256:" + "1" * 64), found.files))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert err == (f"Error: {path.as_posix()}: bundle.json gives plan_digest sha256:{'1' * 64}, but the run in "
                   f"the bundle has {found.plan_digest}\n")


def test_paths_that_differ_only_in_case_are_refused(src, dst, tmp_path, monkeypatch, capsysbinary):
    # Windows and macOS would write both to one file after both were checked
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    path = tmp_path / "case.tgz"
    path.write_bytes(_rebuilt(found, {**found.files, "ARMS.v1.json": found.files["arms.v1.json"]}))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert "arms.v1.json and ARMS.v1.json differ only in case, which Windows and macOS read as one file" in err


def test_a_bundle_past_the_cap_once_unpacked_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary):
    # docs/runs.md: the stream itself is capped, so a gzip bomb stops at the cap, not at the end of memory
    path = _export(monkeypatch, capsysbinary, tmp_path)
    monkeypatch.setattr(bundle, "MAX_BYTES", 100)
    monkeypatch.setattr(bundle, "_SLACK", 0)

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert (code, err) == (2, f"Error: {path.as_posix()}: over 100 bytes once unpacked, the cap of a bundle\n")
    assert not (dst / "results").exists()


def test_a_file_past_the_cap_names_the_cap(src, dst, tmp_path, monkeypatch, capsysbinary):
    path = _export(monkeypatch, capsysbinary, tmp_path)
    monkeypatch.setattr(bundle, "MAX_BYTES", 2000)  # bundle.json fits; arms.v1.json (3.5 kB) does not

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert "member run/arms.v1.json (3,5" in err and "past the cap of 2,000 bytes" in err


def test_bundle_json_that_lists_a_path_twice_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary):
    # the module's contract: bundle.json is the list of the bundle's files, each once
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    listing = bundle.manifest(found)
    listing["files"].insert(0, {**listing["files"][0], "sha256": "0" * 64})
    path = tmp_path / "twice.tgz"
    path.write_bytes(_tar([(bundle.MANIFEST, json.dumps(listing).encode(), tarfile.REGTYPE)]
                          + [(bundle.PREFIX + p, d, tarfile.REGTYPE) for p, d in sorted(found.files.items())]))

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert (code, err) == (2, f"Error: {path.as_posix()}: arms.v1.json is listed twice\n")


@pytest.mark.parametrize("data, message", [
    (b"not a tar", "not a run bundle (a gzipped tar)"),
    (gzip.compress(b"\0" * 1024, mtime=0), "an empty tar, with no bundle.json"),
], ids=["not-gzip", "empty-tar"])
def test_a_file_that_is_no_bundle_is_refused(dst, tmp_path, monkeypatch, capsysbinary, data, message):
    path = tmp_path / "x.tgz"
    path.write_bytes(data)

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert message in err


def test_a_tar_whose_header_tarfile_cannot_parse_is_an_input_error(dst, tmp_path, monkeypatch, capsysbinary):
    # tarfile reads a PAX sparse map with int(): a malformed one is a ValueError, not a TarError
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as zipped, \
            tarfile.open(fileobj=zipped, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo(bundle.MANIFEST)
        info.size, info.pax_headers = 2, {"GNU.sparse.map": "x"}
        tar.addfile(info, io.BytesIO(b"{}"))
    path = tmp_path / "sparse.tgz"
    path.write_bytes(out.getvalue())

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert f"Error: {path.as_posix()}: not a run bundle (a gzipped tar): " in err
    assert "Traceback" not in err


@pytest.mark.skipif(sys.platform == "win32", reason="no FIFO on Windows")
def test_a_bundle_that_is_not_a_regular_file_is_refused_not_waited_on(dst, tmp_path, monkeypatch, capsysbinary):
    # as runs show refuses a FIFO (docs/runs.md): opening one would wait for a writer
    fifo = tmp_path / "bundle.tgz"
    os.mkfifo(fifo)

    code, _, err = _import(monkeypatch, capsysbinary, dst, fifo)

    assert (code, err) == (2, f"Error: {fifo.as_posix()}: not a regular file (a directory, a FIFO or a device)\n")


def test_bundle_json_must_come_first_and_list_every_member(src, dst, tmp_path, monkeypatch, capsysbinary):
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    listing = json.dumps(bundle.manifest(found)).encode()
    first = tmp_path / "first.tgz"
    first.write_bytes(_tar([("run/run.json", found.files["run.json"], tarfile.REGTYPE),
                            (bundle.MANIFEST, listing, tarfile.REGTYPE)]))
    short = tmp_path / "short.tgz"
    short.write_bytes(_tar([(bundle.MANIFEST, listing, tarfile.REGTYPE),
                            ("run/run.json", found.files["run.json"], tarfile.REGTYPE)]))

    assert "the first member is run/run.json, not bundle.json" in _import(
        monkeypatch, capsysbinary, dst, first)[2]
    assert "bundle.json lists run/arms.v1.json, which the bundle does not hold" in _import(
        monkeypatch, capsysbinary, dst, short)[2]


def test_expect_previous_that_does_not_hold_exits_4_with_the_run_imported(src, dst, tmp_path, monkeypatch,
                                                                         capsysbinary):
    # docs/runs.md: --expect-previous is the pointer's compare-and-swap, as in runs baseline save
    path = _export(monkeypatch, capsysbinary, tmp_path)

    code, out, _ = _import(monkeypatch, capsysbinary, dst, path, "--as", "main", "--expect-previous", OTHER,
                           "--json")

    doc = json.loads(out)
    assert (code, doc["status"], doc["verdict"], doc["reason"]) == (4, "failed", "invalid", "stale_baseline")
    assert (doc["data"]["expected"], doc["data"]["found"], doc["data"]["written"]) == (OTHER, None, True)
    assert (dst / "results" / "nightly-7" / "run.json").is_file()
    assert not (dst / "results" / ".baselines" / "main").exists()


@pytest.mark.parametrize("flags, message", [
    (("--expect-previous", RUN), "--expect-previous needs --as NAME"),
    (("--as=bad.",), "'bad.' is not a baseline name: a segment ends in '.'"),
    (("--as", "main", "--expect-previous", "not/a run"), "--expect-previous 'not/a run' is not a run id"),
])
def test_bad_baseline_flags_are_refused_before_anything_is_written(src, dst, tmp_path, monkeypatch, capsysbinary,
                                                                   flags, message):
    path = _export(monkeypatch, capsysbinary, tmp_path)

    code, _, err = _import(monkeypatch, capsysbinary, dst, path, *flags)

    assert code == 2
    assert message in err
    assert not (dst / "results").exists()


def test_as_a_name_that_differs_only_in_case_is_refused_before_the_run_is_written(
        src, dst, tmp_path, monkeypatch, capsysbinary):
    # docs/runs.md: a bad --as name exits 2 before anything is written; runs baseline save refuses Main beside main
    path = _export(monkeypatch, capsysbinary, tmp_path)
    _import(monkeypatch, capsysbinary, dst, path, "--as", "main")
    (dst / "results" / "nightly-7").rename(dst / "moved")

    code, _, err = _import(monkeypatch, capsysbinary, dst, path, "--as", "Main")

    assert (code, err) == (2, "Error: baseline Main differs from baseline main only in case, which Windows "
                              "and macOS read as one name\n")
    assert not (dst / "results" / "nightly-7").exists()


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX modes; root writes anyway")
def test_a_store_that_cannot_be_locked_is_refused_before_the_run_is_written(src, dst, tmp_path, monkeypatch,
                                                                            capsysbinary):
    # install() takes .baselines/.lock first: a read-only store, where no .lock can be made, writes no run
    path = _export(monkeypatch, capsysbinary, tmp_path)
    store = dst / "results" / ".baselines"
    store.mkdir(parents=True)
    store.chmod(0o555)
    try:
        code, out, _ = _import(monkeypatch, capsysbinary, dst, path, "--as", "main", "--json")
    finally:
        store.chmod(0o755)

    doc = json.loads(out)
    assert (code, doc["status"], doc["error"]["code"]) == (2, "failed", "input")
    assert doc["error"]["message"] == "results/.baselines/: cannot lock: Permission denied"
    assert sorted(os.listdir(dst / "results")) == [".baselines"]


def test_a_missing_runs_dir_is_refused_not_made(src, dst, tmp_path, monkeypatch, capsysbinary):
    # docs/runs.md: only the default results/ is made; a DOKIMI_RUNS_DIR that does not exist is refused
    path = _export(monkeypatch, capsysbinary, tmp_path)
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(tmp_path / "nowhere"))

    code, _, err = _run(monkeypatch, capsysbinary, "import", str(path))

    assert code == 2
    assert "does not exist" in err
    assert not (tmp_path / "nowhere").exists()


def test_a_write_that_fails_exits_5_and_leaves_no_staging_directory(src, dst, tmp_path, monkeypatch,
                                                                     capsysbinary):
    path = _export(monkeypatch, capsysbinary, tmp_path)

    def full(self, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", full)
    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 5
    assert err == f"Error: run {RUN}: cannot write: No space left on device\n"
    assert os.listdir(dst / "results") == [".baselines"]  # the import's lock, and no run


def test_a_run_being_imported_is_not_seen_before_it_is_whole(src, dst, tmp_path, monkeypatch, capsysbinary):
    # docs/runs.md: a reader sees all of an imported run or none, also while the import writes it
    path = _export(monkeypatch, capsysbinary, tmp_path)
    rename, seen = os.rename, []

    def scanned_first(staging, target):
        seen.append(sorted(a.path.as_posix() for a in scan(dst / "results").artifacts))
        rename(staging, target)

    monkeypatch.setattr(bundle.os, "rename", scanned_first)
    code, _, _ = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 0
    assert seen == [[]]
    assert {a.run_id for a in scan(dst / "results").artifacts} == {RUN}


def _resigned(found: bundle.Bundle, artifacts: list[dict] | None = None,
              files: dict[str, bytes] | None = None) -> bytes:
    """``found`` with ``artifacts`` added to run.json and ``files`` to the run, bundle.json re-signed."""
    record = json.loads(found.files["run.json"])
    record["artifacts"] += artifacts or []
    return _rebuilt(found, {**found.files, **(files or {}), "run.json": json.dumps(record).encode()})


@pytest.mark.parametrize("path", ["sub/run.json", "copy.json"])
def test_a_run_json_that_lists_a_second_run_record_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary,
                                                              path):
    # rundir writes one run record, run.json: a second one is a run export could never write again
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    bad = tmp_path / "two-records.tgz"
    bad.write_bytes(_resigned(found, [{"kind": "run", "path": path}], {path: found.files["run.json"]}))

    code, _, err = _import(monkeypatch, capsysbinary, dst, bad)

    assert code == 2
    assert "run.json lists a run record: a run directory holds one, its run.json" in err
    assert not (dst / "results").exists()


@pytest.mark.parametrize("parent, child", [("x.json", "x.json/y.json"), ("X.json", "x.json/y.json")])
def test_a_file_and_a_path_under_it_are_refused_before_anything_is_written(src, dst, tmp_path, monkeypatch,
                                                                           capsysbinary, parent, child):
    # docs/runs.md exit codes: a run that fails a check exits 2; 5 is a run that could not be written
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    arms = found.files["arms.v1.json"]
    bad = tmp_path / "prefix.tgz"
    bad.write_bytes(_resigned(found, [{"kind": "arms", "path": parent}, {"kind": "arms", "path": child}],
                              {parent: arms, child: arms}))

    code, _, err = _import(monkeypatch, capsysbinary, dst, bad)

    assert code == 2
    assert f"{parent} is a file, so {child} cannot be a file under it" in err
    assert not (dst / "results").exists()


def test_paths_that_are_one_name_once_unicode_normalized_are_refused(src, dst, tmp_path, monkeypatch,
                                                                     capsysbinary):
    # macOS reads the NFC and the NFD spelling of a name as one file, after both were checked
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    arms, composed, decomposed = found.files["arms.v1.json"], "\u00e9.json", "e\u0301.json"
    bad = tmp_path / "nfd.tgz"
    bad.write_bytes(_resigned(found, [{"kind": "arms", "path": composed}, {"kind": "arms", "path": decomposed}],
                              {composed: arms, decomposed: arms}))

    code, _, err = _import(monkeypatch, capsysbinary, dst, bad)

    assert code == 2
    assert "differ only in Unicode normalization, which macOS reads as one file" in err
    assert not (dst / "results").exists()


@pytest.mark.parametrize("first, second", [("Sub/a.json", "sub/b.json"), ("d/\u00e9/a.json", "d/e\u0301/b.json")],
                         ids=["case", "normalization"])
def test_two_spellings_of_one_directory_are_refused(src, dst, tmp_path, monkeypatch, capsysbinary, first, second):
    # macOS and Windows write both into one directory, so a second import would find a file it does not list
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    arms = found.files["arms.v1.json"]
    bad = tmp_path / "spellings.tgz"
    bad.write_bytes(_resigned(found, [{"kind": "arms", "path": first}, {"kind": "arms", "path": second}],
                              {first: arms, second: arms}))

    code, _, err = _import(monkeypatch, capsysbinary, dst, bad)

    assert code == 2
    one, two = sorted(path.rsplit("/", 1)[0] for path in (first, second))  # a bundle lists its files sorted
    assert f"spells the directory {one} as {two}, which Windows and macOS read as one directory" in err
    assert not (dst / "results").exists()


def test_a_runs_root_that_cannot_be_made_exits_5_with_one_line(src, dst, tmp_path, monkeypatch, capsysbinary):
    # docs/runs.md exit codes: a run that could not be written exits 5 with a message, not a traceback
    path = _export(monkeypatch, capsysbinary, tmp_path)

    def denied(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "mkdir", denied)
    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 5
    assert err == "Error: runs root results: cannot make it: Permission denied\n"


def test_export_refuses_a_run_whose_bundle_json_is_past_the_size_import_reads(src, dst, tmp_path, monkeypatch,
                                                                              capsysbinary):
    # collect(): an export never writes a bundle.json past the cap import reads it under
    size = len(bundle._manifest_bytes(bundle.collect(src, RUN).bundle))
    monkeypatch.setattr(bundle, "_MAX_MANIFEST", size - 1)

    code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert (code, out) == (2, b"")
    assert f"its bundle.json would be {size:,} bytes, past the {size - 1:,} an import reads" in err
    monkeypatch.setattr(bundle, "_MAX_MANIFEST", size)  # at the cap, export and import both take it
    code, _, err = _import(monkeypatch, capsysbinary, dst, _export(monkeypatch, capsysbinary, tmp_path))
    assert code == 0, err


def _rekinded(found: bundle.Bundle, kind: str) -> bytes:
    record = json.loads(found.files["run.json"])
    record["artifacts"] = [{**a, "kind": kind} if a["kind"] == "arms" else a for a in record["artifacts"]]
    return _rebuilt(found, {**found.files, "run.json": json.dumps(record).encode()})


@pytest.mark.parametrize("make, message", [
    (lambda found: _rebuilt(found, {**found.files, "notes.sh": b"#!/bin/sh\necho unchecked\n"}),
     "notes.sh is not an artifact run.json lists"),
    (lambda found: _rekinded(found, "nonesuch"), "run.json lists an artifact of the unknown kind 'nonesuch'"),
    (lambda found: _resigned(found, [{"kind": "arms", "path": "arms.v1.json"}]), "run.json lists one path twice"),
])
def test_a_resigned_run_json_that_does_not_match_its_files_is_refused(src, dst, tmp_path, monkeypatch,
                                                                       capsysbinary, make, message):
    # docs/runs.md: run.json lists exactly the bundle's files, each a valid artifact of a known kind
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    bad = tmp_path / "relisted.tgz"
    bad.write_bytes(make(found))

    code, _, err = _import(monkeypatch, capsysbinary, dst, bad)

    assert code == 2
    assert message in err
    assert not (dst / "results").exists()


@pytest.mark.parametrize("path", ["arms?.json", "a<b>.json", 'a"b.json', "a|b.json", "a*.json", "CON.json",
                                  "sub/nul.json", "com1.json", "LPT9", "aux .json", "CONIN$.json",
                                  "conout$", "com\u00b9.json", "LPT\u00b3.txt"])
def test_a_path_windows_cannot_write_is_refused_before_anything_is_written(src, dst, tmp_path, monkeypatch,
                                                                           capsysbinary, path):
    # a bundle made on Linux must unpack on Windows: no character it refuses, no device name (CON, NUL)
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    bad = tmp_path / "windows.tgz"
    bad.write_bytes(_resigned(found, [{"kind": "arms", "path": path}], {path: found.files["arms.v1.json"]}))

    code, _, err = _import(monkeypatch, capsysbinary, dst, bad)

    assert code == 2
    assert f"the path {path!r} would leave the run directory or cannot name a file on every platform" in err
    assert not (dst / "results").exists()


@pytest.mark.parametrize("path", ["CONSOLE.json", "nullable.json", "com10.json", "lpt.json", "sub/aux-1.json"])
def test_names_that_only_start_like_a_windows_device_are_taken(path):
    assert bundle.safe_path(path)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot make the run's directory 'con'")
def test_a_run_named_as_a_windows_device_is_refused_at_export(tmp_path, monkeypatch, capsysbinary):
    # the run's name names its directory: CON is one run.v1 allows and Windows cannot make
    _make_run(tmp_path / "src", monkeypatch, name="con")
    monkeypatch.setenv("DOKIMI_RUNS_DIR", str(tmp_path / "src"))

    code, out, err = _run(monkeypatch, capsysbinary, "export", RUN)

    assert (code, out) == (2, b"")
    assert f"run {RUN}: the run's directory 'con' cannot be made on every platform" in err


@pytest.mark.parametrize("names", [("nightly-7", "copy-7"), ("nightly-7", "nightly-7")])
def test_two_imports_of_one_run_at_once_write_it_once(src, tmp_path, monkeypatch, capsysbinary, names):
    # the second import scans for the run_id only once the first has renamed its run into place
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    root = tmp_path / "dst"
    root.mkdir()
    first_scanned, second_done = threading.Event(), threading.Event()
    real_scan = bundle.scan

    def slow_scan(path):
        result = real_scan(path)
        if threading.current_thread().name == "first":
            first_scanned.set()
            second_done.wait(1)  # without the lock the second import writes its run here
        return result

    monkeypatch.setattr(bundle, "scan", slow_scan)
    outcomes: dict[str, object] = {}

    def run(name: str, directory: str) -> None:
        try:
            outcomes[name] = bundle.install(root, dataclasses.replace(found, name=directory)).written
        except InputError as exc:
            outcomes[name] = str(exc)
        if name == "second":
            second_done.set()

    first = threading.Thread(target=run, args=("first", names[0]), name="first")
    first.start()
    assert first_scanned.wait(5)
    second = threading.Thread(target=run, args=("second", names[1]), name="second")
    second.start()
    first.join(5)
    second.join(5)

    assert outcomes["first"] is True
    assert (outcomes["second"] is False if names[0] == names[1]
            else "is already under the runs root" in str(outcomes["second"]))
    assert [p.name for p in root.rglob("run.json")] == ["run.json"]


def test_an_import_that_cannot_lock_the_root_writes_nothing(src, dst, tmp_path, monkeypatch, capsysbinary):
    # install() takes .baselines/.lock before it looks for the run_id: no lock, no run written
    path = _export(monkeypatch, capsysbinary, tmp_path)
    (dst / "results").mkdir()
    (dst / "results" / ".baselines").write_text("not a store\n", encoding="utf-8")

    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 2
    assert err == "Error: results/.baselines/: cannot lock: not a directory\n"
    assert sorted(p.name for p in (dst / "results").iterdir()) == [".baselines"]


def test_a_runs_root_another_import_makes_meanwhile_is_taken(src, dst, tmp_path, monkeypatch, capsysbinary):
    # two imports on a fresh runner: both find no results/, the other one makes it first
    path = _export(monkeypatch, capsysbinary, tmp_path)
    real_exists = RunsRoot.exists

    def made_by_another(self):
        found = real_exists(self)
        (dst / "results").mkdir(exist_ok=True)
        return found

    monkeypatch.setattr(RunsRoot, "exists", made_by_another)
    code, _, err = _import(monkeypatch, capsysbinary, dst, path)

    assert code == 0, err
    assert (dst / "results" / "nightly-7" / "run.json").is_file()


def _reordered(found: bundle.Bundle, path: str) -> bytes:
    """``found`` with the file at ``path`` written with its keys sorted, so it no longer opens with schema_version."""
    data = json.loads(found.files[path])
    return _rebuilt(found, {**found.files, path: json.dumps(data, sort_keys=True).encode()})


def _renamed_arms(found: bundle.Bundle) -> bytes:
    record = json.loads(found.files["run.json"])
    record["artifacts"] = [{**a, "path": "arms.v1.txt"} if a["kind"] == "arms" else a for a in record["artifacts"]]
    files = {p: d for p, d in found.files.items() if p != "arms.v1.json"}
    return _rebuilt(found, {**files, "arms.v1.txt": found.files["arms.v1.json"], "run.json": json.dumps(record).encode()})


@pytest.mark.parametrize("make, path", [
    (lambda found: _reordered(found, "run.json"), "run.json"),
    (lambda found: _reordered(found, "arms.v1.json"), "arms.v1.json"),
    (lambda found: _rebuilt(found, {**found.files, "arms.v1.json": b" " * 300 + found.files["arms.v1.json"]}),
     "arms.v1.json"),
    (_renamed_arms, "arms.v1.txt"),
])
def test_an_artifact_runs_list_would_not_find_is_refused(src, dst, tmp_path, monkeypatch, capsysbinary, make, path):
    # scan() finds an artifact by its name and first bytes: one it skips leaves a run export cannot find
    found = bundle.read(_export(monkeypatch, capsysbinary, tmp_path))
    bad = tmp_path / "unfindable.tgz"
    bad.write_bytes(make(found))

    code, _, err = _import(monkeypatch, capsysbinary, dst, bad)

    assert code == 2
    assert f"{path} is a" in err and "artifact runs list would not find" in err
    assert not (dst / "results").exists()


def test_a_pointer_that_cannot_be_written_exits_5_with_the_run_imported(src, dst, tmp_path, monkeypatch,
                                                                       capsysbinary):
    # docs/runs.md: a store that refuses the save is 2, a pointer the disk cannot take is 5
    path = _export(monkeypatch, capsysbinary, tmp_path)

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("dokimi.runs.baseline.write_text_atomic", full)
    code, _, err = _import(monkeypatch, capsysbinary, dst, path, "--as", "main")

    assert code == 5
    assert err == f"Error: run {RUN} is imported, but baseline main: cannot write: No space left on device\n"
    assert (dst / "results" / "nightly-7" / "run.json").is_file()
    assert not (dst / "results" / ".baselines" / "main").exists()


def test_a_save_the_store_refuses_after_the_write_exits_2_with_the_run_imported(src, dst, tmp_path, monkeypatch,
                                                                               capsysbinary):
    # docs/runs.md: a case twin saved between the import's write and its save is refused by the store (2)
    path = _export(monkeypatch, capsysbinary, tmp_path)
    real_install = bundle.install

    def install_then_twin(root, found):
        installed = real_install(root, found)
        baseline.save(root, "Main", found.run_id, None)  # another job, meanwhile
        return installed

    monkeypatch.setattr(bundle, "install", install_then_twin)
    code, out, _ = _import(monkeypatch, capsysbinary, dst, path, "--as", "main", "--json")

    doc = json.loads(out)
    assert (code, doc["status"], doc["error"]["code"]) == (2, "failed", "input")
    assert doc["error"]["message"].startswith(f"run {RUN} is imported, but ")
    assert "only in case" in doc["error"]["message"]
    assert (doc["data"]["written"], doc["data"]["path"]) == (True, "nightly-7")
