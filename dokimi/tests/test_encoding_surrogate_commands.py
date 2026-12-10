# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Five commands take a lone surrogate (a name that is not UTF-8, a ``"\\ud800"`` escape) and do not exit 5 (#1617).

A hash of the text encodes with ``surrogatepass``, so the digest of valid text keeps its value; a
written report says ``?``; a profile that holds one is refused when it loads.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import dokimi.commands.novelty_retest  # noqa: F401  # bound to the real save_artifact now, not to a patch of another test
from dokimi.cli import build_parser
from dokimi.novelty.atoms import Atom, save_atoms
from dokimi.novelty.spans import segment
from dokimi.opportunities import Opportunity
from dokimi.repos.harness_profile import ProfileError, load_profile
from tests.cli_refusal import refusal


def _run(*argv: str) -> None:
    args = build_parser().parse_args(list(argv))
    args.func(args)


def _opportunity(target: str = "AGENTS.md", **fields) -> Opportunity:
    return Opportunity(kind="repo-claim", title="t", why="w", next_action="n", target=target,
                       impact=0.5, effort="low", **fields)


def test_an_opportunity_key_is_a_digest_for_a_target_with_a_lone_surrogate():
    """#1617, `report opportunities` row."""
    assert _opportunity().source_key == "991d9233259f5640"  # the value main gives; valid text keeps it
    assert _opportunity(identity="id", identity_target="x.md").source_key == "364e0f3751016560"
    key = _opportunity("a\udcff.txt").source_key
    assert re.fullmatch(r"[0-9a-f]{16}", key)
    assert key != _opportunity("a?.txt").source_key


@pytest.mark.skipif(os.name == "nt", reason="a file name that is not UTF-8 needs a POSIX file system")
def test_report_opportunities_reads_a_file_whose_name_is_not_utf8(tmp_path):
    """#1617, `report opportunities` row: a file named a\\xff.txt."""
    path = Path(os.fsdecode(os.fsencode(tmp_path) + b"/a\xff.txt"))
    path.write_text("# t\n\n> s\n\n- [a](https://example.com/a): d\n", encoding="utf-8")
    cli = Path(__file__).resolve().parent.parent / "cli.py"
    proc = subprocess.run([sys.executable, str(cli), "report", "opportunities", str(path)],
                          capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert b"when to use" in proc.stdout


def test_skill_shorten_lexical_only_writes_a_lone_surrogate_of_a_span_as_a_question_mark(tmp_path, capsys):
    """#1617, `content shorten --lexical-only` row."""
    skill = tmp_path / "sk"
    skill.mkdir()
    body = "# H\n\nDo not enable the legacy driver.\n\nUse the new driver.\n"
    (skill / "SKILL.md").write_text(f"---\nname: s\ndescription: d\n---\n\n{body}", encoding="utf-8")
    spans = segment(body)
    atoms = [Atom(statement="Do not enable the legacy driver.", question="Should I enable the legacy driver?",
                  answer="No", span_ids=(spans[1].id,))]
    spans[1].atom_ids = [atoms[0].id]
    save_atoms(atoms, spans, tmp_path / "atoms.json", extractor="e", cap=None)
    doc = json.loads((tmp_path / "atoms.json").read_text(encoding="utf-8"))
    doc["spans"][1]["text"] = "Do not enable the legacy driver \ud800."
    (tmp_path / "bad.json").write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "short.md"
    with refusal() as exit_info:
        _run("content", "shorten", "--artifact", f"skill:{skill}", "--atoms", str(tmp_path / "bad.json"),
             "--lexical-only", "--out", str(out))
    assert exit_info.code == 0
    text = out.read_text(encoding="utf-8")
    assert "Do not enable the legacy driver ?." in text
    assert "OK Wrote candidate" in capsys.readouterr().out


def _retest_runs(root: Path, name: str, seed: int, column: int, ref_suffix: str) -> None:
    for i, pair in enumerate([(0.10, 0.12), (0.30, 0.28), (0.50, 0.55), (0.70, 0.66)]):
        folder = root / name / str(i)
        folder.mkdir(parents=True)
        doc = {"artifact": {"ref": f"skill:/s/{i}" + (ref_suffix if i == 1 else "")},
               "k0": {"lenient": pair[column], "strict": pair[column] / 2}, "model": "m",
               "run_config": {"seed": seed}, "cost": {"replayed_calls": 0}}
        (folder / "novelty.json").write_text(json.dumps(doc), encoding="utf-8")


def test_skill_novelty_retest_writes_the_markdown_with_a_question_mark_and_the_json_as_before(tmp_path):
    """#1617, `content novelty retest` row."""
    _retest_runs(tmp_path, "a", 0, 0, "\ud800")
    _retest_runs(tmp_path, "b", 2, 1, "\ud800")
    out = tmp_path / "out"
    with refusal() as exit_info:
        _run("content", "novelty", "retest", "--baseline", str(tmp_path / "a"), "--retest", str(tmp_path / "b"),
             "--out-dir", str(out))
    assert exit_info.code == 0
    text = (out / "retest.md").read_text(encoding="utf-8")
    assert "skill:/s/1?" in text
    assert "\ud800" not in text
    written = json.loads((out / "retest.json").read_text(encoding="utf-8"))
    assert [item["ref"] for item in written["items"]] == [f"skill:/s/{i}" + ("\ud800" if i == 1 else "")
                                                         for i in range(4)]  # the JSON keeps the escape


def _profile_with_config(tmp_path: Path, value: str) -> Path:
    text = (Path(load_profile("claude-code").path)).read_text(encoding="utf-8")
    block = f"config_files:\n  x.json: {value}\n"
    new = re.sub(r"config_files:\n.*?(?=# Hosts the agent)", lambda _: block, text, flags=re.S)
    assert new != text
    path = tmp_path / "bad.yaml"
    path.write_text(new, encoding="utf-8")
    return path


def test_a_profile_config_file_with_a_lone_surrogate_is_refused_when_it_loads(tmp_path):
    """docs/repo-evaluation-contract.md, the profile-refusal sentence (#1617)."""
    path = _profile_with_config(tmp_path, '"\\ud800"')
    with pytest.raises(ProfileError) as raised:
        load_profile(path)
    assert str(raised.value) == f"{path}: config_files/x.json is not valid UTF-8 text (a lone surrogate)"


def test_a_profile_config_file_that_is_valid_text_still_loads(tmp_path):
    """The profile-refusal sentence of docs/repo-evaluation-contract.md refuses only a lone surrogate (#1617)."""
    profile = load_profile(_profile_with_config(tmp_path, '"caf\\u00e9"'))
    assert profile.config_files == {"x.json": "café"}


def test_a_profile_config_file_with_a_surrogate_pair_loads_and_is_written_as_the_character(tmp_path):
    """A YAML "\\ud83d\\ude00" escape is one character, not a lone surrogate: it loads and `write_config` writes it (#1617)."""
    profile = load_profile(_profile_with_config(tmp_path, '"\\ud83d\\ude00"'))
    assert profile.write_config(tmp_path / "cfg", {"config_dir": "c", "support_dir": "s"}) == ["x.json"]
    assert (tmp_path / "cfg" / "x.json").read_bytes() == "😀".encode()


def test_repo_reach_exits_2_naming_the_config_file_with_a_lone_surrogate(tmp_path, capsys):
    """#1617, `repo reach --harness` row; docs/repo-evaluation-contract.md: exit 2 in `repo reach`."""
    path = _profile_with_config(tmp_path, '"\\ud800"')
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "AGENTS.md").write_text("# Guide\n", encoding="utf-8")
    with refusal() as exit_info:
        _run("repo", "reach", str(repo), "--harness", str(path), "--model", "m",
             "--bin", str(tmp_path / "no-such-bin"), "--out-dir", str(tmp_path / "out"))
    assert exit_info.code == 2
    assert f"Error: {path}: config_files/x.json is not valid UTF-8 text" in capsys.readouterr().err


