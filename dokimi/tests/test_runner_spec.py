# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for runtime spec validation and golden_manifest enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.runner.spec import (
    DocSelectionError,
    SpecValidationError,
    is_full_spec,
    load_spec,
    select_docs,
    validate_spec,
)
from tests import deep_yaml

REAL_SPEC = Path(__file__).resolve().parents[1] / "benchmarks" / "spec.v1.yaml"


def test_real_spec_validates():
    """The shipped spec must satisfy its own schema (catches schema/spec drift)."""
    spec = load_spec(REAL_SPEC)
    validate_spec(spec)  # must not raise
    assert is_full_spec(spec)


def test_full_spec_invalid_enum_raises():
    spec = load_spec(REAL_SPEC)
    spec["mode"] = "not_a_real_mode"
    with pytest.raises(SpecValidationError, match="validation failed"):
        validate_spec(spec)


def test_full_spec_extra_property_raises():
    spec = load_spec(REAL_SPEC)
    spec["surprise"] = True
    with pytest.raises(SpecValidationError):
        validate_spec(spec)


def test_load_spec_validates_full_spec(tmp_path):
    """A spec that declares version:1 but is broken must fail on load."""
    bad = tmp_path / "spec.yaml"
    bad.write_text("version: 1\nname: x\n")  # missing required v1 fields
    with pytest.raises(SpecValidationError):
        load_spec(bad)


def test_load_spec_skips_minimal_spec(tmp_path):
    """Minimal/legacy specs (no version/manifest) are not schema-validated."""
    minimal = tmp_path / "spec.yaml"
    minimal.write_text("weights:\n  coverage: 1.0\nmetrics: {}\n")
    spec = load_spec(minimal)
    assert not is_full_spec(spec)


@pytest.mark.parametrize("text", ["version: 2026-99-99\n", deep_yaml.OPEN], ids=["bad-date", "deep"])
def test_schema_check_names_a_spec_whose_yaml_does_not_load(tmp_path, capsys, text):
    from dokimi import schema_check

    bad = tmp_path / "spec.yaml"
    bad.write_text(text)
    assert schema_check.main([str(bad)]) == 1
    assert f"Invalid YAML in spec file: {bad}: " in capsys.readouterr().err


def _make_docs(root: Path) -> None:
    (root / "docs").mkdir()
    (root / "docs" / "a.md").write_text("a")
    (root / "docs" / "b.md").write_text("b")
    (root / "docs" / "archive").mkdir()
    (root / "docs" / "archive" / "old.md").write_text("old")


def test_select_docs_include_exclude(tmp_path):
    _make_docs(tmp_path)
    manifest = {
        "include": ["docs/**/*.md"],
        "exclude": ["docs/archive/**"],
        "min_docs": 1,
        "max_docs": 10,
    }
    docs = select_docs(tmp_path, manifest)
    names = sorted(p.name for p in docs)
    assert names == ["a.md", "b.md"]  # archive/old.md excluded


def test_select_docs_min_docs_violation(tmp_path):
    _make_docs(tmp_path)
    manifest = {"include": ["docs/**/*.md"], "exclude": ["docs/archive/**"], "min_docs": 5, "max_docs": 10}
    with pytest.raises(ValueError, match="min_docs"):
        select_docs(tmp_path, manifest)


def _min_docs_manifest(n=10):
    return {"include": ["docs/**/*.md"], "exclude": [], "min_docs": n}


