# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""An input-file flag given a device is ``<flag> <path>: not a file``, exit 2, before any read (#504).

``/dev/zero`` would be read until memory runs out; ``/dev/null`` is the same kind of file and reads as empty
input, so it stands in for it here. https://github.com/intel/dokimi/issues/504
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from dokimi import cli
from dokimi.commands import benchmark
from dokimi.commands.inputs import read_text_or_exit
from dokimi.orchestrator.pipeline import EvaluationPipeline
from dokimi.orchestrator.pipeline_settings import EvaluationSettings
from dokimi.registry import ProductEntry
from dokimi.files import InputError, read_json_input, refuse_device

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="/dev/null is a POSIX device")

DEVICE = "/dev/null"
PERSONAS = {"product": "p", "personas": [{"id": "p1", "name": "dev", "skill_level": "beginner"}]}


def _main(monkeypatch, *argv):
    """The exit code of ``dokimi <argv>``."""
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


def _personas(tmp_path):
    path = tmp_path / "personas.json"
    path.write_text(json.dumps(PERSONAS), encoding="utf-8")
    return str(path)


class _Registry:
    def get(self, key):
        return ProductEntry(key="onetbb", name="oneTBB", description="TBB", doc_sources=["local:docs"])


# --- the shared check -------------------------------------------------------------------------------------


def test_refuse_device_names_the_flag_and_the_path():
    with pytest.raises(InputError) as exc:
        refuse_device(DEVICE, "--file")
    assert str(exc.value) == "--file /dev/null: not a file"
    with pytest.raises(InputError) as exc:
        refuse_device(Path(DEVICE))
    assert str(exc.value) == "/dev/null: not a file"


def test_refuse_device_passes_a_file_a_pipe_a_directory_and_a_missing_path(tmp_path):
    """Only a device or a socket is refused: the read still reports a missing path or a directory."""
    regular = tmp_path / "x.json"
    regular.write_text("{}", encoding="utf-8")
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    passed = [p for p in (regular, fifo, tmp_path, tmp_path / "missing", regular / "under")
              if refuse_device(p, "--x") is None]
    assert passed == [regular, fifo, tmp_path, tmp_path / "missing", regular / "under"]


def test_read_json_input_refuses_a_device_instead_of_reading_it_as_empty_json():
    with pytest.raises(InputError, match=r"^--trigger-set /dev/null: not a file$"):
        read_json_input(DEVICE, flag="--trigger-set")


@pytest.mark.parametrize("suffix", ["/", "/."])
def test_a_device_spelled_with_a_trailing_slash_or_dot_is_still_refused(monkeypatch, capsys, suffix):
    """``os.stat("/dev/null/")`` is ENOTDIR, but ``Path`` drops the suffix and opens the device."""
    device = DEVICE + suffix
    with pytest.raises(InputError, match=rf"^--trigger-set {device}: not a file$"):
        read_json_input(device, flag="--trigger-set")
    with pytest.raises(InputError, match=rf"^--placebo-text {device}: not a file$"):
        read_text_or_exit(device, "--placebo-text")
    assert _main(monkeypatch, "eval", "questions", "generate", "--product", "p", "--personas", device) == 2
    assert capsys.readouterr().err.strip() == f"Error: --personas {device}: not a file"


def test_read_json_input_still_reports_a_missing_file_as_before(tmp_path):
    with pytest.raises(InputError, match="No such file or directory"):
        read_json_input(tmp_path / "missing.json", flag="--trigger-set")


def test_read_text_or_exit_refuses_a_device_instead_of_reading_it_as_empty_text():
    with pytest.raises(InputError, match=r"^--placebo-text /dev/null: not a file$"):
        read_text_or_exit(DEVICE, "--placebo-text")


# --- each command -----------------------------------------------------------------------------------------


def test_personas_validate_refuses_a_device(monkeypatch, capsys):
    assert _main(monkeypatch, "eval", "personas", "validate", "--file", DEVICE) == 2
    assert capsys.readouterr().err.strip() == "Error: --file /dev/null: not a file"


