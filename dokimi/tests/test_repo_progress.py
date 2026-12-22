# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Progress lines of `eval check` / `repo run` are flushed one by one, not at exit."""

import select
import subprocess
import sys

from tests.waiting import wait_until


def test_progress_line_is_flushed_under_a_pipe(tmp_path):
    said = tmp_path / "said"
    code = ("import pathlib, sys, time\n"
            "from dokimi.commands.repo_run import _progress\n"
            "_progress('t1: OK')\n"
            "pathlib.Path(sys.argv[1]).write_text('1')\n"
            "time.sleep(30)\n")
    proc = subprocess.Popen([sys.executable, "-c", code, str(said)], stdout=subprocess.PIPE, text=True,
                            env={"PATH": "", "PYTHONPATH": ":".join(sys.path)})
    try:
        assert proc.stdout is not None
        # the imports take what they take on a busy runner; the line then is in the pipe, or still in the child
        wait_until(lambda: said.exists() or proc.poll() is not None, 60, what="the child to call _progress")
        ready, _, _ = select.select([proc.stdout], [], [], 0)
        assert ready, "no progress line once _progress returned: the line was not flushed"
        assert proc.stdout.readline() == "t1: OK\n"
    finally:
        proc.kill()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()


def test_commands_hand_the_flushing_logger_to_the_runners():
    import inspect

    from dokimi.commands import repo_run

    src = inspect.getsource(repo_run)
    assert src.count("log=_progress") == 2
