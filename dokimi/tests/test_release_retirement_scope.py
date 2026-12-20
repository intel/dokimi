# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from functools import partial
from pathlib import Path

import pytest

from dokimi import cli, process
from dokimi.artifacts import load_artifact
from dokimi.files import InputError
from dokimi.scorecard import release_sources
from dokimi.scorecard.release import check_items, checks

DPCTL = {"package": "dpctl", "module": "dpctl.tensor", "final_version": "0.21.1", "successor": "dpnp",
         "readme": "https://raw.githubusercontent.com/IntelPython/dpctl/master/README.md",
         "docs": "https://intelpython.github.io/dpctl/latest/index.html"}
BANNER_FAIL = "opening text needs a retirement banner naming the successor"
TENSOR_WARNING = b"DeprecationWarning: dpctl.tensor is deprecated and removed in dpctl 0.22.0, use dpnp.tensor\n"
OTHER_SCOPES = ["channel", "", 1, None, "Module", ["module"]]


def _entry(tmp_path, **changes):
    (tmp_path / "simple.json").write_text('{"meta": {"api-version": "1.4"}, "name": "dpctl", '
                                          '"project-status": {"status": "active"}, "files": []}', encoding="utf-8")
    (tmp_path / "README.md").write_text("# Data Parallel Control\n\ndpctl is a Python SYCL binding.\n", encoding="utf-8")
    (tmp_path / "index.html").write_text("<title>Data Parallel Control (dpctl)</title><body><main>"
                                         "<p>dpctl provides Python bindings for SYCL.</p></main></body>", encoding="utf-8")
    (tmp_path / "tensor.html").write_text("<title>dpctl.tensor</title><body><main><p>dpctl.tensor was removed in "
                                          "dpctl 0.22.0 and is replaced by dpnp.tensor.</p></main></body>", encoding="utf-8")
    return {**DPCTL, "simple_api": "simple.json", "readme": "README.md", "docs": "index.html", **changes}


def _spec(*entries, **fields):
    return {"product": "dpctl", "profile": "wheel Linux Intel GPU", "retirements": list(entries), **fields}


def _runner(calls, stderr=TENSOR_WARNING):
    def run(argv, **kwargs):
        calls.append([str(arg) for arg in argv])
        return process.Completed(tuple(map(str, argv)), 0, stderr_bytes=stderr if "-W" in argv else b"")
    return run


def _release_check(tmp_path, monkeypatch, spec, run, out=None):
    specfile = tmp_path / "spec.json"
    specfile.write_text(json.dumps({**spec, "schema_version": "release_check_spec.v1"}), encoding="utf-8")
    out = out or tmp_path / "release-check.json"
    monkeypatch.setattr("dokimi.scorecard.release.checks", partial(checks, runner=run))
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), "--out", str(out)])
    try:
        cli.main()
    except SystemExit as exc:
        return exc.code, out
    return 0, out


def _action2(record):
    return {row["item"]: row for row in record["items"] if row["action"] == 2}


@pytest.mark.parametrize(("banner", "warning", "exit_code"), [
    (True, TENSOR_WARNING, 3), (False, TENSOR_WARNING, 1), (True, b"", 1)])
def test_module_retirement_checks_only_docs_banner_and_import_warning(tmp_path, monkeypatch, banner, warning, exit_code):
    """docs/start/automation.md:84-89: a module retirement checks only the docs banner and the import warning."""
    entry = _entry(tmp_path, scope="module", docs="tensor.html" if banner else "index.html")
    calls = []
    code, out = _release_check(tmp_path, monkeypatch, _spec(entry), _runner(calls, warning))
    assert code == exit_code
    rows = _action2(load_artifact("release_check", out))
    assert list(rows) == ["dpctl.tensor docs banner", "dpctl.tensor import warning"]
    docs, imported = rows.values()
    assert docs["location"] == entry["docs"]
    assert (docs["status"], docs.get("reason")) == (("PASS", None) if banner else ("FAIL", BANNER_FAIL))
    assert (imported["status"], imported.get("reason")) == (
        ("PASS", None) if warning else ("FAIL", "final release import emitted no warning naming the successor"))
    assert [argv[-1] for argv in calls if "install" in argv or "-W" in argv] == ["dpctl==0.21.1", "dpctl.tensor"]