def test_select_docs_min_docs_names_a_skipped_symlinked_file(tmp_path):
    """#1307: a link to a file outside the root is skipped; the refusal says so instead of leaving a mystery."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "d1.md").write_text("d")
    outside = tmp_path.parent / (tmp_path.name + "_outside.md")
    outside.write_text("o")
    (tmp_path / "docs" / "ten.md").symlink_to(outside)
    with pytest.raises(ValueError, match=r"1 symlinked file\(s\) skipped, e\.g\. docs/ten\.md"):
        select_docs(tmp_path, _min_docs_manifest(3))


def test_select_docs_min_docs_does_not_blame_an_excluded_symlinked_file(tmp_path):
    (tmp_path / "docs").mkdir()
    outside = tmp_path.parent / (tmp_path.name + "_outside.md")
    outside.write_text("o")
    (tmp_path / "docs" / "ignored.md").symlink_to(outside)
    manifest = {"include": ["docs/**/*.md"], "exclude": ["docs/ignored.md"], "min_docs": 1}
    with pytest.raises(ValueError, match="min_docs=1") as exc:
        select_docs(tmp_path, manifest)
    assert "symlink" not in str(exc.value)


def test_select_docs_min_docs_names_a_symlinked_docs_directory(tmp_path):
    root, real = tmp_path / "root", tmp_path / "real"
    root.mkdir()
    real.mkdir()
    (real / "a.md").write_text("a")
    (root / "docs").symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="docs is a symlink"):
        select_docs(root, _min_docs_manifest(1))


@pytest.mark.parametrize("link, include", [("docs", "**/*.md"), ("docs/imported", "docs/**/*.md")])
def test_select_docs_min_docs_names_a_symlinked_directory_under_a_wildcard(tmp_path, link, include):
    """#1307: a directory link found while expanding ``**`` is skipped; the refusal names it."""
    root, real = tmp_path / "root", tmp_path / "real"
    root.mkdir()
    real.mkdir()
    (real / "a.md").write_text("a")
    (root / link).parent.mkdir(parents=True, exist_ok=True)
    (root / link).symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match=rf"{link} is a symlink") as exc:
        select_docs(root, {"include": [include], "exclude": [], "min_docs": 10})
    assert "matched 0" in str(exc.value)


def _link_layout(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "a.md").write_text("a")
    return root, outside


def test_select_docs_min_docs_names_an_outside_link_below_an_inside_alias(tmp_path):
    """A link inside ``docs -> real`` that leaves the root is still named."""
    root, outside = _link_layout(tmp_path)
    (root / "real").mkdir()
    (root / "real" / "imported").symlink_to(outside, target_is_directory=True)
    (root / "docs").symlink_to(root / "real", target_is_directory=True)
    with pytest.raises(ValueError, match="docs/imported is a symlink"):
        select_docs(root, _min_docs_manifest())


@pytest.mark.parametrize("include, exclude", [
    (["docs/release-*/**/*.md"], []),
    (["docs/**/*.md"], ["docs/unrelated/**"]),
])
def test_select_docs_min_docs_ignores_links_on_branches_that_cannot_match(tmp_path, include, exclude):
    root, outside = _link_layout(tmp_path)
    (root / "docs" / "release-1").mkdir(parents=True)
    (root / "docs" / "unrelated").mkdir()
    (root / "docs" / "unrelated" / "x").symlink_to(outside, target_is_directory=True)
    (root / "docs" / "release-1" / "y").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="min_docs") as exc:
        select_docs(root, {"include": include, "exclude": exclude, "min_docs": 10})
    msg = str(exc.value)
    assert "docs/release-1/y is a symlink" in msg
    assert "docs/unrelated/x is a symlink" not in msg


def test_select_docs_min_docs_does_not_blame_an_excluded_symlinked_include_directory(tmp_path):
    root, outside = _link_layout(tmp_path)
    (root / "docs").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="min_docs=1") as exc:
        select_docs(root, {"include": ["docs/**/*.md"], "exclude": ["docs/**"], "min_docs": 1})
    assert "symlink" not in str(exc.value)


def test_select_docs_min_docs_does_not_blame_a_symlink_that_stays_inside_the_root(tmp_path):
    """#1307: a link whose target is under the root is followed, so the refusal must not say its files were skipped."""
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "a.md").write_text("a")
    (tmp_path / "docs").symlink_to(tmp_path / "real", target_is_directory=True)
    with pytest.raises(ValueError, match="matched 1 document") as exc:
        select_docs(tmp_path, {"include": ["docs/**/*.md"], "exclude": [], "min_docs": 2})
    assert "symlink" not in str(exc.value)


