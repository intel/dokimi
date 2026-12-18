# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The digest.py helpers the catalog commands hash through (#229 P2-5), and the values those commands write.

Each value below is what main wrote before the helpers (9a381d29): a resumed run, a kept row or an output directory
compares a new value with the one an older run wrote, so a changed value would silently drop it.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from dokimi.digest import bytes_hex, digest_text, framed_digest, git_blob_id, json_hex, text_hex

SKILL = b"---\nname: alpha\ndescription: Use when testing.\n---\nBody\n"
SKILL_HEX = "fd226763a227d715113163a2ea37a18e417b660486a68e68a2fa0075dc01c6bb"


def _skill(tmp_path: Path) -> Path:
    directory = tmp_path / "alpha"
    directory.mkdir()
    (directory / "SKILL.md").write_bytes(SKILL)
    os.chmod(directory / "SKILL.md", 0o644)
    return directory / "SKILL.md"


def test_json_hex_is_the_catalog_digest_main_wrote_whatever_the_key_order():
    from dokimi.external.catalog_eval_inputs import digest

    expected = "a44633ba036df25280e4fd9ef09da6f54dfe6d3611c755e31f993ab16f108f34"
    assert json_hex({"b": [1, "é"], "a": None}) == expected
    assert digest({"a": None, "b": [1, "é"]}) == expected


def test_catalog_inputs_hold_the_bare_hex_of_each_file_read(tmp_path):
    from dokimi.external.catalog_eval_inputs import Inputs

    inputs = Inputs(tmp_path)
    inputs.read(_skill(tmp_path))
    assert inputs.hashes == {"alpha/SKILL.md": SKILL_HEX}
    assert bytes_hex(SKILL) == SKILL_HEX


def test_validate_content_digest_is_the_bare_hex_of_skill_md(tmp_path):
    from dokimi.external.validate import _skill_digest
    from dokimi.skills.loader import load_skill

    assert _skill_digest(load_skill(_skill(tmp_path))) == SKILL_HEX


def test_scan_row_digest_of_an_unloaded_skill_is_the_bare_hex_of_skill_md(tmp_path):
    from types import SimpleNamespace

    from dokimi.commands.catalog_scan import _listing_source

    entry = SimpleNamespace(skill=None, path=_skill(tmp_path).parent, source_root=tmp_path)
    assert _listing_source(entry)[5] == SKILL_HEX


def test_novelty_skill_digest_and_output_directory_keep_their_values(tmp_path):
    from dokimi.commands.catalog_novelty import _dirname, _skill_digest

    assert _skill_digest(_skill(tmp_path)) == "4a4c1f99c3e33ceae3e97cb12901115bc723bf008b23c63f77f227a628721513"
    assert _dirname("x") == "x-2d711642"
    assert _dirname("skills/a b/\udcff") == "skills_a_b-9ba7d391"


def test_the_placebo_fingerprint_a_resumed_run_compares_keeps_its_bare_hex(tmp_path):
    from dokimi.cli import build_parser
    from dokimi.commands.catalog_novelty import _fingerprint

    args = build_parser().parse_args(["catalog", "novelty", str(tmp_path), "--out-dir", str(tmp_path / "out"),
                                      "--model", "answerer-m", "--judge-model", "judge-m"])
    expected = "83a8f3ada98ffd8d59c0413c2033801091665135f1c24f83d8e4898757c590ef"
    assert _fingerprint(args, "placebo \udcff")["placebo_text"] == expected
    assert text_hex("placebo \udcff") == expected
    assert _fingerprint(args, "")["placebo_text"] is None


def test_digest_text_is_the_prefixed_hex_main_wrote():
    assert digest_text("placebo \udcff") == "sha256:83a8f3ada98ffd8d59c0413c2033801091665135f1c24f83d8e4898757c590ef"
    assert digest_text("") == "sha256:" + hashlib.sha256(b"").hexdigest()


def test_framed_digest_leads_each_field_with_its_length():
    assert framed_digest([b"a", b""]) == "sha256:6aa98e17c109dd8e2ae23a478ceb48e193c730289ba48d741388a3cc8b38ef4f"
    assert framed_digest([b"ab", b""]) != framed_digest([b"a", b"b"])


def test_checker_package_digest_is_the_length_framed_hash_main_wrote():
    import dokimi
    from dokimi.commands.catalog_eval import _checker

    package = Path(dokimi.__file__).resolve().parent
    h = hashlib.sha256()  # main's loop, kept here as the reference
    for path in sorted(package.rglob("*")):
        if path.is_file() and (path.suffix == ".py" or path.parent.name == "schemas"):
            name = path.relative_to(package).as_posix().encode("utf-8", errors="surrogatepass")
            content = path.read_bytes()
            h.update(len(name).to_bytes(8, "big") + name)
            h.update(len(content).to_bytes(8, "big") + content)
    assert _checker()["package_sha256"] == "sha256:" + h.hexdigest()


@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_git_blob_id_is_what_git_hash_object_prints(tmp_path, object_format):
    from dokimi.external import upstream

    raw = b"hello\r\n\x00\xff"
    try:
        subprocess.run(["git", "init", "-q", f"--object-format={object_format}", str(tmp_path)], check=True,
                       capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip(f"git cannot make a {object_format} repository here")
    (tmp_path / "f").write_bytes(raw)
    printed = subprocess.run(["git", "-C", str(tmp_path), "hash-object", "--no-filters", "f"], check=True,
                             capture_output=True, text=True).stdout.strip()
    assert git_blob_id(raw, object_format) == printed
    assert (upstream.blob_sha if object_format == "sha1" else upstream.blob_sha256)(raw) == printed


def test_git_blob_id_refuses_an_unknown_object_format():
    with pytest.raises(ValueError, match="sha512"):
        git_blob_id(b"", "sha512")