def test_evaluate_refuses_a_device_as_custom_questions(monkeypatch, tmp_path, capsys):
    assert _main(monkeypatch, "evaluate", "--product", "Demo", "--description", "d",
                 "--out-dir", str(tmp_path / "out"), "--questions", DEVICE) == 2
    assert "Error: --questions /dev/null: not a file" in capsys.readouterr().err


def test_arms_questions_loader_refuses_a_device_with_its_flag_name():
    from dokimi.commands.arms import _load_questions

    with pytest.raises(InputError, match=r"^--questions /dev/null: not a file$"):
        _load_questions(DEVICE)


def test_the_pipeline_refuses_a_device_as_questions_from(tmp_path):
    with pytest.raises(InputError, match=r"^--questions-from /dev/null: not a file$"):
        EvaluationPipeline(settings=EvaluationSettings(product="Demo", output_dir=tmp_path / "out", description="d", questions_from=DEVICE))


def test_the_custom_set_loader_refuses_a_device_set_after_construction(tmp_path):
    """The Python API can point ``custom_questions_path`` at a device after the constructor's check."""
    pipeline = EvaluationPipeline(settings=EvaluationSettings(product="Demo", output_dir=tmp_path / "out", description="d"))
    pipeline.custom_questions_path = Path(DEVICE)
    with pytest.raises(InputError, match=r"^--questions /dev/null: not a file$"):
        pipeline._load_custom_questions()


@pytest.mark.parametrize("command", ["preflight", "run"])
def test_benchmark_refuses_a_device_as_questions_from_with_its_own_message(monkeypatch, tmp_path, capsys, command):
    """Refused before the read, so the message is not a read error's (an empty one, for a MemoryError)."""
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(benchmark, "load_registry", lambda args: _Registry())
    monkeypatch.setattr("dokimi.mcp.factory.create_doc_source_client", lambda doc_source: object())
    monkeypatch.setattr(benchmark, "_run_single_library", lambda *a, **k: pytest.fail("the run started"))
    assert _main(monkeypatch, "benchmark", command, "--library", "onetbb", "--doc-source", "local:docs",
                 "--judge", "openai/gpt-5.5", "--model", "openai/gpt-5.5", "--out-dir", str(tmp_path / "out"),
                 "--questions-from", DEVICE) == 2
    err = capsys.readouterr().err
    assert "--questions-from /dev/null: not a file" in err
    assert "questions source invalid" not in err


def test_triggers_generate_refuses_a_device_as_trigger_set(monkeypatch, tmp_path, capsys):
    catalog = tmp_path / "catalog" / "s1"
    catalog.mkdir(parents=True)
    (catalog / "SKILL.md").write_text("---\nname: s1\ndescription: a skill\n---\nbody\n", encoding="utf-8")
    assert _main(monkeypatch, "eval", "triggers", "generate", "--catalog", str(catalog.parent),
                 "--trigger-set", DEVICE, "--format", "questions", "--out", str(tmp_path / "t.json")) == 2
    assert "Error: --trigger-set /dev/null: not a file" in capsys.readouterr().err
    assert not (tmp_path / "t.json").exists()


def test_questions_generate_refuses_a_device_as_personas(monkeypatch, capsys):
    assert _main(monkeypatch, "eval", "questions", "generate", "--product", "p", "--personas", DEVICE) == 2
    assert capsys.readouterr().err.strip() == "Error: --personas /dev/null: not a file"


def test_questions_generate_refuses_a_device_as_topics(monkeypatch, tmp_path, capsys):
    assert _main(monkeypatch, "eval", "questions", "generate", "--product", "p",
                 "--personas", _personas(tmp_path), "--topics", DEVICE) == 2
    assert capsys.readouterr().err.strip() == "Error: --topics /dev/null: not a file"


