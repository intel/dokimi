# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1317: which directory an ``npx tsc`` runs in, and which installs leave a usable ``tsc`` there."""

from __future__ import annotations

from dokimi.external import command_dirs, command_shell
from dokimi.external.command_checks import _findings_in


def _reports_npx_tsc(script: str) -> bool:
    return any(code == "install-unpinned" and "npx tsc" in msg for code, msg in _findings_in([("run.sh", script)]))


def test_an_install_and_npx_after_the_same_variable_cd_meet():
    """`cd "$PROJECT_ROOT"` is followed as that name, so the install and `npx tsc` run in the same directory."""
    assert not _reports_npx_tsc('cd "$PROJECT_ROOT"\nnpm install typescript@5.9.3\nnpx tsc --version\n')


def test_an_install_and_npx_after_different_variable_cds_do_not_meet():
    assert _reports_npx_tsc('cd "$A"\nnpm install typescript@5.9.3\ncd "$B"\nnpx tsc --version\n')


def test_a_save_dev_flag_turned_off_does_not_omit_the_package():
    """`--save-dev=false` saves a regular dependency, which `--omit=dev` does not skip."""
    assert not _reports_npx_tsc("npm install --save-dev=false --omit=dev typescript@5.9.3\nnpx tsc --version\n")


def test_a_child_directory_named_with_two_leading_dots_is_below_the_install():
    """`..src` is a name, not `..`: `npx tsc` in it finds the parent's typescript."""
    assert not _reports_npx_tsc("npm install typescript@5.9.3\nmkdir -p ..src\ncd ..src\nnpx tsc --version\n")


def test_an_include_dev_keeps_a_dev_install_that_omits_dev():
    """npm installs a type both `--omit` and `--include` name, in either order and either spelling."""
    assert not _reports_npx_tsc("npm install -D --omit=dev --include=dev typescript@5.9.3\nnpx tsc --version\n")
    assert not _reports_npx_tsc("npm install -D --include dev --omit dev typescript@5.9.3\nnpx tsc --version\n")


def test_a_separate_only_production_omits_a_dev_install_like_the_equals_form():
    """`--only production` takes its value as the next word: no `npm production` finding, and `npx tsc` is reported."""
    script = "npm install --save-dev --only production typescript@5.9.3\nnpx tsc\n"
    found = _findings_in([("run.sh", script)])
    assert _reports_npx_tsc(script)
    assert not any("npm production" in msg for _, msg in found)


def test_a_quoted_cd_target_with_a_space_is_one_directory():
    assert _reports_npx_tsc('npm install --prefix tools typescript@5.9.3\ncd "tools other"\nnpx tsc\n')
    assert _reports_npx_tsc("npm install --prefix tools typescript@5.9.3\ncd tools\\ other\nnpx tsc\n")


def test_a_subshell_cd_dash_does_not_lose_the_parent_directory():
    assert not _reports_npx_tsc("npm install typescript@5.9.3\n(cd -)\nnpx tsc --version\n")


def test_an_absolute_cd_after_an_unknown_directory_is_known_again():
    assert not _reports_npx_tsc("cd /srv/app\nnpm install typescript@5.9.3\ncd -\ncd /srv/app\nnpx tsc --version\n")


def test_a_variable_or_tilde_directory_is_not_under_a_literal_install():
    assert _reports_npx_tsc("npm install typescript@5.9.3\ncd $OTHER_PROJECT\nnpx tsc\n")
    assert _reports_npx_tsc("npm install typescript@5.9.3\ncd ~\nnpx tsc\n")
    assert not _reports_npx_tsc("cd $P\nnpm install typescript@5.9.3\ncd $P/sub\nnpx tsc\n")


def test_a_quoted_dollar_directory_is_a_literal_child_of_the_install():
    """`'$PROJECT'` and `\\$PROJECT` are directories of that name, so `npx tsc` there finds the parent's typescript."""
    assert not _reports_npx_tsc("npm install typescript@5.9.3\nmkdir -p '$PROJECT'\ncd '$PROJECT'\nnpx tsc --version\n")
    assert not _reports_npx_tsc("npm install typescript@5.9.3\ncd \\$P\ncd sub\nnpx tsc --version\n")


def test_a_prefix_install_into_a_quoted_dollar_directory_is_found_from_it():
    """`--prefix '$PROJECT'` installs into a literal directory, which `cd '$PROJECT'` enters."""
    assert not _reports_npx_tsc("npm install --prefix '$PROJECT' typescript@5.9.3\ncd '$PROJECT'\nnpx tsc --version\n")
    assert _reports_npx_tsc("npm install --prefix '$PROJECT' typescript@5.9.3\ncd '$OTHER'\nnpx tsc --version\n")
    assert _reports_npx_tsc("npm install --prefix '$PROJECT' typescript@5.9.3\ncd $PROJECT\nnpx tsc --version\n")


def test_a_prefix_install_into_a_variable_directory_is_found_from_it():
    """#1317: `--prefix "$P"` and `cd "$P"` name the same variable root, not a literal `./$P`."""
    assert not _reports_npx_tsc('npm install --prefix "$P" typescript@5.9.3\ncd "$P"\nnpx tsc --version\n')
    assert not _reports_npx_tsc("pnpm --dir $P add typescript@5.9.3\ncd $P\nnpx tsc --version\n")
    assert not _reports_npx_tsc("pnpm -C $P add typescript@5.9.3\ncd $P\nnpx tsc --version\n")
    assert not _reports_npx_tsc("npm install --prefix ~/t typescript@5.9.3\ncd ~/t\nnpx tsc --version\n")
    assert _reports_npx_tsc("npm install --prefix \"$P\" typescript@5.9.3\ncd '$P'\nnpx tsc --version\n")


