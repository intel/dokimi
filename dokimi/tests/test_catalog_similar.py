# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`catalog similar` (#424): copies collapse, candidate pairs are filtered, clusters are candidates only."""

from __future__ import annotations

import json
import os
from argparse import Namespace
from pathlib import Path

import numpy as np
import pytest
from scipy import sparse

from dokimi.external import similar, similar_copies, similar_render
from dokimi.external.similar import Unit
from dokimi.files import InputError

PORT_BODY = " ".join(f"Port the fallback wrapper call number {n} to the device queue." for n in range(14))
OTHER_BODY = " ".join(f"Benchmark the serving latency run number {n} with the load generator." for n in range(14))


def _unit(label: str, description: str, body: str = PORT_BODY, domain: str = "") -> Unit:
    return Unit(label=label, name=label.rsplit("/", 1)[-1], description=description, body=body, domain=domain)


def test_exact_copy_collapses_into_its_original():
    units = [_unit("a/one", "Port NumPy code to dpnp. Use when migrating NumPy."),
             _unit("b/copy", "Port NumPy code to dpnp. Use when migrating NumPy.")]
    plan = similar_copies.collapse([u.description for u in units], [u.body for u in units])
    assert plan.rep_of == (0, 0)
    assert plan.kind == ("original", "exact")


def test_near_copy_with_a_few_edited_words_collapses():
    edited = PORT_BODY.replace("call number 3", "call number three", 1)
    descriptions = ["Port NumPy code to dpnp."] * 2
    plan = similar_copies.collapse(descriptions, [PORT_BODY, edited])
    assert plan.rep_of == (0, 0)
    assert plan.kind == ("original", "near")


def test_different_bodies_do_not_collapse():
    plan = similar_copies.collapse(["Port NumPy code.", "Serving latency."], [PORT_BODY, OTHER_BODY])
    assert plan.rep_of == (0, 1)


@pytest.mark.parametrize("body", [
    "Read references/guide.md first.",
    "Read the guide in the references directory before starting and follow the instructions in it to finish the task.",
])
def test_unrelated_skills_with_the_same_body_stay_separate(body):
    units = [_unit("a/pdf", "Convert PDF files to PNG images when asked for page renders", body),
             _unit("b/cloud", "Deploy Kubernetes clusters on AWS using eksctl", body),
             _unit("c/pdf-copy", "Convert PDF files to PNG images when asked for page renders", body)]
    result = similar.similar(units)
    assert result.plan.rep_of == (0, 1, 0)
    assert result.plan.kind == ("original", "original", "exact")


def test_edited_body_can_match_one_description_in_a_shared_body_group():
    descriptions = ["Deploy Kubernetes clusters on AWS using eksctl", "Port NumPy code to dpnp",
                    "Port NumPy code to dpnp on GPUs"]
    edited = PORT_BODY.replace("call number 3", "call number three", 1)
    plan = similar_copies.collapse(descriptions, [PORT_BODY, PORT_BODY, edited])
    assert plan.rep_of == (0, 1, 1)
    assert plan.kind == ("original", "original", "near")


def test_shingle_hashes_of_short_and_empty_bodies():
    memo: dict[str, int] = {}
    assert similar_copies.shingle_hashes("", memo).size == 0
    assert similar_copies.shingle_hashes("three short words", memo).size == 1  # the whole body is one shingle


def test_minhash_confirms_a_pair_only_above_the_jaccard_floor():
    descriptions = ["Port NumPy code"] * 2
    edited = PORT_BODY.replace("call number 3", "call number three", 1)
    assert similar_copies.collapse(descriptions, [PORT_BODY, edited]).rep_of == (0, 0)
    assert similar_copies.collapse(descriptions, [PORT_BODY, OTHER_BODY]).rep_of == (0, 1)


def test_top_k_pairs_is_empty_for_a_single_skill():
    matrix, _ = similar.tfidf(["port numpy code"])
    assert similar.top_k_pairs(matrix, 10, 0.1) == {}