def test_select_docs_min_docs_without_symlinks_has_no_note(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("a")
    with pytest.raises(ValueError, match="min_docs=10") as exc:
        select_docs(tmp_path, _min_docs_manifest())
    assert "symlink" not in str(exc.value)


def test_select_docs_keeps_a_symlink_that_stays_inside_the_root(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("a")
    (tmp_path / "docs" / "b.md").symlink_to(tmp_path / "docs" / "a.md")
    assert len(select_docs(tmp_path, _min_docs_manifest(2))) == 2


def test_select_docs_max_docs_violation(tmp_path):
    _make_docs(tmp_path)
    manifest = {"include": ["docs/**/*.md"], "exclude": [], "min_docs": 1, "max_docs": 2}
    with pytest.raises(ValueError, match="max_docs"):
        select_docs(tmp_path, manifest)


@pytest.mark.parametrize("rel, pattern, excluded", [
    ("docs/draft.md", "docs/**/draft.md", True),  # ** matches zero directories
    ("docs/a/draft.md", "docs/**/draft.md", True),
    ("docs/a/b/draft.md", "docs/**/draft.md", True),
    ("draft.md", "**/draft.md", True),
    ("a/draft.md", "**/draft.md", True),
    ("docs/keep.md", "docs/**/draft.md", False),
    ("docs/draft.md.keep", "docs/**/draft.md", False),  # the name must match a whole segment
    ("docs/archive", "docs/archive/**", True),
    ("docs/archive/x.md", "docs/archive/**", True),
    ("docs/archived/x.md", "docs/archive/**", False),
    ("docs/archive", "docs/**/archive/**", True),  # the directory itself, under a leading and a trailing **
    ("archive", "**/archive/**", True),
    ("a/archive", "**/archive/**", True),
    ("docs/archived", "docs/**/archive/**", False),
])
def test_exclude_double_star_matches_zero_or_more_directories(rel, pattern, excluded):
    from dokimi.runner.spec import _is_excluded

    assert _is_excluded(rel, [pattern]) is excluded


def test_select_docs_exclude_double_star_drops_a_file_directly_under_the_prefix(tmp_path):
    _make_docs(tmp_path)
    (tmp_path / "docs" / "draft.md").write_text("d")
    (tmp_path / "docs" / "keep.md").write_text("k")
    manifest = {"include": ["docs/**/*.md"], "exclude": ["docs/**/draft.md"], "min_docs": 1}
    assert sorted(p.relative_to(tmp_path).as_posix() for p in select_docs(tmp_path, manifest)) == [
        "docs/a.md", "docs/archive/old.md", "docs/b.md", "docs/keep.md"]


def test_run_benchmark_uses_manifest(tmp_path):
    """run_benchmark must select docs from the manifest, not a fixed docs/ glob."""
    from dokimi.runner.run import run_benchmark

    _make_docs(tmp_path)
    spec = tmp_path / "spec.yaml"
    # Minimal-but-manifested spec: has golden_manifest so manifest path is taken,
    # but no version so schema validation is skipped (keeps the test self-contained).
    spec.write_text(
        "weights:\n  coverage: 0.5\n  freshness_lite: 0.25\n  readability: 0.25\n"
        "metrics:\n  freshness_lite:\n    max_age_days: 365\n  readability:\n    grade_max: 12\n"
        "golden_manifest:\n"
        "  include: ['docs/**/*.md']\n"
        "  exclude: ['docs/archive/**']\n"
        "  min_docs: 1\n  max_docs: 10\n"
    )
    out = run_benchmark(tmp_path, spec)
    # a.md + b.md selected, archive/old.md excluded.
    assert out["summary"]["docs"] == 2


def test_null_example_memory_cap_validates_and_preserves_host_opt_in(monkeypatch):
    from dokimi.metrics.example_runner import ExecutionPolicy, run_example
    from dokimi.process import FakeRunner

    monkeypatch.setattr("dokimi.process.sys.platform", "linux")

    spec = load_spec(REAL_SPEC)
    metric = spec["metrics"]["example_pass_rate"]
    metric["execution"] = {"backend": "subprocess", "mem_mb": None}
    validate_spec(spec)
    runner = FakeRunner()
    policy = ExecutionPolicy.from_config(metric)
    assert policy.mem_mb is None
    result = run_example("python", "print(1)", policy, runner)
    assert result.status == "failed" and "allow_host" in (result.error or "")
    assert runner.calls == []
    metric["execution"]["allow_host"] = True
    run_example("python", "print(1)", ExecutionPolicy.from_config(metric), runner)
    assert runner.calls[0].limits.memory_bytes is None
    metric["execution"]["mem_mb"] = "unlimited"
    with pytest.raises(SpecValidationError, match="mem_mb"):
        validate_spec(spec)


def test_min_docs_error_on_a_looping_docs_link_is_a_selection_error(tmp_path, monkeypatch):
    """A ``docs`` link to itself is the ``min_docs`` error, not a crash: ``Path.resolve`` raises RuntimeError on a
    loop before Python 3.13, which is simulated here so every version runs the case."""
    (tmp_path / "docs").symlink_to("docs")
    real = Path.resolve

    def resolve(self, strict=False):
        if self.name == "docs":
            raise RuntimeError(f"Symlink loop from {self!r}")
        return real(self, strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(DocSelectionError, match="fewer than min_docs=1"):
        select_docs(tmp_path, {"include": ["docs/**/*.md"], "min_docs": 1})