def test_npx_in_a_child_directory_finds_the_typescript_installed_above_it():
    """#1317: `npx` looks up the tree for `node_modules/.bin`, so `cd src; npx tsc` finds the parent's typescript."""
    assert _findings_in([("run.sh", "npm install typescript@5.9.3\nmkdir -p src\ncd src\nnpx tsc --version\n")]) == []


def test_an_npx_before_the_install_in_its_directory_is_reported():
    """#1317: `npx tsc` that runs before `npm i typescript` fetches the registry's `tsc`, not the typescript."""
    assert _reports_npx_tsc("npx tsc --noEmit\nnpm i typescript@5.9.3\n")
    assert not _reports_npx_tsc("npm i typescript@5.9.3\nnpx tsc --noEmit\n")


def test_an_apostrophe_in_a_comment_or_a_string_does_not_hide_the_next_cd():
    """#1317: a quote does not run past its line, so `# don't skip` leaves `cd ..` a `cd`."""
    comments = "cd tools && npm i typescript@5.9.3\n# don't skip\ncd ..\n# it's done\nnpx tsc\n"
    assert _reports_npx_tsc(comments)
    strings = '["cd tools && npm i typescript@5.9.3", "Don\'t worry", "cd ..", "it\'s ok", "npx tsc"]'
    assert any("npx tsc" in msg for _, msg in _findings_in([("evals.json", strings)]))


def test_a_comment_line_cd_is_not_a_cd():
    assert not _reports_npx_tsc("npm i typescript@5.9.3\n# cd elsewhere\nnpx tsc\n")
    assert not _reports_npx_tsc("cd tools\nnpm i typescript@5.9.3\nnpx tsc # cd ..\n")


def test_a_bare_cd_goes_home_and_popd_returns_to_the_pushed_directory():
    """#1317: `cd` alone is `cd ~`, `pushd tools` then `popd` is back where it was, and a bare `popd` is unknown."""
    assert _reports_npx_tsc("cd tools; npm i typescript@5.9.3; cd; npx tsc\n")
    assert _reports_npx_tsc("pushd tools; npm i typescript@5.9.3; popd; npx tsc\n")
    assert not _reports_npx_tsc("pushd tools; npm i typescript@5.9.3; npx tsc\n")
    assert not _reports_npx_tsc("npm i typescript@5.9.3; pushd tools; popd; npx tsc\n")
    assert _reports_npx_tsc("npm i typescript@5.9.3; popd; npx tsc\n")


def test_the_cds_of_a_script_are_scanned_the_same_number_of_times_however_many_npx_it_holds(monkeypatch):
    """#1317: each `npx` and install looks up its directory in a table read once, not a rescan from the start."""
    from dokimi.external import command_dirs

    real = command_dirs.CD
    scans = []

    class Counting:
        def finditer(self, *args):
            scans.append(1)
            return real.finditer(*args)

    monkeypatch.setattr(command_dirs, "CD", Counting())
    counts = []
    for repeat in (2, 50):
        scans.clear()
        _findings_in([("run.sh", "cd d; npm i typescript@5.9.3; npx tsc\n" * repeat)])
        counts.append(len(scans))
    assert counts[0] == counts[1]


def test_a_cd_inside_a_multiline_quoted_string_is_data():
    """A line of `cd /tmp` inside `message='...'` is text, so `npx tsc` still runs where typescript was installed."""
    assert not _reports_npx_tsc("npm install typescript@5.9.3\nmessage='hello\ncd /tmp\nworld'\nnpx tsc\n")


def test_leaving_a_subshell_restores_the_pushd_stack():
    """A `pushd` inside `( )` is undone at `)`, so the later `popd` returns to the start, not to `/srv/app`."""
    script = "npm install --prefix /srv/app typescript@5.9.3\npushd /srv/app\n(pushd /tmp)\npopd\nnpx tsc\n"
    assert _reports_npx_tsc(script)


def test_a_cd_inside_a_sh_c_program_is_followed():
    """The program of `sh -c '...'` is a subshell: its `cd /srv/app` installs there and its `cd /tmp` runs `npx` there."""
    assert _reports_npx_tsc("sh -c 'cd /srv/app; npm install typescript@5.9.3; cd /tmp; npx tsc; '\n")
    assert not _reports_npx_tsc("sh -c 'cd /srv/app; npm install typescript@5.9.3; npx tsc; '\n")


def test_pushd_with_an_option_does_not_enter_the_option_as_a_directory():
    """`pushd -n /tmp` leaves the directory as it is, so `cd ..` from there is not known to return to the install."""
    script = "cd /srv/app\nnpm install typescript@5.9.3\npushd -n /tmp\ncd ..\nnpx tsc\n"
    assert _reports_npx_tsc(script)


def test_directory_tracking_uses_the_shell_scan_boundaries(monkeypatch):
    monkeypatch.setattr(command_shell, "SPAN_END", "\x02")
    code = "cd tools\necho '" + command_shell.SPAN_END + "\ncd ..\necho '\n"
    track = command_dirs.cwds(code)
    assert command_dirs.cwd_at(track, len(code)) == "."