def test_related_pair_with_shared_trigger_forms_a_cluster():
    units = [
        _unit("a/port", "Port NumPy code to dpnp. Use when the user asks to migrate NumPy arrays to dpnp.",
              PORT_BODY + " alpha"),
        _unit("b/port-plus", "Port NumPy code to dpnp on GPUs. Use when the user asks to migrate NumPy arrays.",
              OTHER_BODY),
        _unit("c/bench", "Benchmark serving latency. Use when measuring the throughput of a model server.",
              OTHER_BODY + " beta"),
    ]
    result = similar.similar(units)
    assert [c.representatives for c in result.clusters] == [(0, 1)]
    assert result.clusters[0].top_terms
    assert result.edges[0].shared_triggers


def test_description_match_without_shared_trigger_needs_the_strong_bypass():
    description_a = "Port NumPy code to dpnp on Intel GPUs. Use when migrating arrays."
    description_b = "Port NumPy code to dpnp on Intel GPUs. Handle the wrapper fallback path."
    units = [_unit("a/one", description_a, PORT_BODY + " one"), _unit("b/two", description_b, OTHER_BODY)]
    assert similar.similar(units, cosine_strong=1.01).clusters == ()
    assert len(similar.similar(units, cosine_strong=0.5).edges) == 1


def test_same_domain_drops_cross_domain_pairs():
    units = [
        _unit("x/one", "Port NumPy code to dpnp. Use when the user asks to migrate NumPy arrays.", PORT_BODY, "x"),
        _unit("y/two", "Port NumPy code to dpnp. Use when the user asks to migrate NumPy arrays.", OTHER_BODY, "y"),
    ]
    assert len(similar.similar(units).clusters) == 1
    assert similar.similar(units, same_domain=True).clusters == ()


def test_boilerplate_trigger_words_are_dropped_but_small_catalogs_keep_theirs():
    many = [frozenset({"asks", f"word{i}"}) for i in range(200)]
    cleaned = similar.drop_boilerplate_triggers(many)
    assert all("asks" not in t for t in cleaned) and all(f"word{i}" in t for i, t in enumerate(cleaned))
    few = [frozenset({"asks"}), frozenset({"asks"})]
    assert similar.drop_boilerplate_triggers(few) == few


def test_mutual_top_k_drops_a_hub_only_neighbour():
    base = "Port NumPy code to dpnp. Use when the user asks to migrate NumPy arrays."
    units = [_unit(f"s/{i}", base + f" variant {i}", OTHER_BODY + f" {i}") for i in range(3)]
    units.append(_unit("s/hub", base + " hub", PORT_BODY))
    matrix, _ = similar.tfidf([u.description for u in units])
    one_way = similar.top_k_pairs(matrix, 1, 0.1)
    assert set(one_way) == {(0, 1), (0, 2), (0, 3)}  # the hub (3) and skill 0 are each other's nearest
    assert set(similar.top_k_pairs(matrix, 1, 0.1, mutual=True)) == {(0, 1)}


def test_result_is_deterministic():
    units = [_unit(f"s/{i}", "Port NumPy code to dpnp. Use when the user asks to migrate arrays.", OTHER_BODY + str(i))
             for i in range(4)]
    first = similar_render.to_dict(similar.similar(units))
    second = similar_render.to_dict(similar.similar(units))
    first.pop("seconds")
    second.pop("seconds")
    assert first == second


def test_payload_and_markdown_render_copies_and_clusters():
    units = [_unit("a/one", "Port NumPy code to dpnp. Use when the user asks to migrate arrays.", PORT_BODY),
             _unit("b/copy", "Port NumPy code to dpnp. Use when the user asks to migrate arrays.", PORT_BODY),
             _unit("c/two", "Port NumPy code to dpnp. Use when the user asks to migrate arrays.", OTHER_BODY)]
    result = similar.similar(units)
    payload = similar_render.to_dict(result)
    assert payload["schema_version"] == similar_render.SCHEMA
    assert payload["counts"]["exact_copies"] == 1
    assert payload["duplicate_groups"] == [{"representative": "a/one", "copies": [{"label": "b/copy", "kind": "exact"}]}]
    assert payload["clusters"][0]["size"] == 2
    assert "| 1 | 2 | 1 |" in similar_render.to_markdown(result)
    json.dumps(payload)  # serialisable as it is