def test_module_retirement_reads_no_readme_or_simple_api(tmp_path):
    """docs/start/automation.md:87-88: a module retirement does not read `readme` or `simple_api`."""
    entry = _entry(tmp_path, scope="module", docs="tensor.html", readme="missing.md", simple_api="missing.json")
    calls = []
    rows = _action2(checks(_spec(entry), tmp_path, runner=_runner(calls)))
    assert {name: row["status"] for name, row in rows.items()} == {
        "dpctl.tensor docs banner": "PASS", "dpctl.tensor import warning": "PASS"}
    module_only = _spec({key: value for key, value in entry.items() if key not in ("readme", "simple_api")})
    assert check_items(module_only, tmp_path, 2, "dpctl.tensor docs banner")[0]["status"] == "PASS"
    with pytest.raises(InputError, match="no matching item"):
        check_items(_spec(entry), tmp_path, 2, "dpctl PyPI status")


@pytest.mark.parametrize("scope", [None, "package"])
def test_package_retirement_keeps_its_four_items(tmp_path, monkeypatch, scope):
    """docs/start/automation.md:88-89: no `scope`, or `package`, is a package retirement with the four package-named items."""
    entry = _entry(tmp_path, **({} if scope is None else {"scope": scope}))
    exit_code, out = _release_check(tmp_path, monkeypatch, _spec(entry), _runner([]))
    rows = _action2(load_artifact("release_check", out))
    assert exit_code == 1
    assert {name: (row["status"], row.get("reason"), row.get("location")) for name, row in rows.items()} == {
        "dpctl PyPI status": ("FAIL", "PyPI has no archived or deprecated project status", "simple.json"),
        "dpctl readme banner": ("FAIL", BANNER_FAIL, "README.md"),
        "dpctl docs banner": ("FAIL", BANNER_FAIL, "index.html"),
        "dpctl import warning": ("PASS", None, None),
    }
    assert list(rows) == ["dpctl PyPI status", "dpctl readme banner", "dpctl docs banner", "dpctl import warning"]


def _quickstart(tmp_path):
    (tmp_path / "guide.md").write_text("```sh\ntrue\n```\n\n```sh\ntrue\n```\n", encoding="utf-8")
    return {"install": {"source": "guide.md", "block": 1}, "run": {"source": "guide.md", "block": 2}, "shell": "sh"}


def _marking_runner(marker):
    def run(argv, **kwargs):
        if phase := kwargs["env"].set.get("DOKIMI_RELEASE_PHASE"):
            Path(phase).touch()
            marker.touch()
        return process.Completed(tuple(map(str, argv)), 0)
    return run


def test_module_retirement_ignores_a_readme_and_simple_api_source_that_a_package_would_reject(tmp_path, monkeypatch):
    """docs/start/automation.md:87-88: `release check` reads no `readme` or `simple_api` of a module retirement, so a URL with a query there is not refused."""
    unused = {"readme": "https://example.invalid/readme?ref=v1", "simple_api": "https://example.invalid/simple?x=1"}
    module = _entry(tmp_path, scope="module", docs="tensor.html", **unused)
    exit_code, out = _release_check(tmp_path, monkeypatch, _spec(module), _runner([]))
    assert exit_code == 3
    assert list(_action2(load_artifact("release_check", out))) == ["dpctl.tensor docs banner", "dpctl.tensor import warning"]
    package = _entry(tmp_path, readme=unused["readme"])
    exit_code, _ = _release_check(tmp_path, monkeypatch, _spec(package), _runner([]), tmp_path / "package.json")
    assert exit_code == 2


@pytest.mark.parametrize("scope", ["absent", "package", "channel", 1, None])
def test_package_retirement_without_readme_is_refused_before_the_quickstart(tmp_path, monkeypatch, capsys, scope):
    """docs/start/automation.md:89: only a package retirement requires `readme`; without it, exit 2 before any check."""
    module = _entry(tmp_path, scope="module", docs="tensor.html")
    package = {key: value for key, value in _entry(tmp_path).items() if key != "readme"}
    if scope != "absent":
        package["scope"] = scope
    marker = tmp_path / "quickstart-ran"
    out = tmp_path / "new" / "release-check.json"
    spec = _spec(module, package, quickstart=_quickstart(tmp_path))
    exit_code, _ = _release_check(tmp_path, monkeypatch, spec, _marking_runner(marker), out)
    assert exit_code == 2
    assert 'retirements/1: readme is required unless scope is "module"' in capsys.readouterr().err
    assert not marker.exists() and not out.parent.exists()
    for selected in ((1, "install and quickstart as pasted"), (2, "dpctl.tensor docs banner")):
        with pytest.raises(InputError, match='^retirements/1: readme is required unless scope is "module"$'):
            check_items(spec, tmp_path, *selected, runner=_marking_runner(marker))
        with pytest.raises(InputError, match="^retirements/1: readme"):
            checks(spec, tmp_path, runner=_marking_runner(marker))
    assert not marker.exists()


