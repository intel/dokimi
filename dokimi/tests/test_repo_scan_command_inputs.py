# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2076: ``repo scan`` reads the files a guidance command is given and the script or module it runs, as ``path`` claims.

Contract: repo-evaluation-contract.md, section 8, the ``generic`` row ("``python <script>`` paths and the files it is given").
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.l0 import adapters, command_claims, core

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n  instructions: all\n"


def _tree(root: Path, guidance: str, *files: str) -> Path:
    for rel, text in {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": guidance, **dict.fromkeys(files, "")}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _claims(data: dict) -> list[tuple[str, str, str]]:
    return [(c["kind"], c["claim"], c["status"]) for c in data["claims"] if c["kind"] != "link"]


def test_deleting_a_file_a_python_command_reads_fails_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python tools/show.py data/config.yaml` to print the config.\n", "tools/show.py", "data/config.yaml", "data/other.yaml")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("script_path", "tools/show.py", "ok"), ("path", "data/config.yaml", "ok")]
    assert before["claims"][1]["match"] == "data/config.yaml"
    (root / "data/config.yaml").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and data["baseline"]["new"] == 1
    assert _claims(data) == [("script_path", "tools/show.py", "ok"), ("path", "data/config.yaml", "fail_regressed")]
    assert _scan(capsys, root, "--fail-on", "fail")[0] == 0  # a push without a baseline lists it, `unresolved`, and passes


def test_an_argument_the_tree_lacks_is_unresolved_not_fail_since_the_command_may_write_it(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npython gen.py docs/api.md data/in.yaml\n```\n", "gen.py", "docs/index.md")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [("script_path", "gen.py", "ok"), ("path", "docs/api.md", "unresolved"), ("path", "data/in.yaml", "unresolved")]


def test_each_positional_argument_after_the_script_is_a_claim_at_the_directory_of_a_cd(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncd tools\npython show.py data/a.yaml data/b.yaml\n```\n", "tools/show.py", "tools/data/a.yaml", "data/b.yaml")
    assert _claims(_scan(capsys, root)[1]) == [("script_path", "show.py", "ok"), ("path", "data/a.yaml", "ok"), ("path", "data/b.yaml", "unresolved")]


BY_PATH = "- Build: `ci/build.py --system wheel`.\n- Check: `./ci/check.sh --fast`, `ci/run.sh` and\n\n```bash\nbash -e -o pipefail -x ci/lint.sh\nsh ci/test.sh --fast\n```\n"
SCRIPTS = ("ci/build.py", "ci/check.sh", "ci/run.sh", "ci/lint.sh", "ci/test.sh", "ci/keep.sh")


def test_a_script_run_by_its_path_is_a_script_claim_that_fails_once_the_script_is_deleted(tmp_path, capsys):
    root = _tree(tmp_path / "r", BY_PATH, *SCRIPTS)
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and {c: (k, s) for k, c, s in _claims(before)} == {  # a span of one word, `ci/run.sh`, stays a path claim
        "ci/build.py": ("script_path", "ok"), "./ci/check.sh": ("script_path", "ok"), "ci/run.sh": ("path", "ok"),
        "ci/lint.sh": ("script_path", "ok"), "ci/test.sh": ("script_path", "ok")}
    for name in ("build.py", "check.sh", "lint.sh", "test.sh"):
        (root / "ci" / name).unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    failed = {c["claim"]: c["why"] for c in data["claims"] if c["status"] == "fail"}
    assert code == 1 and failed == {"ci/build.py": "ci/ exists but ci/build.py does not", "./ci/check.sh": "ci/ exists but ci/check.sh does not",
                                    "ci/lint.sh": "ci/ exists but ci/lint.sh does not", "ci/test.sh": "ci/ exists but ci/test.sh does not"}


def test_a_script_by_its_path_is_read_from_the_directory_of_a_cd(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncd ci\n./build.py --x\nbash lint.sh\n```\n", "ci/build.py")
    assert _claims(_scan(capsys, root)[1]) == [("script_path", "./build.py", "ok"), ("script_path", "lint.sh", "unresolved")]


@pytest.mark.parametrize("command", [
    "build.py --system wheel", "python -u", "bash", "sh -c ci/build.sh", "bash -ec ci/build.sh", "bash -o pipefail -c 'ci/build.sh'",
    "/usr/bin/env python", "~/bin/tool --x", "$HOME/ci/build.sh --x", "$ROOT/build.sh", "<dir>/build.sh --x", "https://example.com/ci/run.sh --x",
    "docs/ folder", "src/*.c files", "ci/{a,b}.sh run", "bash $SCRIPT", "bash -x https://example.com/run.sh",
    "../.venv/bin/python -m pytest", ".venv/bin/pytest -q", "venv/bin/python x.py", "env/Scripts/python.exe x.py",
])
def test_a_command_that_runs_no_script_by_a_relative_path_gives_no_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "docs/api.md", "build.py", "src/a.c")
    assert _claims(_scan(capsys, root)[1]) == []


INSTALLS = [
    ("pip install -r env/a.txt", "env/a.txt"), ("pip install --requirement env/a.txt", "env/a.txt"), ("pip install -renv/a.txt", "env/a.txt"),
    ("pip install --requirement=env/a.txt", "env/a.txt"), ("pip install -c env/a.txt numpy", "env/a.txt"), ("pip3 install -r env/a.txt", "env/a.txt"),
    ("python -m pip install -r env/a.txt", "env/a.txt"), ("python3 -m pip install -r env/a.txt", "env/a.txt"),
    ("uv pip install -r env/a.txt", "env/a.txt"), ("uv pip sync env/a.txt", "env/a.txt"), ("uv pip sync -r env/a.txt", "env/a.txt"),
    ("pip-sync env/a.txt", "env/a.txt"), ("pip install -e env/a.txt", "env/a.txt"), ("pip install --editable ./env/a.txt[dev]", "./env/a.txt"),
    ("conda env create -f env/a.txt", "env/a.txt"), ("conda env update --file env/a.txt", "env/a.txt"), ("mamba env create -f env/a.txt", "env/a.txt"),
    ("micromamba env update -f env/a.txt", "env/a.txt"), ("conda install -n x --file env/a.txt", "env/a.txt"), ("conda create -n x --file env/a.txt", "env/a.txt"),
    ("python -u -m pip install -r env/a.txt", "env/a.txt"), ("python3 -X dev -m pip install -r env/a.txt", "env/a.txt"), ("python -mpip install -r env/a.txt", "env/a.txt"),
    ("python -W error -m pip install --upgrade -r env/a.txt", "env/a.txt"),
]


@pytest.mark.parametrize(("command", "word"), INSTALLS)
def test_the_file_an_install_command_reads_is_a_claim_whose_rename_fails_the_baseline_gate(tmp_path, capsys, command, word):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "env/a.txt", "other/b.txt")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("path", word, "ok")] * 2
    (root / "env/a.txt").rename(root / "other/a.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and data["baseline"]["new"] == 2 and _claims(data) == [("path", word, "fail_regressed")] * 2


def test_an_install_file_is_read_from_the_directory_of_a_cd(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncd sub\npip install -r env/a.txt\n```\n", "sub/env/a.txt", "env/a.txt")
    assert [c["why"] for c in _scan(capsys, root)[1]["claims"] if c["kind"] == "path"] == ["sub/env/a.txt"]


@pytest.mark.parametrize("command", [
    "pip install numpy", "pip install -e .", "pip install -e .[dev]", "pip install --editable=.", "pip install ./env/a.txt", "pip install -r", "pip install -r=env/a.txt", "conda install -n x ./env/a.txt",
    "pip install -r https://example.com/env/a.txt", "pip install -r $REQ", "pip install -r ${DIR}/a.txt", "pip install -r <file>", "pip install -r /abs/env/a.txt",
    "pip install -r env/{name}.txt", "pip install -r ~/a.txt", "pip install -e git+https://example.com/p.git", "pip download -r env/a.txt", "pip list -r env/a.txt",
    "uv pip install env/a.txt", "uv pip sync --python 3.12", "uv pip sync $REQ", "conda install -f env/a.txt", "conda env list --file env/a.txt",
    "conda env create -n x python=3.12", "conda env create -f https://example.com/a.yml", "conda env create -f $ENV_FILE", "mamba list --file env/a.txt",
    "python -m pip download -r env/a.txt", "pip-sync",
])
def test_an_install_command_that_names_no_relative_file_gives_no_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "env/a.txt")
    assert _claims(_scan(capsys, root)[1]) == []


PYTEST = "[tool.pytest.ini_options]\n"


def test_a_placeholder_word_is_a_str_equal_to_the_expansion_form_that_also_holds_its_glob():
    (_, path, literal), = core.commands("pytest tests/<file>.py::<test> tests/$_.py")
    assert (path, literal) == ("tests/$_.py::$_", "tests/$_.py")
    assert isinstance(path, command_claims.Placeholder) and path.glob == "tests/*.py::*" and type(literal) is str


def test_only_the_commands_the_adapters_or_command_claims_read_are_sent_from_a_code_span_to_check_command():
    assert "sphinx-build" not in adapters.COMMANDS and "pip" not in adapters.COMMANDS and "ci/build.py" not in adapters.COMMANDS
    reads = [command_claims.reads(words.split()) for words in ("sphinx-build docs out", "pip install -r a.txt", "ci/build.py --x", "ci/build.py", "pip list", "make", "")]
    assert reads == [True, True, True, False, False, False, False]


def test_every_option_of_sphinx_build_that_takes_a_value_is_skipped_before_the_source_directory(tmp_path, capsys):
    options = "-b html -c conf -d cache -D a=b -t tag -A x=y -j auto -w warn.log"
    root = _tree(tmp_path / "r", f"- `sphinx-build {options} docs/source docs/build`\n", "docs/source/conf.py")
    assert _claims(_scan(capsys, root)[1]) == [("path", "docs/source", "ok")]


def test_a_literal_glob_that_is_no_placeholder_is_still_a_pytest_path(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npytest *\n```\n", "tests/test_a.py")
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    assert [(k, c) for k, c, _ in _claims(_scan(capsys, root)[1]) if k.startswith("pytest")] == [("pytest_path", "*")]


def _pytest_claims(data: dict) -> list[tuple[str, str, str]]:
    return [(k, c, s) for k, c, s in _claims(data) if k.startswith("pytest")]


@pytest.mark.parametrize("command", ["pytest tests/<file>.py::<test>", "python -m pytest tests/<file>.py", "pytest -q tests/<file>.py::<test>"])
def test_a_placeholder_in_a_pytest_path_is_read_as_a_glob_so_renaming_the_directory_fails_the_baseline_gate(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "tests/test_a.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _pytest_claims(before) == [("pytest_path", "tests/*.py", "ok")]  # `<test>` is no node to check
    (root / "tests/test_a.py").rename(root / "test_a.py")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and _pytest_claims(data) == [("pytest_path", "tests/*.py", "fail_regressed")]
    assert _scan(capsys, root, "--fail-on", "fail")[0] == 0 and _pytest_claims(_scan(capsys, root)[1]) == [("pytest_path", "tests/*.py", "unresolved")]


def test_a_placeholder_node_is_not_checked_in_the_files_a_brace_path_names(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npytest tests/{a,b}/<file>.py::<test>\npytest tests/{a,b}/<file>.py::test_x\n```\n", "tests/a/test_1.py", "tests/b/test_1.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    assert _pytest_claims(_scan(capsys, root)[1]) == [
        ("pytest_path", "tests/{a,b}/*.py", "ok"), ("pytest_path", "tests/{a,b}/*.py", "ok"), ("pytest_node", "tests/{a,b}/*.py::test_x", "fail")]


@pytest.mark.parametrize("command", [
    "pytest $TESTS/a.py", "pytest ${DIR}/<file>.py", "pytest tests/$_.py", "pytest tests/$_.py::test_x", "pytest tests/$(ls)/a.py", "pytest <file>", "pytest <dir>/",
    "pytest <file>::test_x", "pytest tests/$_/<file>.py", "pytest $HOME/<dir>/a.py::<test>",
])
def test_a_real_expansion_or_a_path_of_placeholders_alone_gives_no_pytest_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "tests/test_a.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    assert _pytest_claims(_scan(capsys, root)[1]) == []


@pytest.mark.parametrize("command", ["sphinx-build -M html docs/source docs/build", "sphinx-build -b html -j auto -D a=b docs/source docs/build -W"])
def test_the_source_directory_of_a_sphinx_build_is_a_claim_whose_miss_fails_and_its_output_is_none(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"- Build the docs with `{command}`.\n", "docs/source/conf.py")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(data) == [("path", "docs/source", "ok")]
    (root / "docs/source/conf.py").rename(root / "docs/conf.py")
    (root / "docs/source").rmdir()
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("path", "docs/source", "fail")]


@pytest.mark.parametrize("command", ["sphinx-build -M html $SRC docs/build", "sphinx-build -b html /abs/src docs/build", "sphinx-build -b html -c docs/conf",
                                     "sphinx-build -M html <source> <build>", "sphinx-build -h", "sphinx-build -b html ~docs _build", "sphinx-build -b html a=b _build"])
def test_a_sphinx_build_whose_source_is_not_a_relative_path_gives_no_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "docs/source/conf.py", "docs/conf")
    assert _claims(_scan(capsys, root)[1]) == []


@pytest.mark.parametrize("command", [
    "python ci/matrix.py --event pr",
    "python ci/build.py --python VERSION --output /tmp/out",
    "python ci/matrix.py --config data/config.yaml",
    "python ci/matrix.py -o data/config.yaml",
    "python ci/matrix.py --config=data/config.yaml",
    "python ci/matrix.py -data/config.yaml",
    "python ci/matrix.py /etc/hosts.yaml",
    "python ci/matrix.py https://example.com/data/config.yaml",
    "python ci/matrix.py $DIR/config.yaml",
    "python ci/matrix.py ${DIR}/data/config.yaml",
    "python ci/matrix.py <file>.yaml",
    "python ci/matrix.py {dir}/config.yaml",
    "python ci/matrix.py ~/config.yaml",
    "python ci/matrix.py -",
    "python ci/matrix.py pr",
    "python ci/matrix.py \"a b/config.yaml\"",
])
def test_an_option_its_value_an_absolute_path_a_url_or_a_placeholder_gives_no_claim_beyond_the_script(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "ci/matrix.py", "ci/build.py", "data/config.yaml")
    assert [k for k, _, _ in _claims(_scan(capsys, root)[1])] == ["script_path"]


MODULES = "Run `python -m pkg`, `python3 -u -X dev -m pkg.tool --fast`, `python -m pkg.gone`, `python -m bare`, `python -m pip install x`, `python -m http.server` and `python -m pytest tests`.\n"


def test_python_dash_m_reads_a_module_of_a_package_the_tree_holds_and_fails_once_its_file_is_deleted(tmp_path, capsys):
    root = _tree(tmp_path / "r", MODULES, "src/pkg/__init__.py", "src/pkg/__main__.py", "src/pkg/tool.py", "src/bare/__init__.py", "tests/test_a.py")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    modules = [c for c in _claims(before) if c[0] == "script_path"]
    assert code == 0 and modules == [("script_path", "pkg", "ok"), ("script_path", "pkg.tool", "ok"), ("script_path", "pkg.gone", "fail"), ("script_path", "bare", "fail")]
    (root / "src/pkg/__main__.py").unlink()
    (root / "src/pkg/tool.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["fail", "fail", "fail", "fail"]


def test_a_pytest_template_whose_directory_survives_with_no_match_is_unresolved_not_fail(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npytest tests/<file>.py\n```\n", "tests/README.md")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _pytest_claims(data) == [("pytest_path", "tests/*.py", "unresolved")]


def test_a_module_is_read_in_the_directory_of_a_cd_not_at_the_root(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncd sub\npython -m pkg\n```\n", "pkg/__init__.py", "pkg/__main__.py", "sub/pkg/__init__.py", "sub/pkg/__main__.py")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and [c["why"] for c in before["claims"] if c["kind"] == "script_path"] == ["sub/pkg/__main__.py"]
    (root / "sub/pkg/__main__.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["fail"]


def test_a_module_after_a_cd_the_scan_cannot_follow_gives_no_claim(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncd $BUILD\npython -m pkg\n```\n", "pkg/__init__.py", "pkg/__main__.py")
    assert _claims(_scan(capsys, root)[1]) == []


def test_a_package_comes_before_a_module_of_its_name_so_the_main_module_of_the_package_is_the_claim(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python -m pkg` and `python -m flat.sub`.\n", "pkg.py", "pkg/__init__.py", "pkg/__main__.py", "flat.py")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and [(c["claim"], c["status"], c["why"]) for c in before["claims"] if c["kind"] == "script_path"] == [
        ("pkg", "ok", "pkg/__main__.py"), ("flat.sub", "fail", "no module flat.sub in the package flat")]
    (root / "pkg/__main__.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [(c["claim"], c["status"]) for c in data["claims"] if c["kind"] == "script_path"] == [("pkg", "fail"), ("flat.sub", "fail")]


def test_a_module_of_an_earlier_import_root_hides_the_package_of_a_later_one(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python -m pkg`.\n", "pkg.py", "src/pkg/__init__.py", "src/pkg/__main__.py")
    assert [c["why"] for c in _scan(capsys, root)[1]["claims"] if c["kind"] == "script_path"] == ["pkg.py"]


@pytest.mark.parametrize("command", ["printf x | bash -s -- docs/result.txt", "sh -s docs/result.txt", "bash -es docs/result.txt", "bash - docs/result.txt"])
def test_a_shell_that_reads_its_program_from_stdin_gives_no_script_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "docs/a.txt")
    assert _claims(_scan(capsys, root)[1]) == []


def test_a_script_of_bash_or_sh_in_a_code_span_is_a_claim_that_fails_once_the_script_is_deleted(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `bash -e ci/check.sh` or `sh ci/lint.sh --fast`.\n", "ci/check.sh", "ci/lint.sh")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("script_path", "ci/check.sh", "ok"), ("script_path", "ci/lint.sh", "ok")]
    (root / "ci/check.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and _claims(data) == [("script_path", "ci/check.sh", "fail"), ("script_path", "ci/lint.sh", "ok")]


@pytest.mark.parametrize("command", ["pip-sync --dry-run env/a.txt", "uv pip sync --quiet env/a.txt", "uv pip sync --python 3.12 env/a.txt", "pip-sync -f wheels/dir env/a.txt", "uv pip sync -p tools/py env/a.txt", "uv pip sync --cache-dir other/b.txt env/a.txt",
                                     "uv pip sync --refresh-package numpy env/a.txt", "uv pip sync --no-build-package numpy env/a.txt", "uv pip sync --no-build-isolation-package numpy env/a.txt"])
def test_a_flag_before_a_requirements_file_of_a_sync_command_keeps_the_claim_and_an_option_value_gives_none(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "env/a.txt", "numpy/x.py")
    assert _claims(_scan(capsys, root)[1]) == [("path", "env/a.txt", "ok")]


@pytest.mark.parametrize("command", ["sphinx-build --builder html docs/source docs/build", "sphinx-build -b html docs/source docs/build", "sphinx-build --conf-dir docs --jobs auto -W docs/source docs/build"])
def test_a_long_option_of_sphinx_build_takes_its_value_so_the_source_directory_stays_the_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "docs/source/conf.py", "docs/conf.py")
    assert _claims(_scan(capsys, root)[1]) == [("path", "docs/source", "ok")]


@pytest.mark.parametrize(("command", "tracked", "word"), [
    ("pip install -e pkg", "pkg/pyproject.toml", "pkg"), ("pip install --editable pkg[dev]", "pkg/pyproject.toml", "pkg"),
    ("pip install -r requirements", "requirements", "requirements"), ("pip install -rrequirements", "requirements", "requirements"),
    ("uv pip sync requirements", "requirements", "requirements"), ("conda env create -f environment", "environment", "environment"),
])
def test_a_bare_name_in_a_file_valued_install_position_is_a_claim_whose_rename_fails_the_baseline_gate(tmp_path, capsys, command, tracked, word):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", tracked)
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("path", word, "ok")] * 2
    (root / word).rename(root / "renamed")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and data["baseline"]["new"] == 2 and _claims(data) == [("path", word, "fail")] * 2


@pytest.mark.parametrize("command", ["pip install -e $PKG", "pip install -e git+https://example.com/p.git", "pip install -r /abs/requirements", "pip install -r <name>"])
def test_a_bare_name_rule_keeps_the_url_expansion_and_absolute_exclusions(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "pkg/pyproject.toml")
    assert _claims(_scan(capsys, root)[1]) == []


@pytest.mark.parametrize("command", ["bash -O extglob ci/build.sh", "bash +O extglob ci/build.sh", "bash --rcfile ci/bashrc.sh ci/build.sh", "sh --init-file ci/bashrc.sh ci/build.sh"])
def test_the_value_of_a_bash_option_is_skipped_so_the_script_stays_the_claim_and_its_deletion_fails(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "ci/build.sh", "ci/bashrc.sh")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("script_path", "ci/build.sh", "ok")] * 2
    (root / "ci/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and _claims(data) == [("script_path", "ci/build.sh", "fail")] * 2


def test_a_missing_literal_test_file_before_a_placeholder_node_fails_while_a_placeholder_in_the_path_stays_unresolved(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npytest tests/missing.py::<test>\npytest tests/<file>.py::<test>\n```\n", "tests/test_a.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _pytest_claims(data) == [("pytest_path", "tests/missing.py", "fail"), ("pytest_path", "tests/*.py", "ok")]


def test_a_module_whose_parent_is_a_plain_module_not_a_package_fails(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python -m flat.sub.deep`.\n", "flat/__init__.py", "flat/sub.py", "flat/sub/deep.py")
    data = _scan(capsys, root)[1]
    assert [(c["status"], c["why"]) for c in data["claims"] if c["kind"] == "script_path"] == [("fail", "no module flat.sub.deep in the package flat")]


def test_a_module_of_a_top_level_namespace_package_is_read_and_its_deletion_fails_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python -m tools.gen`.\n", "tools/gen.py", "tools/keep.py")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and [(c["status"], c["match"]) for c in before["claims"] if c["kind"] == "script_path"] == [("ok", "tools/gen.py")]
    (root / "tools/gen.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["fail_regressed"]


@pytest.mark.parametrize(("command", "files"), [
    ("python -m alembic upgrade head", ["alembic/env.py"]),
    ("python -m build", ["build/lib.txt"]),
    ("python -m json.tool x.json", ["json/data.txt"]),
    ("python -m gateway.launch", ["gateway/Cargo.toml"]),
])
def test_a_module_missing_from_a_folder_with_no_init_is_unresolved_since_an_installed_package_runs_first(tmp_path, capsys, command, files):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", *files)
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["unresolved"]


def test_a_module_missing_from_a_regular_package_still_fails(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npython -m pkg.gone\npython -m pkg.sub\n```\n", "pkg/__init__.py", "pkg/sub/x.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["fail", "fail"]


def test_a_regular_module_of_the_name_comes_before_a_namespace_directory_of_it(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python -m tools.gen`.\n", "tools/other.py", "src/tools/__init__.py", "src/tools/gen.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [c["match"] for c in data["claims"] if c["kind"] == "script_path"] == ["src/tools/gen.py"]


def test_pasted_output_ending_in_a_backslash_does_not_swallow_the_next_prompted_command(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```console\n$ cat log.txt\noutput \\\n$ bash ci/check.sh\n```\n", "ci/other.sh")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "ci/check.sh", "fail")]


def test_a_command_continuation_after_a_prompt_is_still_joined(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```console\n$ true\n$ bash \\\n  ci/check.sh\n```\n", "ci/other.sh")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "ci/check.sh", "fail")]


def test_a_bare_source_directory_of_sphinx_build_is_a_claim_whose_rename_fails_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\nsphinx-build -b html docs _build\nsphinx-build . _build\n```\n", "docs/conf.py")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("path", "docs", "ok")]
    (root / "docs").rename(root / "doc")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and _claims(data) == [("path", "docs", "fail")]


@pytest.mark.parametrize(("command", "kind", "claim", "before", "after"), [
    ("python -m pkg.tool", "script_path", "pkg.tool", ["pkg/__init__.py", "pkg/tool.py"], ["pkg/__init__.py", "pkg/tool/__init__.py", "pkg/tool/__main__.py"]),
    ("python -m pkg.tool", "script_path", "pkg.tool", ["pkg/__init__.py", "pkg/tool/__init__.py", "pkg/tool/__main__.py"], ["pkg/__init__.py", "pkg/tool.py"]),
    ("pytest --pyargs pkg.mod", "pytest_module", "pkg.mod", ["pkg/__init__.py", "pkg/mod.py"], ["pkg/__init__.py", "pkg/mod/__init__.py"]),
    ("python -m pkg.__main__", "script_path", "pkg.__main__", ["pkg/__init__.py", "pkg/__main__.py"], ["pkg/__init__.py", "pkg/__main__/__init__.py", "pkg/__main__/__main__.py"]),
    ("pytest --pyargs pkg.__main__", "pytest_module", "pkg.__main__", ["pkg/__init__.py", "pkg/__main__.py"], ["pkg/__init__.py", "pkg/__main__/__init__.py"]),
])
def test_a_module_that_changes_form_and_still_runs_is_no_new_failure_of_the_baseline_gate(tmp_path, capsys, command, kind, claim, before, after):
    root = _tree(tmp_path / "r", f"Run `{command}`.\n", *before)
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    code, data = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and [c[2] for c in _claims(data) if c[0] == kind] == ["ok"]
    assert [c["match"] for c in data["claims"] if c["kind"] == kind] == [before[-1]]  # the file the module resolved to
    for gone in set(before) - set(after):
        (root / gone).unlink()
    for new in after:
        (root / new).parent.mkdir(parents=True, exist_ok=True)
        (root / new).write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 0 and [c[2] for c in _claims(data) if c[0] == kind] == ["ok"]


def test_a_script_path_that_resolves_to_another_file_is_a_new_failure_of_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npython tools/build.py\n```\n", "tools/build.py", "src/tools/build.py")
    code, _ = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0
    (root / "tools/build.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["fail_regressed"]


def test_a_module_that_resolves_to_another_module_file_is_still_a_new_failure_of_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python -m tool`.\n", "tool.py", "src/tool.py")
    code, _ = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0
    (root / "tool.py").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["fail_regressed"]


def test_a_module_moved_below_src_is_a_new_failure_of_the_baseline_gate_since_python_m_no_longer_finds_it_at_the_root(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Run `python -m pkg.tool`.\n", "pkg/__init__.py", "pkg/tool.py")
    code, _ = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0
    for gone in ("pkg/__init__.py", "pkg/tool.py"):
        (root / gone).unlink()
    for new in ("src/pkg/__init__.py", "src/pkg/tool.py"):
        (root / new).parent.mkdir(parents=True, exist_ok=True)
        (root / new).write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [c[2] for c in _claims(data) if c[0] == "script_path"] == ["fail_regressed"]


@pytest.mark.parametrize("fence", [
    "```console\n$ pytest\ntests/test_old.py .... [100%]\n```\n",
    "```console\n$ ls\ntests/test_old.py\n$ ls tests\ntests/test_old.py\n```\n",
])
def test_a_line_of_pasted_output_in_a_fence_with_prompts_is_no_command(tmp_path, capsys, fence):
    root = _tree(tmp_path / "r", fence, "tests/test_a.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [c for c in _claims(data) if "old" in c[1]] == []


def test_a_fence_without_prompts_and_the_lines_before_the_first_prompt_are_read_as_commands(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\nci/a.sh --x\n```\n\n```console\nci/d.sh --x\n$ ci/b.sh --x\nci/c.sh --x\n```\n", "ci/other.sh")
    assert _claims(_scan(capsys, root)[1]) == [("script_path", "ci/a.sh", "fail"), ("script_path", "ci/d.sh", "fail"), ("script_path", "ci/b.sh", "fail")]


@pytest.mark.parametrize("command", ["pip install -e ../dpctl", "pip install -r ../other/requirements.txt", "bash ../other/setup.sh", "python ../tools/gen.py", "sphinx-build ../docs out"])
def test_a_command_path_outside_the_tree_is_unresolved_not_fail(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "tools/gen.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and {c[2] for c in _claims(data)} == {"unresolved"}


def test_a_program_the_build_makes_is_unresolved_but_a_missing_script_with_an_extension_fails(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncmake -B build\n./build/app --help\nbin/tool --x\nbuild/gen.py --x\n./build/run.sh\n```\n", "build/CMakeLists.txt", "bin/keep")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "./build/app", "unresolved"), ("script_path", "bin/tool", "unresolved"),
                                           ("script_path", "build/gen.py", "fail"), ("script_path", "./build/run.sh", "fail")]


@pytest.mark.parametrize(("command", "claims"), [
    ("python -u gen.py in/a.txt", [("script_path", "gen.py", "ok"), ("path", "in/a.txt", "unresolved")]),
    ("python -B -X dev -u gen.py", [("script_path", "gen.py", "ok")]),
    ("python -u -c 'print(1)' gen.py", []),
    ("python -u data.txt gen.py", []),
    ("python -c gen.py", []),
    ("python -um pkg", [("script_path", "pkg", "ok")]),
    ("python -umpkg.tool", [("script_path", "pkg.tool", "ok")]),
    ("python -uW ignore gen.py", [("script_path", "gen.py", "ok")]),
    ("python -uXdev gen.py", [("script_path", "gen.py", "ok")]),
    ("python -mpytest gen.py", []),
    ("python -mpkg", [("script_path", "pkg", "ok")]),
    ("python3 -u -mpkg.tool", [("script_path", "pkg.tool", "ok")]),
    ("python -mpytest tests", []),
    ("micromamba create -f env/a.yml", [("path", "env/a.yml", "ok")]),
    ("mamba install -f env/a.yml", [("path", "env/a.yml", "ok")]),
    ("conda install -f env/a.yml", []),
])
def test_the_script_after_a_flag_an_attached_m_and_the_f_of_mamba_and_micromamba_are_read(tmp_path, capsys, command, claims):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "gen.py", "pkg/__init__.py", "pkg/__main__.py", "pkg/tool.py", "env/a.yml")
    assert _claims(_scan(capsys, root)[1]) == claims


@pytest.mark.parametrize("path", ["tests/<file>.py", "tests/*.py"])
def test_a_literal_node_after_a_wildcard_or_placeholder_path_is_read_in_each_file_it_matches(tmp_path, capsys, path):
    root = _tree(tmp_path / "r", f"```bash\npytest {path}::test_removed\n```\n", "tests/test_a.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _pytest_claims(data) == [("pytest_path", "tests/*.py", "ok"), ("pytest_node", "tests/*.py::test_removed", "fail")]
    (root / "tests/test_a.py").write_text("def test_removed(): pass\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _pytest_claims(data)[1] == ("pytest_node", "tests/*.py::test_removed", "ok")


@pytest.mark.parametrize("path", ["test_a.py", "unit/test_a.py"])
def test_a_literal_node_after_a_path_found_by_its_name_or_below_another_directory_is_read_in_that_file(tmp_path, capsys, path):
    root = _tree(tmp_path / "r", f"```bash\npytest {path}::test_removed\n```\n", "tests/unit/test_a.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _pytest_claims(data)[1] == ("pytest_node", f"{path}::test_removed", "fail")
    (root / "tests/unit/test_a.py").write_text("def test_removed(): pass\n", encoding="utf-8")
    assert _pytest_claims(_scan(capsys, root)[1])[1] == ("pytest_node", f"{path}::test_removed", "ok")


def test_a_literal_node_after_a_brace_of_bare_names_is_read_in_the_file_each_alternative_names(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npytest {test_gone,test_a,test_b}.py::test_removed\n```\n", "tests/test_a.py", "tests/test_b.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    (root / "tests/test_a.py").write_text("def test_removed(): pass\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _pytest_claims(data)[-1] == ("pytest_node", "{test_gone,test_a,test_b}.py::test_removed", "fail")


def _node_tree(tmp_path: Path, command: str) -> Path:
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "tests/unit/test_a.py", "tests/integ/test_a.py")
    (root / "pyproject.toml").write_text(PYTEST, encoding="utf-8")
    (root / "tests/unit/test_a.py").write_text("def test_x(): pass\n", encoding="utf-8")
    return root


def test_a_node_of_a_name_two_files_share_is_defined_when_one_of_them_defines_it(tmp_path, capsys):
    root = _node_tree(tmp_path, "pytest test_a.py::test_x\npytest test_a.py::test_gone")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and [c for c in _pytest_claims(data) if c[0] == "pytest_node"] == [
        ("pytest_node", "test_a.py::test_x", "ok"), ("pytest_node", "test_a.py::test_gone", "fail")]


def test_every_alternative_of_a_brace_must_define_the_node_of_a_path(tmp_path, capsys):
    root = _node_tree(tmp_path, "pytest tests/{unit,integ}/test_a.py::test_x")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and [c for c in _pytest_claims(data) if c[0] == "pytest_node"] == [("pytest_node", "tests/{unit,integ}/test_a.py::test_x", "fail")]


def test_a_node_one_of_the_files_may_inherit_is_unresolved_beside_a_file_that_lacks_it(tmp_path, capsys):
    root = _node_tree(tmp_path, "pytest test_a.py::TestApi::test_y")
    (root / "tests/unit/test_a.py").write_text("class TestApi(Base):\n    pass\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [c for c in _pytest_claims(data) if c[0] == "pytest_node"] == [("pytest_node", "test_a.py::TestApi::test_y", "unresolved")]


def test_a_list_of_files_in_a_fence_with_no_language_is_unresolved_where_a_command_would_fail(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```\nsrc/api      HTTP handlers\nsrc/new.py   the new module\n./src/run.sh\n```\n\n```bash\nsrc/api.py --x\n```\n", "src/api/a.py", "src/keep.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "src/api", "unresolved"), ("script_path", "src/new.py", "unresolved"),
                                           ("script_path", "./src/run.sh", "fail"), ("script_path", "src/api.py", "fail")]


def test_a_code_span_that_maps_one_file_to_another_is_no_command(tmp_path, capsys):
    root = _tree(tmp_path / "r", "Moved `src/old.py -> src/new.py`, `src/a.py → src/b.py` and `src/c.py => src/d.py`; run `src/old.py --x`.\n", "src/keep.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "src/old.py", "fail")]


def test_a_fence_line_that_maps_one_file_to_another_is_no_command(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```\nsrc/old.py -> src/new.py\nsrc/a.py => src/b.py\n```\n\n```bash\nsrc/c.py → src/d.py\nsrc/gone.py --x\n```\n", "src/keep.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "src/gone.py", "fail")]


def test_a_missing_script_after_an_output_line_that_starts_with_a_greater_than_sign_still_fails(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\nnpm run build\n> app@1.0 build\npython tools/gone.py\n```\n\n```console\n$ npm run build\n> app@1.0 build\n$ python tools/gone2.py\n```\n", "tools/keep.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "tools/gone.py", "fail"), ("script_path", "tools/gone2.py", "fail")]


def test_a_bare_sphinx_source_after_a_cd_the_scan_cannot_follow_stays_unresolved(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\ncd $BUILD_DIR\nsphinx-build -b html docsz _build\n```\n", "docs/conf.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [("path", "docsz", "unresolved")]


def test_a_bare_sphinx_source_no_file_has_fails_unless_a_gitignore_rule_explains_it(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\nsphinx-build -b html docsz _build\n```\n", "docs/conf.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and [c[2] for c in _claims(data)] == ["fail"]
    (root / ".gitignore").write_text("docsz\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [c[2] for c in _claims(data)] == ["unresolved"]


@pytest.mark.parametrize("command", ["bash -euo pipefail ci/build.sh", "sh -eO extglob ci/build.sh", "bash +eo pipefail ci/build.sh"])
def test_the_value_of_a_combined_bash_flag_ending_in_o_is_skipped_so_the_script_deletion_fails(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "ci/build.sh", "ci/other.sh")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("script_path", "ci/build.sh", "ok")] * 2
    (root / "ci/build.sh").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and _claims(data) == [("script_path", "ci/build.sh", "fail")] * 2


def test_a_wildcard_naming_a_directory_with_a_main_records_no_match_and_a_rename_of_all_it_matched_fails_the_baseline(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npython tools/*.py\n```\n", "tools/a.py/__main__.py")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and [(c["status"], c.get("match", "")) for c in before["claims"] if c["kind"] == "script_path"] == [("ok", "")]
    (root / "tools/a.py/__main__.py").rename(root / "tools/a.py/keep.py")
    (root / "tools/a.py").rename(root / "tools/b.py")
    (root / "tools/b.py/keep.py").rename(root / "tools/b.py/__main__.py")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and [(c["status"], c.get("match", "")) for c in data["claims"] if c["kind"] == "script_path"] == [("fail_regressed", "")]  # #2217: none of its `matches` is left


@pytest.mark.parametrize("command", ["python -cpass -m pkg", "python -c pass -m pkg", "python - ci/missing.py", "python - -m pkg", "python3 -u - ci/missing.py",
                                     "python -ucpass -m pkg", "python -ucpass ci/missing.py", "python -uc pass -m pkg", "python -Bc pass ci/missing.py"])
def test_python_code_and_stdin_end_the_script_and_module_search_so_a_later_word_is_an_argument(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "pkg/__init__.py", "ci/other.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == []


@pytest.mark.parametrize(("command", "target", "kind", "gone"), [
    ("python --check-hash-based-pycs always ci/gen.py", "ci/gen.py", "script_path", "ci/gen.py"),
    ("python3 -u --check-hash-based-pycs never ci/gen.py", "ci/gen.py", "script_path", "ci/gen.py"),
    ("python --check-hash-based-pycs always -m pkg", "pkg", "script_path", "pkg/__main__.py"),
    ("python --check-hash-based-pycs always -m pip install -r env/a.txt", "env/a.txt", "path", "env/a.txt"),
])
def test_a_python_long_option_with_a_separate_value_does_not_hide_the_target_so_its_deletion_fails(tmp_path, capsys, command, target, kind, gone):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "ci/gen.py", "pkg/__init__.py", "pkg/__main__.py", "env/a.txt")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [(kind, target, "ok")] * 2
    (root / gone).unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and {c[:2] for c in _claims(data)} == {(kind, target)} and {c[2] for c in _claims(data)} <= {"fail", "fail_regressed"}


@pytest.mark.parametrize(("module", "files"), [
    ("pkg", ["pkg/__init__.py", "pkg/__main__.py/keep.txt"]),
    ("pkg.mod", ["pkg/__init__.py", "pkg/mod.py/keep.txt"]),
])
def test_a_directory_named_like_the_entry_point_of_a_module_is_not_the_file_python_runs(tmp_path, capsys, module, files):
    root = _tree(tmp_path / "r", f"```bash\npython -m {module}\n```\n", *files)
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", module, "fail")]


@pytest.mark.parametrize("command", ["python tools/gen.py", "python -u tools/gen.py x", "tools/gen.py x", "bash tools/gen.py", "sh -e tools/gen.py"])
def test_a_directory_in_the_place_of_the_file_a_command_runs_fails(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "tools/gen.py/keep.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and {c for c in _claims(data) if c[0] == "script_path"} == {("script_path", "tools/gen.py", "fail")}
    assert "is a directory" in next(c["why"] for c in data["claims"] if c["kind"] == "script_path")


def test_an_extensionless_directory_run_by_its_path_fails_though_a_missing_one_is_built(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\n./build/app --help\n./build/tool --help\n```\n", "build/app/keep.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "./build/app", "fail"), ("script_path", "./build/tool", "unresolved")]


@pytest.mark.parametrize("command", ["python tools/build.py", "python -u tools/build.py x"])
def test_python_runs_a_directory_through_its_main_and_not_one_without(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "tools/build.py/__main__.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [("script_path", "tools/build.py", "ok")]
    assert next(c["match"] for c in data["claims"] if c["kind"] == "script_path") == "tools/build.py/__main__.py"
    bare = _tree(tmp_path / "s", f"```bash\n{command}\n```\n", "tools/build.py/keep.txt")
    assert _scan(capsys, bare, "--fail-on", "fail")[0] == 1


def test_a_shell_script_that_is_a_directory_with_a_main_still_fails(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\nbash tools/build.py\ntools/gen.py x\n```\n", "tools/build.py/__main__.py", "tools/gen.py/__main__.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", "tools/build.py", "fail"), ("script_path", "tools/gen.py", "fail")]


@pytest.mark.parametrize("guidance", [".github/copilot-instructions.md", ".github/instructions/py.instructions.md"])
def test_python_m_in_a_copilot_file_is_read_from_the_root_only(tmp_path, capsys, guidance):
    root = _tree(tmp_path / "r", "", "pkg/__init__.py", "pkg/__main__.py", ".github/pkg/__init__.py")
    (root / guidance).parent.mkdir(parents=True, exist_ok=True)
    (root / guidance).write_text("```bash\npython -m pkg\n```\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [(c["claim"], c["status"], c["match"]) for c in data["claims"] if c["kind"] == "script_path"] == [("pkg", "ok", "pkg/__main__.py")]


def test_replacing_the_entry_point_of_a_module_with_a_directory_fails_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npython -m pkg\npython -m pkg.mod\n```\n", "pkg/__init__.py", "pkg/__main__.py", "pkg/mod.py")
    code, before = _scan(capsys, root, "--out", str(tmp_path / "before.json"))
    assert code == 0 and _claims(before) == [("script_path", "pkg", "ok"), ("script_path", "pkg.mod", "ok")]
    for gone in ("pkg/__main__.py", "pkg/mod.py"):
        (root / gone).unlink()
        (root / gone / "keep.txt").parent.mkdir()
        (root / gone / "keep.txt").write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and _claims(data) == [("script_path", "pkg", "fail"), ("script_path", "pkg.mod", "fail")]


@pytest.mark.parametrize("script", ["tools/{a,b}.py", "tools/{b,a}.py"])
def test_a_directory_among_the_brace_alternatives_of_a_script_fails_whichever_alternative_it_is(tmp_path, capsys, script):
    root = _tree(tmp_path / "r", f"```bash\npython {script}\n```\n", "tools/a.py/keep.txt", "tools/b.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("script_path", script, "fail")]
    assert "tools/a.py is a directory" in data["claims"][0]["why"]
    ok = _tree(tmp_path / "s", f"```bash\npython {script}\n```\n", "tools/a.py", "tools/b.py")
    assert _scan(capsys, ok, "--fail-on", "fail")[0] == 0


@pytest.mark.parametrize("word", ["configs/{a,b}.txt", "configs/{b,a}.txt"])
def test_a_directory_among_the_brace_alternatives_of_an_install_file_fails_whichever_alternative_it_is(tmp_path, capsys, word):
    root = _tree(tmp_path / "r", f"```bash\npip install -r {word}\n```\n", "configs/a.txt/keep.txt", "configs/b.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("path", word, "fail")]
    assert "configs/a.txt is a directory, not a file" in data["claims"][0]["why"]
    ok = _tree(tmp_path / "s", f"```bash\npip install -r {word}\n```\n", "configs/a.txt", "configs/b.txt")
    assert _scan(capsys, ok, "--fail-on", "fail")[0] == 0


def test_a_missing_brace_alternative_of_an_install_file_keeps_its_own_reason(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npip install -r configs/{a,b}.txt\n```\n", "configs/b.txt/keep.txt", "configs/c.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("path", "configs/{a,b}.txt", "fail")]
    assert "configs/a.txt does not" in data["claims"][0]["why"]


@pytest.mark.parametrize(("command", "kind", "word"), [("python tools/{a,b*}.py", "script_path", "tools/{a,b*}.py"), ("pip install -r tools/{a,b*}.py", "path", "tools/{a,b*}.py")])
def test_a_wildcard_brace_alternative_matches_no_one_file_and_is_not_a_type_failure(tmp_path, capsys, command, kind, word):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "tools/a.py", "tools/b1.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [(kind, word, "ok")]


@pytest.mark.parametrize("word", ["{docs,more}/source", "{more,docs}/source"])
def test_a_file_among_the_brace_alternatives_of_a_sphinx_source_fails_whichever_alternative_it_is(tmp_path, capsys, word):
    root = _tree(tmp_path / "r", f"```bash\nsphinx-build -b html {word} _build\n```\n", "docs/source/conf.py", "more/source")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("path", word, "fail")]
    assert "more/source is a file, not a directory" in data["claims"][0]["why"]
    ok = _tree(tmp_path / "s", f"```bash\nsphinx-build -b html {word} _build\n```\n", "docs/source/conf.py", "more/source/conf.py")
    assert _scan(capsys, ok, "--fail-on", "fail")[0] == 0


@pytest.mark.parametrize(("command", "kind", "word", "files", "why"), [
    ("pip install -r configs/{a,b*}.txt", "path", "configs/{a,b*}.txt", ("configs/a.txt/keep.txt",), "configs/a.txt is a directory, not a file"),
    ("python tools/{a,b*}.py", "script_path", "tools/{a,b*}.py", ("tools/a.py/keep.txt",), "tools/a.py is a directory, not a file the command runs"),
    ("sphinx-build -b html {more,b*}/source _build", "path", "{more,b*}/source", ("more/source",), "more/source is a file, not a directory"),
], ids=["install", "script", "sphinx"])
def test_a_wrong_type_brace_alternative_fails_beside_a_wildcard_that_matches_nothing(tmp_path, capsys, command, kind, word, files, why):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", *files)
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [(kind, word, "fail")]
    assert why in data["claims"][0]["why"]


@pytest.mark.parametrize(("command", "kind", "word", "files", "why"), [
    ("python tools/*.py", "script_path", "tools/*.py", ("tools/bad.py/keep.txt",), "tools/bad.py is a directory, not a file the command runs"),
    ("sphinx-build docs/* out", "path", "docs/*", ("docs/source",), "docs/source is a file, not a directory"),
    ("pip install -r env/*.txt", "path", "env/*.txt", ("env/a.txt/keep.txt",), "env/a.txt is a directory, not a file"),
], ids=["script", "sphinx", "install"])
def test_a_wildcard_whose_first_match_is_the_wrong_type_fails(tmp_path, capsys, command, kind, word, files, why):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", *files)
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [(kind, word, "fail")]
    assert why in data["claims"][0]["why"]


@pytest.mark.parametrize("command", ["python tools/*.py", "sphinx-build docs/* out", "pip install -r env/*.txt"])
def test_a_wildcard_whose_first_match_is_the_right_type_is_ok(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "tools/a.py", "docs/source/conf.py", "env/a.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [c[2] for c in _claims(data)] == ["ok"]


@pytest.mark.parametrize("command", ["python -c 'import pip' -m pip install -r env/a.txt", "python -m pip list -r env/a.txt"])
def test_a_python_command_that_is_no_pip_install_gives_no_install_claim(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "env/other.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == []


@pytest.mark.parametrize("command", ["pip install -r 'env/requirements[dev]'", "pip install -c env/requirements[dev]", "conda env create --file 'env/requirements[dev]'"])
def test_a_bracket_suffix_of_a_non_editable_install_operand_is_part_of_the_file_name(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "env/requirements[dev]")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == []  # `env/requirements` is not the operand, and the operand's shape is no path claim


@pytest.mark.parametrize("source", ["docsz/", "./docsz", "./docsz/"])
def test_a_missing_sphinx_source_fails_with_a_trailing_slash_or_a_dot_prefix_as_it_does_bare(tmp_path, capsys, source):
    root = _tree(tmp_path / "r", f"```bash\nsphinx-build -b html {source} _build\n```\n", "docs/conf.py")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("path", source, "fail")]
    assert _scan(capsys, _tree(tmp_path / "s", f"```bash\nsphinx-build -b html {source} _build\n```\n", "docsz/conf.py"), "--fail-on", "fail")[0] == 0


@pytest.mark.parametrize("source", ["docsz/", "./docsz"])
def test_a_missing_sphinx_source_a_gitignore_rule_explains_stays_unresolved_with_a_slash(tmp_path, capsys, source):
    root = _tree(tmp_path / "r", f"```bash\nsphinx-build -b html {source} _build\n```\n", "docs/conf.py")
    (root / ".gitignore").write_text("docsz/\n", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [("path", source, "unresolved")]


@pytest.mark.parametrize(("command", "word"), [
    ("pip install -r requirementsz", "requirementsz"), ("pip install --requirement=reqs.txt", "reqs.txt"), ("pip install -c cons.txt numpy", "cons.txt"),
    ("pip install --constraint ./cons", "./cons"), ("pip install -e pkgz", "pkgz"), ("pip install --editable pkgz/", "pkgz/"), ("pip install -e ./pkgz[dev]", "./pkgz"),
    ("uv pip sync reqs.txt", "reqs.txt"), ("pip-sync reqs", "reqs"), ("conda env create -f environment.yml", "environment.yml"),
    ("mamba env update --file envz", "envz"), ("micromamba create -f envz.yml", "envz.yml"),
])
def test_a_bare_name_an_install_command_reads_that_no_file_has_fails_without_a_baseline(tmp_path, capsys, command, word):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n\n`{command}`\n", "requirements.txt", "pkg/pyproject.toml")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 1 and _claims(data) == [("path", word, "fail")] * 2


@pytest.mark.parametrize(("command", "rel", "text", "why"), [
    ("pip install -r reqs.txt", ".gitignore", "reqs.txt\n", ".gitignore:1 (`reqs.txt`) ignores it"),
    ("pip install -r reqs.txt", "CMakeLists.txt", "add_custom_command(OUTPUT reqs.txt COMMAND python gen.py)\n", "CMakeLists.txt:1 (`add_custom_command`) generates it"),
    ("pip install -e numpy", "pyproject.toml", '[project]\nname = "toy"\ndependencies = ["numpy"]\n', "numpy is a dependency declared in pyproject.toml"),
], ids=["gitignore", "build", "dependency"])
def test_a_missing_bare_install_name_a_rule_or_a_dependency_explains_stays_unresolved(tmp_path, capsys, command, rel, text, why):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n")
    (root / rel).write_text(text, encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and [c[2] for c in _claims(data)] == ["unresolved"] and why in data["claims"][0]["why"]


@pytest.mark.parametrize(("command", "word", "status"), [
    ("pip install -r reqz*.txt", "reqz*.txt", "unresolved"), ("pip install -r {reqs,cons}.txt", "{reqs,cons}.txt", "unresolved"),
    ("cd $BUILD\npip install -r reqs.txt", "reqs.txt", "unresolved"), ("pip install -r gone/reqs.txt", "gone/reqs.txt", "unresolved"),
    ("pip install -r a.txt", "a.txt", "ok_basename"),
], ids=["wildcard", "brace", "cd", "directory", "elsewhere"])
def test_an_install_name_that_is_no_missing_bare_name_does_not_fail(tmp_path, capsys, command, word, status):
    root = _tree(tmp_path / "r", f"```bash\n{command}\n```\n", "env/a.txt")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [("path", word, status)]


def test_replacing_the_first_brace_alternative_of_a_script_with_a_directory_fails_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "```bash\npython tools/{a,b}.py\n```\n", "tools/a.py", "tools/b.py")
    assert _scan(capsys, root, "--out", str(tmp_path / "before.json"))[0] == 0
    (root / "tools/a.py").unlink()
    (root / "tools/a.py").mkdir()
    (root / "tools/a.py/keep.txt").write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and data["baseline"]["new"] == 1 and _claims(data) == [("script_path", "tools/{a,b}.py", "fail")]


def test_a_file_in_the_place_of_the_source_directory_of_a_sphinx_build_fails_the_baseline_gate(tmp_path, capsys):
    root = _tree(tmp_path / "r", "`sphinx-build docs/source docs/build`\n", "docs/source/index.rst")
    assert _scan(capsys, root, "--out", str(tmp_path / "before.json"))[0] == 0
    (root / "docs/source/index.rst").unlink()
    (root / "docs/source").rmdir()
    (root / "docs/source").write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and data["baseline"]["new"] == 1 and _claims(data) == [("path", "docs/source", "fail")]
    assert "docs/source is a file, not a directory" in next(c["why"] for c in data["claims"] if c["claim"] == "docs/source")


@pytest.mark.parametrize(("command", "word"), [
    ("pip install -r env/a.txt", "env/a.txt"), ("pip install --requirement env/a.txt", "env/a.txt"), ("pip install -c env/a.txt", "env/a.txt"),
    ("conda env create --file env/a.txt", "env/a.txt"), ("mamba env update -f env/a.txt", "env/a.txt"), ("uv pip sync env/a.txt", "env/a.txt"),
])
def test_a_directory_in_the_place_of_a_requirements_or_environment_file_fails_the_baseline_gate(tmp_path, capsys, command, word):
    root = _tree(tmp_path / "r", f"`{command}`\n", "env/a.txt")
    assert _scan(capsys, root, "--out", str(tmp_path / "before.json"))[0] == 0
    (root / word).unlink()
    (root / word).mkdir()
    (root / word / "keep.txt").write_text("", encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(tmp_path / "before.json"))
    assert code == 1 and data["baseline"]["new"] == 1 and _claims(data) == [("path", word, "fail")]
    assert f"{word} is a directory, not a file" in data["claims"][0]["why"]


@pytest.mark.parametrize("command", ["pip install -e pkg", "pip install --editable pkg"])
def test_an_editable_install_still_takes_a_package_directory(tmp_path, capsys, command):
    root = _tree(tmp_path / "r", f"`{command}`\n", "pkg/pyproject.toml")
    code, data = _scan(capsys, root, "--fail-on", "fail")
    assert code == 0 and _claims(data) == [("path", "pkg", "ok")]