def test_empty_catalog_has_no_clusters():
    result = similar.similar([])
    assert result.clusters == () and result.edges == ()


def test_cli_writes_sidecars_and_refuses_an_unreadable_root(tmp_path: Path):
    from dokimi.artifacts import load_artifact
    from dokimi.commands.catalog_similar import SIMILAR_JSON, SIMILAR_MD, cmd_catalog_similar
    from dokimi.files import InputError

    root = tmp_path / "catalog"
    for name, desc, body in (("port-a", "Port NumPy code to dpnp. Use when the user asks to migrate arrays.", PORT_BODY),
                             ("port-b", "Port NumPy code to dpnp on GPUs. Use when the user asks to migrate arrays.", OTHER_BODY)):
        (root / "skills" / name).mkdir(parents=True)
        (root / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n",
                                                         encoding="utf-8")
    out = tmp_path / "out"
    args = Namespace(root=str(root), top_k=10, same_domain=False, skip_unloadable=False, out=str(out))
    cmd_catalog_similar(args)
    payload = load_artifact("catalog_similar", out / SIMILAR_JSON)
    assert payload["counts"]["units"] == 2
    assert (out / SIMILAR_MD).read_text(encoding="utf-8").startswith("# Similar skills")
    with pytest.raises(InputError):
        cmd_catalog_similar(Namespace(root=str(tmp_path / "missing" / "deeper"), top_k=10, same_domain=False,
                                      skip_unloadable=False, out=None))


def test_cosine_rejects_zero_vectors_without_nan():
    matrix, _ = similar.tfidf(["the and of", "port numpy"])  # the first has no content word
    assert np.isfinite(matrix.toarray()).all()