def test_quickstart_still_runs_beside_a_module_retirement_without_readme(tmp_path):
    """docs/start/automation.md:89: a module retirement needs no `readme`, so the other checks run."""
    module = {key: value for key, value in _entry(tmp_path, scope="module", docs="tensor.html").items() if key != "readme"}
    marker = tmp_path / "quickstart-ran"
    [row] = check_items(_spec(module, quickstart=_quickstart(tmp_path)), tmp_path, 1, "install and quickstart as pasted",
                        runner=_marking_runner(marker))
    assert row["status"] == "PASS"
    assert marker.exists()


@pytest.mark.parametrize("scope", OTHER_SCOPES)
def test_other_scope_values_read_as_a_package_retirement(tmp_path, monkeypatch, scope):
    """docs/start/automation.md:88-89: any other `scope`, or none, is read as a package retirement."""
    _, plain = _release_check(tmp_path, monkeypatch, _spec(_entry(tmp_path)), _runner([]), tmp_path / "plain.json")
    exit_code, out = _release_check(tmp_path, monkeypatch, _spec(_entry(tmp_path, scope=scope)), _runner([]))
    assert exit_code == 1
    rows = _action2(load_artifact("release_check", out))
    assert rows == _action2(load_artifact("release_check", plain))
    assert list(rows) == ["dpctl PyPI status", "dpctl readme banner", "dpctl docs banner", "dpctl import warning"]


@pytest.mark.parametrize("scope", [*OTHER_SCOPES, "package", "module"])
def test_every_scope_value_is_a_valid_v1_spec(tmp_path, scope):
    """AGENTS.md:139-140: a schema version is edited in place only to widen it, so v1 takes any `scope` it took before."""
    specfile = tmp_path / "spec.json"
    specfile.write_text(json.dumps({**_spec({**DPCTL, "scope": scope}), "schema_version": "release_check_spec.v1"}),
                        encoding="utf-8")
    assert load_artifact("release_check_spec", specfile)["retirements"][0]["scope"] == scope


def test_two_retired_modules_of_one_package_are_selected_apart(tmp_path):
    """docs/start/automation.md:85-86: module retirements are named after the `module`."""
    tensor = _entry(tmp_path, scope="module", docs="tensor.html")
    memory = {**tensor, "module": "dpctl.memory"}
    calls = []
    names = [row["item"] for row in checks(_spec(tensor, memory), tmp_path, runner=_runner(calls))["items"]
             if row["action"] == 2]
    assert names == ["dpctl.tensor docs banner", "dpctl.tensor import warning",
                     "dpctl.memory docs banner", "dpctl.memory import warning"]
    calls.clear()
    [row] = check_items(_spec(tensor, memory), tmp_path, 2, "dpctl.tensor import warning", runner=_runner(calls))
    assert (row["item"], row["status"]) == ("dpctl.tensor import warning", "PASS")
    assert [argv[-1] for argv in calls if "-W" in argv] == ["dpctl.tensor"]


def test_declared_sources_skip_only_readme_and_simple_api_of_a_module_retirement():
    """docs/start/automation.md:87-88: only a module retirement's `readme` and `simple_api` are not evidence inputs."""
    module = {**DPCTL, "scope": "module", "simple_api": "simple.json"}
    package = {**DPCTL, "simple_api": "simple.json"}
    bare = {"package": "dpctl", "module": "dpctl.tensor", "docs": "bare.html"}
    spec = {"retirements": [module, package, bare],
            "listings": [{"scope": "module", "source": "listing.md"}],
            "pages": [{"scope": "module", "source": "page.md", "markdown": "page-md.md"}]}
    assert list(release_sources.declared_sources(spec)) == [
        ("retirements/0/docs", DPCTL["docs"]),
        ("retirements/1/readme", DPCTL["readme"]), ("retirements/1/docs", DPCTL["docs"]),
        ("retirements/1/simple_api", "simple.json"),
        ("retirements/2/docs", "bare.html"),
        ("listings/0/source", "listing.md"),
        ("pages/0/source", "page.md"), ("pages/0/markdown", "page-md.md")]


def test_module_retirement_takes_the_published_entry(tmp_path):
    """docs/start/automation.md:84-87: the published dpctl entry, as a module retirement, is a valid spec."""
    specfile = tmp_path / "spec.json"
    specfile.write_text(json.dumps({**_spec({**DPCTL, "scope": "module"}), "schema_version": "release_check_spec.v1"}),
                        encoding="utf-8")
    spec = load_artifact("release_check_spec", specfile)
    calls = []
    [row] = check_items(spec, tmp_path, 2, "dpctl.tensor import warning", runner=_runner(calls))
    assert row == {"action": 2, "item": "dpctl.tensor import warning", "status": "PASS"}
    with pytest.raises(InputError, match="no matching item"):
        check_items(spec, tmp_path, 2, "dpctl readme banner", runner=_runner(calls))
