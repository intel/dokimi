# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Package manager options and operands in recorded shell commands."""

from __future__ import annotations

from collections.abc import Iterator

from dokimi.repos.shell_words import PIP

CONDA_CHANNEL = {"-c", "--channel"}
PIP_INDEX = {"-i", "--index-url", "--extra-index-url", "--index", "--default-index"}
PIP_LINKS = {"-f", "--find-links"}
MAMBA_ROOT_OPTIONS = {"-r", "--root-prefix"}
_CONDA_VALUES = CONDA_CHANNEL | {"-n", "--name", "-p", "--prefix", "-f", "--file", "--platform",
                                  "--solver", "--repodata-fn"}
_PIP_VALUES = PIP_INDEX | PIP_LINKS | {"--prefix", "--python", "--target", "-t", "--root",
    "-r", "--requirement", "-c", "--constraint", "-e", "--editable", "--platform",
    "--python-version", "--abi", "--implementation", "--src", "--cache-dir", "--log", "--proxy", "--retries",
    "--timeout", "--cert", "--client-cert", "--trusted-host", "--config-settings", "-C", "--group", "--report",
    "--upgrade-strategy", "--progress-bar", "--keyring-provider", "--no-binary", "--only-binary", "--exists-action",
    "--use-feature", "--use-deprecated", "--build-constraint", "--root-user-action", "--requirements-from-script",
    "--refresh-package", "--uploaded-prior-to", "--resume-retries"}
_UV_VALUES = _PIP_VALUES | {"-p", "--requirements", "--constraints", "-b", "--build-constraints",
    "--overrides", "--excludes", "--extra", "--python-platform", "--torch-backend", "--index-strategy",
    "-P", "--upgrade-package", "--upgrade-group", "--resolution", "--prerelease", "--fork-strategy",
    "--exclude-newer", "--exclude-newer-package", "--no-sources-package", "--reinstall-package",
    "--link-mode", "--config-setting", "--config-settings-package", "--no-build-isolation-package",
    "--color", "--allow-insecure-host", "--directory", "--project", "--config-file",
    "-m", "--marker", "--optional", "--bounds", "--rev", "--tag", "--branch", "--package", "--script",
    "--no-install-package", "--no-build-package", "--no-binary-package"}
_POETRY_VALUES = {"-C", "--directory", "-P", "--project", "-G", "--group", "-E", "--extras", "-s", "--source",
                  "--python", "--platform"}
_PIPX_VALUES = {"--python", "--pip-args", "--index-url", "--suffix", "--backend"}


def command_arguments(words: list[str], value_flags: set[str]) -> list[tuple[str, str]]:
    """Positional words (empty flag) and the values of options we recognize."""
    return [(flag, value) for flag, value in _arguments(words, value_flags) if value is not None]


def _arguments(words: list[str], value_flags: set[str]) -> Iterator[tuple[str, str | None]]:
    """Positional words, options with values, and flags with no value."""
    rest = iter(words)
    for word in rest:
        if word == "--":
            yield from (("", remaining) for remaining in rest)
            return
        flag, eq, value = word.partition("=")
        if not eq and len(flag) > 2 and flag[:2] in value_flags:
            flag, eq, value = flag[:2], "=", flag[2:]
        if flag in value_flags:
            yield flag, value if eq else next(rest, "")
        else:
            yield (flag, None) if word.startswith("-") else ("", word)


def installer_arguments(program: str, words: list[str], *,
                        conda: bool) -> tuple[list[str], list[tuple[str, str]], set[str]] | None:
    """Return the operands, option values and flags of an actual install invocation."""
    options = _CONDA_VALUES if conda else {"uv": _UV_VALUES, "poetry": _POETRY_VALUES,
                                            "pipx": _PIPX_VALUES}.get(program, _PIP_VALUES)
    if program in {"mamba", "micromamba"}:
        options = options | MAMBA_ROOT_OPTIONS
    parsed = list(_arguments(words, options))
    verb = next((value for flag, value in parsed if not flag), None)
    if program == "uv" and verb == "add":
        # These switches take values for uv pip install, but are boolean for uv add.
        parsed = list(_arguments(words, options - {"--editable", "--no-binary"}))
    flags = {flag for flag, value in parsed if value is None}
    previews = {"conda-default": {"-d", "--download-only"}, "uv": {"--no-sync"}, "poetry": {"--lock"}}
    no_install = {"-h", "--help", "--dry-run", "--version"} | previews.get("conda-default" if conda else program, set())
    if flags & no_install or ("--only-deps" in flags and PIP.fullmatch(program)):
        return None
    positional = [value for flag, value in parsed if not flag and value is not None]
    verbs = {"install", "create"} if conda else {"add"} if program in {"uv", "poetry"} else {"install"}
    if program == "uv" and positional[:1] == ["pip"]:
        positional, verbs = positional[1:], {"install"}
    if not positional or positional[0] not in verbs:
        return None
    return positional[1:], [(flag, value) for flag, value in parsed if flag and value is not None], flags