def _write_skill(root: Path, name: str, body: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Port NumPy code to dpnp.\n---\n{body}\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize(("original", "mirror"), [("port", "plugin/port"), (".", "-port")])
def test_cli_reports_mirrors_within_the_catalog(tmp_path: Path, original, mirror):
    from dokimi.commands.catalog_similar import cmd_catalog_similar

    root = tmp_path / "catalog"
    for location in (original, mirror, "template/port", "node_modules/port"):
        _write_skill(root / location, "port", PORT_BODY)
    out = tmp_path / "out"
    cmd_catalog_similar(Namespace(root=str(root), top_k=10, same_domain=False, skip_unloadable=False, out=str(out)))
    payload = json.loads((out / "similar.json").read_text(encoding="utf-8"))
    assert payload["counts"]["units"] == 2
    assert payload["duplicate_groups"] == [
        {"representative": original, "copies": [{"label": mirror, "kind": "exact"}]},
    ]


@pytest.mark.parametrize(
    "skill",
    [
        b"---\nname: broken\ndescription: [missing closer\n---\n",
        b"---\nname: broken\ndescription: []\n---\n",
        b"---\nname: broken\ndescription: \xff\n---\n",
    ],
    ids=["yaml", "description-type", "utf8"],
)
def test_cli_reports_invalid_catalog_skill_as_bad_input(tmp_path: Path, monkeypatch, capsys, skill):
    from dokimi.cli import main

    (tmp_path / "SKILL.md").write_bytes(skill)
    monkeypatch.setattr("sys.argv", ["dokimi", "catalog", "similar", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2  # docs/quickstart.md, Exit codes
    stderr = capsys.readouterr().err
    assert "cannot read the catalog" in stderr
    assert "Traceback" not in stderr


def _run_similar(monkeypatch, *argv: str) -> None:
    from dokimi.cli import main

    monkeypatch.setattr("sys.argv", ["dokimi", "catalog", "similar", *argv])
    main()


def test_cli_skip_unloadable_names_the_skill_and_compares_the_rest(tmp_path: Path, monkeypatch, capsys):
    from dokimi.artifacts import load_artifact

    root, out = tmp_path / "catalog", tmp_path / "out"
    for location in ("a/port", "b/port"):
        _write_skill(root / location, "port", PORT_BODY)
    (root / "broken").mkdir()
    (root / "broken" / "SKILL.md").write_text("no frontmatter\n", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        _run_similar(monkeypatch, str(root))
    assert exc.value.code == 2  # docs/quickstart.md, Exit codes
    err = capsys.readouterr().err
    assert f"under {root}: broken: " in err and "--skip-unloadable" in err

    _run_similar(monkeypatch, str(root), "--skip-unloadable", "--out", str(out))
    captured = capsys.readouterr()
    assert "skipped broken: " in captured.err
    assert "in none of these counts: 1." in captured.out
    payload = load_artifact("catalog_similar", out / "similar.json")
    assert payload["counts"]["units"] == 2 and payload["counts"]["exact_copies"] == 1
    assert [row["label"] for row in payload["skipped"]] == ["broken"]
    reason = payload["skipped"][0]["reason"]
    assert "frontmatter" in reason and str(tmp_path) not in reason


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads any file")
def test_cli_skip_unloadable_covers_a_skill_file_that_cannot_be_read(tmp_path: Path, monkeypatch, capsys):
    _write_skill(tmp_path / "good", "good", PORT_BODY)
    _write_skill(tmp_path / "locked", "locked", PORT_BODY)
    (tmp_path / "locked" / "SKILL.md").chmod(0)
    _run_similar(monkeypatch, str(tmp_path), "--skip-unloadable")
    assert "skipped locked: " in capsys.readouterr().err


def test_cli_skip_unloadable_reason_of_an_os_error_keeps_no_root(tmp_path: Path, monkeypatch, capsys):
    from dokimi.skills import loader

    # a backslash in the root, as on Windows: str() of the error doubles it in its repr() of the filename
    root = tmp_path / ("cata\\log" if os.sep == "/" else "catalog")
    _write_skill(root / "good", "good", PORT_BODY)
    _write_skill(root / "locked", "locked", PORT_BODY)
    real_load = loader.load_skill

    def load_skill(path):
        if Path(path).parent.name == "locked":
            raise PermissionError(13, "Permission denied", str(path))
        return real_load(path)

    monkeypatch.setattr(loader, "load_skill", load_skill)
    _run_similar(monkeypatch, str(root), "--skip-unloadable")
    line = next(line for line in capsys.readouterr().err.splitlines() if line.startswith("skipped "))
    assert line == "skipped locked: Permission denied: locked/SKILL.md"


def test_cli_reason_keeps_text_that_contains_the_root(tmp_path: Path, monkeypatch, capsys):
    _write_skill(tmp_path / "s" / "good", "good", PORT_BODY)
    (tmp_path / "s" / "SKILL.md").write_text("---\nname: docs/x\n---\nBody.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _run_similar(monkeypatch, "s", "--skip-unloadable")
    line = next(line for line in capsys.readouterr().err.splitlines() if line.startswith("skipped "))
    assert line.startswith("skipped .: Skill 'docs/x' (SKILL.md) is missing a 'description'")


def test_cli_reason_keeps_its_words_when_the_root_is_the_broken_skill(tmp_path: Path, monkeypatch, capsys):
    (tmp_path / "skill").mkdir()
    (tmp_path / "skill" / "SKILL.md").write_text("---\nname: skill\n---\nBody.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        _run_similar(monkeypatch, "skill", "--skip-unloadable")
    line = capsys.readouterr().err.splitlines()[0]
    assert "(SKILL.md)" in line and "the skill's trigger hint" in line


def test_cli_out_never_replaces_a_skipped_skill_file(tmp_path: Path, monkeypatch):
    root, out = tmp_path / "catalog", tmp_path / "out"
    _write_skill(root / "good", "good", PORT_BODY)
    (root / "broken").mkdir()
    broken = root / "broken" / "SKILL.md"
    broken.write_text("no frontmatter\n", encoding="utf-8")
    out.mkdir()
    os.link(broken, out / "similar.json")
    with pytest.raises(SystemExit) as exc:
        _run_similar(monkeypatch, str(root), "--skip-unloadable", "--out", str(out))
    assert exc.value.code == 2  # docs/quickstart.md, Exit codes
    assert broken.read_text(encoding="utf-8") == "no frontmatter\n"


def test_cli_skip_unloadable_is_bad_input_when_no_skill_loads(tmp_path: Path, monkeypatch, capsys):
    (tmp_path / "SKILL.md").write_text("no frontmatter\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _run_similar(monkeypatch, str(tmp_path), "--skip-unloadable")
    assert exc.value.code == 2  # docs/quickstart.md, Exit codes
    assert "no skill in it loads" in capsys.readouterr().err


def test_cli_uses_distinct_labels_for_root_and_child_skills(tmp_path: Path):
    from dokimi.commands.catalog_similar import cmd_catalog_similar

    root = tmp_path / "catalog"
    _write_skill(root, "port", PORT_BODY)
    _write_skill(root / "port", "port", OTHER_BODY)
    out = tmp_path / "out"
    cmd_catalog_similar(Namespace(root=str(root), top_k=10, same_domain=False, skip_unloadable=False, out=str(out)))
    payload = json.loads((out / "similar.json").read_text(encoding="utf-8"))
    assert [(edge["a"], edge["b"]) for edge in payload["edges"]] == [(".", "port")]
    assert [(member["label"], member["name"]) for member in payload["clusters"][0]["members"]] == [
        (".", "port"), ("port", "port"),
    ]


def test_cli_same_domain_uses_the_first_path_segment(tmp_path: Path):
    from dokimi.commands.catalog_similar import cmd_catalog_similar

    root = tmp_path / "catalog"
    _write_skill(root / "x", "one", PORT_BODY)
    _write_skill(root / "x" / "child", "child", "Unrelated training progress and validation metrics.")
    _write_skill(root / "y", "two", OTHER_BODY)
    out = tmp_path / "out"
    cmd_catalog_similar(Namespace(root=str(root), top_k=10, same_domain=True, skip_unloadable=False, out=str(out)))
    payload = json.loads((out / "similar.json").read_text(encoding="utf-8"))
    assert [(edge["a"], edge["b"]) for edge in payload["edges"]] == [("x", "x/child")]


@pytest.mark.parametrize("sidecar", ["similar.json", "similar.md"])
def test_cli_reports_conflicting_output_path_as_bad_input(tmp_path: Path, monkeypatch, capsys, sidecar):
    from dokimi.cli import main

    root = tmp_path / "catalog"
    _write_skill(root, "port", PORT_BODY)
    out = tmp_path / "out"
    (out / sidecar).mkdir(parents=True)
    monkeypatch.setattr("sys.argv", ["dokimi", "catalog", "similar", str(root), "--out", str(out)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2  # docs/quickstart.md, Exit codes
    stderr = capsys.readouterr().err
    assert sidecar in stderr and "Traceback" not in stderr
    assert sorted(p.name for p in out.iterdir()) == [sidecar]


def test_exact_copy_of_a_near_copy_is_near_to_the_reported_representative():
    edited = PORT_BODY.replace("call number 3", "call number three", 1)
    descriptions = ["Port NumPy code.", "Port NumPy code to dpnp.", "Port NumPy code to dpnp."]
    plan = similar_copies.collapse(descriptions, [PORT_BODY, edited, edited])
    assert plan.rep_of == (0, 0, 0)
    assert plan.kind == ("original", "near", "near")


def test_exact_copy_keys_keep_the_description_and_body_separate():
    plan = similar_copies.collapse(["Move arrays", "Move"], ["to dpnp", "arrays to dpnp"])
    assert plan.rep_of == (0, 1)


def test_body_copies_with_distinct_descriptions_enter_lsh_once(monkeypatch):
    original_pairs = similar_copies._candidate_pairs
    candidate_counts = []

    def count_candidates(signatures):
        candidate_counts.append(len(signatures))
        return original_pairs(signatures)

    monkeypatch.setattr(similar_copies, "_candidate_pairs", count_candidates)
    descriptions = [f"Port NumPy code, variant {i}." for i in range(32)]
    bodies = [PORT_BODY.upper(), PORT_BODY.replace(" ", "  "), *([PORT_BODY] * 30)]
    plan = similar_copies.collapse(descriptions, bodies)
    assert candidate_counts == [1]
    assert plan.rep_of == (0,) * len(bodies)
    assert plan.kind == ("original",) + ("near",) * (len(bodies) - 1)


def test_connected_descriptions_skip_redundant_overlap_checks(monkeypatch):
    original_jaccard = similar_copies._description_jaccard
    comparisons = []

    def count_comparisons(left, right):
        comparisons.append((left, right))
        return original_jaccard(left, right)

    monkeypatch.setattr(similar_copies, "_description_jaccard", count_comparisons)
    variants = ["classic", "compact", "complete", "current", "portable", "standard"]
    descriptions = [f"Port NumPy arrays to the device with the {variant} wrapper" for variant in variants]
    plan = similar_copies.collapse(descriptions, [PORT_BODY] * len(descriptions))
    assert plan.rep_of == (0,) * len(descriptions)
    assert len(comparisons) == len(descriptions) - 1


def test_shared_boilerplate_skips_disjoint_description_pairs(monkeypatch):
    def unexpected_comparison(left, right):
        pytest.fail(f"Disjoint descriptions reached Jaccard: {left}, {right}")

    monkeypatch.setattr(similar_copies, "_description_jaccard", unexpected_comparison)
    descriptions = ["Convert PDF", "Deploy Kubernetes", "Forecast Inventory"]
    plan = similar_copies.collapse(descriptions, [PORT_BODY] * len(descriptions))
    assert plan.rep_of == (0, 1, 2)


def test_description_jaccard_cutoff_is_inclusive():
    descriptions = ["Port NumPy code", "Port NumPy code dpnp gpus arrays"]
    assert similar_copies.collapse(descriptions, [PORT_BODY] * 2).rep_of == (0, 0)


def test_neighbour_search_and_trigger_frequencies_use_only_representatives():
    first = _unit("a/one", "Port NumPy code to dpnp. Use when the user asks to migrate NumPy arrays.")
    final = _unit("c/two", "Port NumPy code to dpnp on GPUs. Use when the user asks to migrate arrays.", OTHER_BODY)
    copies = [_unit(f"b/copy-{i}", first.description) for i in range(12)]
    baseline = similar.similar([first, final])
    result = similar.similar([first, *copies, final])
    assert len(baseline.edges) == len(result.edges) == 1
    edge = result.edges[0]
    assert (edge.a, edge.b) == (0, len(copies) + 1)
    assert edge.cosine == baseline.edges[0].cosine
    assert edge.trigger_jaccard == baseline.edges[0].trigger_jaccard > 0
    assert edge.shared_triggers == baseline.edges[0].shared_triggers
    assert result.clusters[0].representatives == (edge.a, edge.b)
    assert result.clusters[0].members == tuple(range(len(copies) + 2))
    assert result.clusters[0].top_terms == baseline.clusters[0].top_terms


def test_cli_refuses_a_json_sidecar_linked_to_a_catalog_skill(tmp_path: Path, monkeypatch, capsys):
    from dokimi.cli import main

    root = tmp_path / "catalog"
    _write_skill(root, "port", PORT_BODY)
    source = root / "SKILL.md"
    original = source.read_bytes()
    out = tmp_path / "out"
    out.mkdir()
    (out / "similar.json").hardlink_to(source)
    monkeypatch.setattr("sys.argv", ["dokimi", "catalog", "similar", str(root), "--out", str(out)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "would overwrite or remove catalog skill input" in capsys.readouterr().err
    assert source.read_bytes() == original
    assert not (out / "similar.md").exists()


def test_cluster_max_cosine_visits_edges_twice_even_with_many_components():
    class CountingEdges(list):
        visits = 0

        def __iter__(self):
            for edge in super().__iter__():
                self.visits += 1
                yield edge

    units = [_unit(f"s{i}", "profile system resources") for i in range(6)]
    matrix, terms = similar.tfidf([unit.description for unit in units])
    plan = similar_copies.CopyPlan(tuple(range(len(units))), ("original",) * len(units))
    edges = CountingEdges([
        similar.Edge(0, 1, 0.4, 0, ()), similar.Edge(1, 2, 0.7, 0, ()),
        similar.Edge(3, 4, 0.5, 0, ()),
    ])
    clusters = similar._clusters(units, edges, list(range(len(units))), plan, matrix, terms)
    assert [cluster.max_cosine for cluster in clusters] == [0.7, 0.5]
    assert edges.visits == 2 * len(edges)


def _chain(cosines: list[list[float]]):
    """Rows whose pairwise cosines are *cosines* (a positive definite matrix with a unit diagonal)."""
    return sparse.csr_matrix(np.linalg.cholesky(np.asarray(cosines)))


def _cluster_reps(matrix, edges):
    n = matrix.shape[0]
    units = [_unit(f"s{i}", "text") for i in range(n)]
    plan = similar_copies.CopyPlan(tuple(range(n)), ("original",) * n)
    accepted = [similar.Edge(a, b, float((matrix[a] @ matrix[b].T).toarray()[0, 0]), 0, ()) for a, b in edges]
    clusters = similar._clusters(units, accepted, list(range(n)), plan, matrix, [""] * matrix.shape[1])
    return [(c.representatives, round(c.max_cosine, 6)) for c in clusters]


def test_average_linkage_splits_a_chain_at_its_weak_link():
    matrix = _chain([[1, .6, 0, 0], [.6, 1, .3, 0], [0, .3, 1, .6], [0, 0, .6, 1]])
    assert _cluster_reps(matrix, [(0, 1), (1, 2), (2, 3)]) == [((0, 1), 0.6), ((2, 3), 0.6)]


def test_average_linkage_counts_the_cosine_of_pairs_that_were_not_accepted():
    # A family of four linked only as a chain: every other pair is as close, so it stays one cluster.
    matrix = _chain([[1, .4, .4, .4], [.4, 1, .4, .4], [.4, .4, 1, .4], [.4, .4, .4, 1]])
    assert _cluster_reps(matrix, [(0, 1), (1, 2), (2, 3)]) == [((0, 1, 2, 3), 0.4)]


def test_average_linkage_drops_a_group_without_an_accepted_pair():
    # 0 and 2 are the closest pair but were not accepted; 1 links to both too weakly to join them.
    matrix = _chain([[1, .3, .9], [.3, 1, .1], [.9, .1, 1]])
    assert _cluster_reps(matrix, [(0, 1), (1, 2)]) == []


def test_average_linkage_keeps_only_members_with_an_accepted_pair_in_the_group():
    matrix = _chain([
        [1, .6, .6, .5, .3],
        [.6, 1, .6, .5, 0],
        [.6, .6, 1, .5, 0],
        [.5, .5, .5, 1, .3],
        [.3, 0, 0, .3, 1],
    ])
    assert _cluster_reps(matrix, [(0, 1), (1, 2), (3, 4), (0, 4)]) == [((0, 1, 2), 0.6)]


def test_average_linkage_guards_a_large_connected_component_before_allocating(monkeypatch):
    count = 4097
    units = [_unit(f"s{i}", "text") for i in range(count)]
    rep_ids = list(range(count))
    plan = similar_copies.CopyPlan(tuple(rep_ids), ("original",) * count)
    edges = [similar.Edge(i, i + 1, 0.4, 0, ()) for i in range(count - 1)]
    matrix = sparse.eye(count, format="csr")

    def reject_dense(*args, **kwargs):
        pytest.fail("attempted a dense allocation for an oversized component")

    monkeypatch.setattr(sparse.csr_matrix, "toarray", reject_dense)
    with pytest.raises(InputError, match=r"4097 representatives.*4096.*partition"):
        similar._clusters(units, edges, rep_ids, plan, matrix, [])


def test_link_min_is_recorded_and_changes_the_split():
    shared = "Port NumPy arrays to dpnp. Use when migrating NumPy arrays."
    units = [_unit(f"s/{extra}", f"{shared} {extra}", f"{extra} " * 20) for extra in ("alpha", "beta", "gamma")]
    joined = similar.similar(units)
    assert joined.params["link_min"] == similar.LINK_MIN and [len(c.members) for c in joined.clusters] == [3]
    assert similar.similar(units, link_min=0.999).clusters == ()


def test_a_file_saved_before_link_min_still_validates():
    from dokimi.artifacts import validate_artifact

    fixture = Path(__file__).parent / "fixtures" / "artifacts" / "catalog_similar.v1.json"
    old = json.loads(fixture.read_text(encoding="utf-8"))
    del old["params"]["link_min"]
    validate_artifact("catalog_similar", old)