# The file flags that read JSON through read_json_input: each refuses a device with its own flag name, before a read.
_JSON_FLAG_DEVICES = [
    (["report", "generate", "--product", "p", "--questions", "q.json", "--eval", DEVICE,
      "--format", "markdown", "--out", "r.md"], "--eval"),
    (["tools", "preference", "--groups", DEVICE, "--out", "x.json"], "--groups"),
    (["eval", "questions", "analyze", "--product", "p", "--questions", DEVICE], "--questions"),
    (["eval", "questions", "review", "--product", "p", "--questions", DEVICE], "--questions"),
    (["repo", "scan", ".", "--baseline", DEVICE], "--baseline"),
    (["repo", "scan", ".", "--static", DEVICE], "--static"),
    (["catalog", "trigger-probe", "--catalog", ".", "--trigger-set", DEVICE, "--claude", "python3",
      "--out", "p.json"], "--trigger-set"),
    (["eval", "personas", "validate", "--file", DEVICE], "--file"),
]


@pytest.mark.parametrize("argv, flag", _JSON_FLAG_DEVICES, ids=["-".join(argv[:3]) for argv, _flag in _JSON_FLAG_DEVICES])
def test_json_file_flags_refuse_a_device_with_their_flag_name(monkeypatch, tmp_path, capsys, argv, flag):
    monkeypatch.chdir(tmp_path)
    assert _main(monkeypatch, *argv) == 2
    err = capsys.readouterr().err
    assert f"Error: {flag} {DEVICE}: not a file" in err and "Traceback" not in err


def test_novelty_analyze_refuses_a_device_as_placebo_text(monkeypatch, capsys):
    assert _main(monkeypatch, "content", "novelty", "analyze", "--artifact", "skill:data/skills/fastcontext",
                 "--arms", "no_artifact,full,placebo", "--placebo-text", DEVICE) == 2
    assert "Error: --placebo-text /dev/null: not a file" in capsys.readouterr().err


def test_trace_prefilter_refuses_a_device_as_the_guidance_file(monkeypatch, tmp_path, capsys):
    assert _main(monkeypatch, "trace", "prefilter", DEVICE, str(tmp_path / "s.jsonl")) == 2
    assert capsys.readouterr().err.strip() == "Error: guidance /dev/null: not a file"


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_trace_prefilter_exits_2_naming_a_guidance_path_it_cannot_read(monkeypatch, tmp_path, capsys, kind):
    """A missing guidance file (or a directory, in a path with a space) is a refused input, not a runtime failure."""
    guidance = tmp_path / "my guidance"
    if kind == "directory":
        guidance.mkdir()
    assert _main(monkeypatch, "trace", "prefilter", str(guidance), str(tmp_path / "s.jsonl")) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"Error: guidance {guidance}: ")
    assert "Traceback" not in err


def _prefilter_inputs(tmp_path):
    """A guidance file and one readable session, as the paths ``trace prefilter`` takes."""
    guide = tmp_path / "AGENTS.md"
    guide.write_text("# Rules\n\n- Always run `make ci-local` before a commit.\n", encoding="utf-8")
    good = tmp_path / "good.jsonl"
    good.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}) + "\n",
                    encoding="utf-8")
    return str(guide), str(good)


def test_trace_prefilter_reports_a_device_session_and_still_reads_the_others(monkeypatch, tmp_path, capsys):
    """A device among the sessions is reported like any unreadable session: the rest are read, exit 1."""
    guide, good = _prefilter_inputs(tmp_path)
    assert _main(monkeypatch, "trace", "prefilter", guide, good, DEVICE, "--min-sessions", "1") == 1
    out, err = capsys.readouterr()
    assert "✗ /dev/null: not a file" in err
    assert "1 session(s)" in out


def test_trace_prefilter_reports_a_device_subagent_transcript_and_still_reads_its_session(monkeypatch, tmp_path,
                                                                                          capsys):
    """``read_session`` keeps its own check: a subagent transcript is read there, past ``_read_sessions``."""
    guide, good = _prefilter_inputs(tmp_path)
    subagents = tmp_path / "good" / "subagents"
    subagents.mkdir(parents=True)
    (subagents / "agent-1.jsonl").symlink_to(DEVICE)
    monkeypatch.setattr("sys.argv", ["dokimi", "trace", "prefilter", guide, good, "--min-sessions", "1"])
    cli.main()  # exit 0: the session itself was read
    out, err = capsys.readouterr()
    assert f"{subagents / 'agent-1.jsonl'}: not a file" in err
    assert "1 session(s)" in out