def test_repo_run_ends_the_profile_refusal_with_a_cross_and_exit_1_before_any_harness_call(tmp_path, capsys):
    """docs/repo-evaluation-contract.md, the profile-refusal sentence (#1617): `repo run` ends it with `✗` and exit 1."""
    path = _profile_with_config(tmp_path, '"\\ud800"')
    (tmp_path / "repo").mkdir()
    with refusal() as exit_info:
        _run("repo", "run", str(tmp_path / "repo"), "--arm", "guidance:none", "--model", "m", "--name", "b",
             "--harness", str(path), "--bin", str(tmp_path / "no-such-bin"), "--out-dir", str(tmp_path / "out"))
    assert exit_info.code == 1
    assert f"✗ {path}: config_files/x.json is not valid UTF-8 text" in capsys.readouterr().err


def test_a_draft_task_of_a_need_with_a_lone_surrogate_writes_a_question_mark(tmp_path):
    """`eval tasks propose` writes its drafts with errors="replace" (the encoding check, #1619)."""
    from dokimi.agent_run.authoring import propose

    graph = {"artifact_name": "fixture", "nodes": [{"id": "n1", "text": "bad \ud800 text", "path_class": "core"}]}
    drafts = propose(graph, [], tmp_path / "drafts", "Diagnose")
    assert (tmp_path / "drafts" / "usage-001" / "instruction.md").read_text(encoding="utf-8").endswith("bad ? text\n")
    assert [draft["need"] for draft in drafts] == ["n1"]


def test_propose_refuses_a_need_id_or_group_with_a_lone_surrogate_before_writing(tmp_path):
    """A `?` substituted into task.toml's needs would join the draft to another node (#1654 review)."""
    from dokimi.agent_run.authoring import propose

    graph = {"artifact_name": "fixture", "nodes": [{"id": "n\ud800", "text": "t", "path_class": "core"},
                                                   {"id": "n?", "text": "t", "path_class": "core"}]}
    with pytest.raises(ValueError, match="not valid UTF-8 text"):
        propose(graph, [], tmp_path / "drafts", "Diagnose")
    assert not (tmp_path / "drafts").exists()
    with pytest.raises(ValueError, match="not valid UTF-8 text"):
        propose({"artifact_name": "fixture", "nodes": [{"id": "n1", "text": "t", "path_class": "core"}]},
                [], tmp_path / "drafts", "g\ud800")
    assert not (tmp_path / "drafts").exists()