def test_trace_prefilter_refuses_a_terminal_session_before_its_format_is_sniffed(monkeypatch, tmp_path, capsys):
    """The Goose header check reads the file: on an idle terminal (``/dev/pts/N``) that read never returns."""
    import pty  # POSIX only: termios does not import on Windows

    try:
        master, slave = pty.openpty()
    except OSError:
        pytest.skip("no pseudo-terminal")
    guide, good = _prefilter_inputs(tmp_path)
    terminal = os.ttyname(slave)
    codes = []
    run = threading.Thread(daemon=True, target=lambda: codes.append(
        _main(monkeypatch, "trace", "prefilter", guide, good, terminal, "--min-sessions", "1")))
    run.start()
    run.join(20)
    blocked = run.is_alive()
    os.write(master, b"x" * 16 + b"\n")  # a line of the header's 16 bytes ends a read blocked on it
    run.join(20)
    os.close(slave)
    os.close(master)
    assert not blocked, f"trace prefilter blocked reading {terminal}"
    assert codes == [1]
    out, err = capsys.readouterr()
    assert f"✗ {terminal}: not a file" in err
    assert "1 session(s)" in out


def _trace(tmp_path):
    """One readable stream-json trace: a tool call and a result event."""
    good = tmp_path / "run.jsonl"
    lines = [
        {"type": "assistant", "message": {"id": "m1", "role": "assistant",
                                          "usage": {"input_tokens": 5, "output_tokens": 2},
                                          "content": [{"type": "tool_use", "id": "t1", "name": "Read",
                                                       "input": {"file_path": "a.py"}}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1},
    ]
    good.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    return str(good)


def test_trace_inspect_reports_a_device_trace_and_still_reads_the_others(monkeypatch, tmp_path, capsys):
    good = _trace(tmp_path)
    assert _main(monkeypatch, "trace", "inspect", good, DEVICE) == 1
    out, err = capsys.readouterr()
    assert "✗ /dev/null: not a file" in err
    assert "run.jsonl" in out


def test_trace_consistency_reports_a_device_trace_and_still_reads_the_others(monkeypatch, tmp_path, capsys):
    good = _trace(tmp_path)
    assert _main(monkeypatch, "trace", "consistency", good, DEVICE) == 1
    out, err = capsys.readouterr()
    assert "✗ /dev/null: not a file" in err
    assert "1 run(s)" in err
    assert out.strip()


@pytest.mark.parametrize("flag", ["--outcomes", "--contract"])
def test_trace_consistency_refuses_a_device_as_outcomes_or_contract(monkeypatch, tmp_path, capsys, flag):
    good = _trace(tmp_path)
    assert _main(monkeypatch, "trace", "consistency", flag, DEVICE, good) == 2
    assert f"Error: {flag} /dev/null: not a file" in capsys.readouterr().err


@pytest.mark.parametrize("argv, flag", [
    (["eval", "personas", "validate", "--file"], "--file"),
    (["report", "generate", "--product", "p", "--questions", "q.json", "--format", "markdown", "--out", "r.md",
      "--eval"], "--eval"),
], ids=["personas-validate", "report-generate"])
def test_json_nested_past_the_decoder_limit_is_bad_json_not_a_crash(monkeypatch, tmp_path, capsys, argv, flag):
    """Nesting past the JSON decoder's recursion limit exits 2 naming the file (the shared reader's contract);
    it used to escape as a RecursionError, exit 5, at these sites."""
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert _main(monkeypatch, *argv, str(deep)) == 2
    err = capsys.readouterr().err
    # The decoder's own words for the overflow vary by Python (3.14 says "Stack overflow"), so pin the file and the exit only.
    assert f"Error: {flag} {deep}: " in err and "Traceback" not in err
