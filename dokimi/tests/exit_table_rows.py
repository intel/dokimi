# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The rows of the exit-code table: how each model command is driven and what docs/quickstart.md decides for it.

A row is a command, or one kind of call of a command. ``expected`` holds, per scenario, the code (or the set of
codes) the doc gives and the sentence that gives it; ``None`` is a cell the doc does not decide.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Union

import pytest

from dokimi import cli, llm
from dokimi.defaults import DEFAULT_GENERATOR_MODEL
from dokimi.metrics.usage import UsageRecord
from dokimi.repos.graders import main as graders_main
from dokimi.repos.graders import review
from tests.cli_paths import novelty_argv
from tests.exit_table_model import BY_ID, MakeReply, FaultModel
from tests.novelty_scripted import ROWS, SKILL, _one_atom_per_span, _scripted

Codes = Union[None, int, tuple[int, ...]]
Argv = Callable[[Path, float], list[str]]  # (a scratch directory, the --max-usd of the cell) -> CLI arguments

class Quote(str):
    """What a cell cites from the "Exit codes" section of docs/quickstart.md, with the fragments of it that are verbatim.

    The text is the table's reading of the doc, and may elide with ``...``; each fragment is a run of the doc's own
    words, and ``test_exit_table.py`` asserts every one is still in that section, so a doc edit fails the table.
    """

    fragments: tuple[str, ...]

    def __new__(cls, text: str, *fragments: str) -> "Quote":
        quote = super().__new__(cls, text)
        quote.fragments = fragments
        return quote


def _both(*quotes: Quote) -> Quote:
    return Quote("; ".join(quotes), *(f for q in quotes for f in q.fragments))


Q0 = Quote("0 | The command ran and, if it checks something, the check passed.",
           "The command ran and, if it checks something, the check passed.")
Q_BUDGET = Quote("3 | Inconclusive: the run stopped short because a budget ran out (`--max-usd`, or a call with no "
                 "price) and kept the partial output",
                 "Inconclusive: the run stopped short because a budget ran out (`--max-usd`, or a call with no price) "
                 "and kept the partial output")
Q_NOVELTY = Quote("`content novelty atoms`, `probe` and `analyze` and `skill routing` and `catalog routing` exit 3 when "
                  "the budget or an unpriced call stops them and they keep a partial file, and 1 when they keep "
                  "nothing ... or a permanent provider error stopped them",
                  "`content novelty atoms`, `probe` and `analyze` and `skill routing` and `catalog routing` exit 3 when "
                  "the budget or an unpriced call stops them and they keep a partial file, and 1 when they keep nothing",
                  "or a permanent provider error stopped them")
Q_TOOLS = Quote("`tools preference` exits 1 when every call failed and 3 when `--max-usd` or an unpriced model stopped "
                "it short",
                "`tools preference` exits 1 when every call failed and 3 when `--max-usd` or an unpriced model stopped "
                "it short")
Q_HITS = Quote("`repo hits judge --max-usd` exits 3 when the budget or an unpriced call stops it, and 1 when 3 judge "
               "calls in a row failed with one error",
               "`repo hits judge --max-usd` exits 3 when the budget or an unpriced call stops it, and 1 when 3 judge "
               "calls in a row failed with one error")
Q_PERSONAS = Quote("`eval personas discover` exits 3 when its `--max-usd` refuses the one call",
                   "`eval personas discover` exits 3 when its `--max-usd` refuses the one call")
Q_ROW1 = Quote("1 | ... a runtime failure the command reports (a model call, a model call that failed and the run went "
               "on, a run, a clone or fetch)",
               "a runtime failure the command reports (a model call, a model call that failed and the run went on, a "
               "run, a clone or fetch)")
Q_CRASH = Quote("a crash that escapes is 5", "a crash that escapes is 5")
Q_DRAFT = Quote("`eval draft-evals` exits 3 when a budget stops its drafting ... and 1 when a permanent provider error "
                "stops it or a draft call fails and the run goes on",
                "`eval draft-evals` exits 3 when a budget stops its drafting",
                "1 when a permanent provider error stops it or a draft call fails and the run goes on")
Q_ROW1_CRASH = _both(Q_ROW1, Q_CRASH)
Q_NOV_FAIL = Quote("a `skill routing`, `content novelty atoms`, `probe` or `analyze` or `catalog routing` run with a "
                   "failed model call ... exits 1 (and: 1 when ... a model call failed and the run went on)",
                   "`skill routing`, `content novelty atoms`, `probe` or `analyze` or `catalog routing` run with a "
                   "failed model call", "a model call that failed and the run went on")
Q_NOV_S7 = _both(Quote("Row 1: `skill routing`, `atoms`, `probe`, `analyze` and `catalog routing` ... a model call "
                       "that failed and the run went on is 1", "a model call that failed and the run went on"),
                 Q_CRASH)
Q_ITEM = Quote("Row 1: `tools preference` and `repo hits judge` record the failed item in their output and exit 0",
               "`tools preference` and `repo hits judge` record the failed item in their output and exit 0")
Q_ITEM_S7 = _both(Q_ITEM, Q_CRASH)
Q_1775 = Quote("1 ... a model call that failed and the run went on; `atoms`, `probe`, `analyze`: a probe answer or "
               "judge grade call, a faithfulness check call, the need-graph call, exits 1",
               "a model call that failed and the run went on",
               "(for `probe` and `analyze`, a probe answer or judge grade call too; for `atoms` and `analyze`, a "
               "faithfulness check call, and for `analyze` the need-graph call), exits 1")
Q_1853 = Quote("1 ... a model call that failed and the run went on (value, conflict, retention, second-judge calls: "
               "'a model call that failed and the run went on')", "a model call that failed and the run went on")
Q_QUESTIONS = Quote("After saving a report with failed model calls, either command exits 1.",
                    "After saving a report with failed model calls, either command exits 1.")
Q_QUESTIONS_CRASH = _both(Q_QUESTIONS, Q_CRASH)
Q_ANALYZE_CAP = Quote("`eval questions analyze` exits 1 on a mid-run budget stop and discards completed "
                      "classifications.",
                      "`eval questions analyze` exits 1 on a mid-run budget stop and discards completed "
                      "classifications.")
Q_REVIEW_CAP = Quote("`eval questions review` exits 3 if a mid-run stop leaves a checkpoint from this run, or 1 if it "
                     "saved no complete review.",
                     "`eval questions review` exits 3 if a mid-run stop leaves a checkpoint from this run, or 1 if it "
                     "saved no complete review.")
Q_FIRST_UNPRICED = Quote("A call with no price is a budget stop (row 3): when the very first call of `content novelty "
                         "atoms`, `probe` or `analyze`, `skill routing` or `catalog routing` has no price, they exit 3, "
                         "and the stop writes its partial file, which is kept even when the file holds nothing or one answer",
                         "A call with no price is a budget stop (row 3): when the very first call of `content novelty "
                         "atoms`, `probe` or `analyze`, `skill routing` or `catalog routing` has no price, they exit 3",
                         "the stop writes its partial file, which is kept even when the file holds nothing or one answer")
Q_PERSONAS_UNPRICED = Quote("`eval personas discover` prices its one call from the price list before it is made, so a "
                            "reply with no price is no stop for it: it writes its personas and exits 0",
                            "`eval personas discover` prices its one call from the price list before it is made, so a "
                            "reply with no price is no stop for it: it writes its personas and exits 0")
Q_UNPRICED_STOP = "`eval questions analyze` and `eval questions review` take a call with no price, the first or a later one, as a mid-run budget stop"
Q_ANALYZE_UNPRICED = Quote(f"{Q_UNPRICED_STOP}: `analyze` exits 1", Q_UNPRICED_STOP, "`analyze` exits 1")
Q_REVIEW_UNPRICED = Quote(f"{Q_UNPRICED_STOP}: `review` exits 3 when the stop leaves a checkpoint from this run and 1 "
                          "when no complete review was saved", Q_UNPRICED_STOP,
                          "`review` exits 3 when the stop leaves a checkpoint from this run and 1 when no complete "
                          "review was saved")

UNDECIDED =(None, Quote("the doc does not say"))


@dataclass
class Command:
    name: str
    argv: Argv
    base: Callable[[llm.Request], Any]
    expected: dict[str, tuple[Codes, Quote]]  # scenario -> (code, a set of allowed codes, or None; the doc sentence)
    make_reply: Optional[MakeReply] = None
    pricing_in_response: bool = False  # the usage is read off the reply's response object, not taken from the reply
    target: int = 2  # the prompt S3, S5 and S7 fault; a one-call command has only the first
    s2_from: int = 2  # S2: the number of the first reply with no price
    s6: tuple[int, float] = (1, 1.0)  # S6: the prompt that fails for good, and the --max-usd that then stops the run
    select: Optional[Callable[[llm.Request], bool]] = None  # a row for one kind of call: only these prompts fault
    only: Optional[tuple[str, ...]] = None  # scenarios this row runs (None: all nine)
    group: str = "base"
    caps: dict[str, float] = field(default_factory=dict)  # a scenario's own --max-usd, over the scenario's
    saved: dict[str, bool] = field(default_factory=dict)  # scenario -> whether ``report.json``, the --out, exists after


def _cap(cap: float) -> list[str]:
    return ["--max-usd", f"{cap:g}"]


def _expect(**cells: tuple[Codes, Quote]) -> dict[str, tuple[Codes, Quote]]:
    return cells


# ── skill novelty, skill routing, catalog routing ───────────────────────────────────────────────────────────

def _atoms_base(request: llm.Request) -> str:
    prompt = llm.prompt_text(request)
    if "Does the source text below support" in prompt:
        return json.dumps({"verdict": "supported", "why": "verbatim"})
    return _one_atom_per_span(prompt)[0]


def _atoms_argv(tmp: Path, cap: float) -> list[str]:
    artifact = tmp / "rows.md"
    artifact.write_text(ROWS, encoding="utf-8")
    return [*novelty_argv("atoms"), "--artifact", str(artifact), "--model", "answerer-m", "--extract-model",
            "extractor-m", "--out", str(tmp / "atoms.json"), *_cap(cap)]


_NOVELTY_TRANSPORT = _scripted("informed")


def _novelty_base(request: llm.Request) -> str:
    return _NOVELTY_TRANSPORT(llm.prompt_text(request), None)[0]


def _skill_file(tmp: Path) -> Path:
    path = tmp / "accel-tuning" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(SKILL, encoding="utf-8")
    return path


def _make_atoms(tmp: Path, skill: Path) -> Path:
    """The atoms file that probe and shorten read, made by a model that never fails and is never capped."""
    atoms = tmp / "atoms.json"
    argv = [*novelty_argv("atoms"), "--artifact", f"skill:{skill}", "--model", "answerer-m", "--extract-model",
            "extractor-m", "--out", str(atoms)]
    with pytest.MonkeyPatch.context() as patch, llm.use_adapter(FaultModel(_novelty_base, BY_ID["S0"])):
        patch.setattr(sys, "argv", ["dokimi", *argv])
        cli.main()
    return atoms


def _probe_argv(tmp: Path, cap: float) -> list[str]:
    skill = _skill_file(tmp)
    atoms = _make_atoms(tmp, skill)
    return [*novelty_argv("probe"), "--artifact", f"skill:{skill}", "--atoms", str(atoms), "--model", "answerer-m",
            "--extract-model", "extractor-m", "--out", str(tmp / "probes.json"), "--concurrency", "1", *_cap(cap)]


def _judge2_argv(tmp: Path, cap: float) -> list[str]:
    return [*_probe_argv(tmp, cap), "--judge2", "judge2-m", "--judge2-frac", "1"]


def _shorten_argv(tmp: Path, cap: float) -> list[str]:
    skill = _skill_file(tmp)
    atoms = _make_atoms(tmp, skill)
    return [*novelty_argv("shorten"), "--artifact", f"skill:{skill}", "--atoms", str(atoms), "--model", "answerer-m",
            "--extract-model", "extractor-m", "--out", str(tmp / "short.md"), *_cap(cap)]


def _analyze_argv(tmp: Path, cap: float) -> list[str]:
    skill = _skill_file(tmp)
    return [*novelty_argv("analyze"), "--artifact", f"skill:{skill}", "--model", "answerer-m", "--extract-model",
            "extractor-m", "--out-dir", str(tmp / "run"), "--concurrency", "1", *_cap(cap)]


def _skill_dir(root: Path, name: str, description: str) -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n# B\n", encoding="utf-8")
    return d


def _routing_argv(tmp: Path, cap: float) -> list[str]:
    queries = tmp / "q.json"
    queries.write_text(json.dumps(["profile a binary", "tune a slow query", "record a perf profile"]), encoding="utf-8")
    a = _skill_dir(tmp, "a", "profile a binary with perf")
    b = _skill_dir(tmp, "b", "tune a database")
    return [*novelty_argv("routing"), f"skill:{a}", "--competitors", f"skill:{b}", "--queries", str(queries),
            "--model", "m", "--out", str(tmp / "routing.json"), *_cap(cap)]


def _catalog_argv(tmp: Path, cap: float) -> list[str]:
    for name, description in {"perf": "profile a slow binary with perf record and report",
                              "db": "tune a slow database query with an index"}.items():
        _skill_dir(tmp / "catalog" / "skills", name, description)
    queries = tmp / "queries.json"
    queries.write_text(json.dumps({"perf": ["profile a slow program", "find hot functions", "record a perf profile"],
                                   "db": ["add an index"]}), encoding="utf-8")
    return ["catalog", "routing", str(tmp / "catalog"), "--queries-by-skill", str(queries), "--model", "m",
            "--out", str(tmp / "o.json"), *_cap(cap)]


def _pick_base(_request: llm.Request) -> str:
    return json.dumps({"pick": 1})


# ── tools preference: its price comes off the response object ───────────────────────────────────────────────

class _Function:
    def __init__(self, name: str):
        self.name = name


class _ToolResponse:
    """The litellm response shape ``tools preference`` reads: one tool call, usage counts, a price (``_cost``)."""

    def __init__(self, name: str, cost: Optional[float]):
        call = type("Call", (), {"function": _Function(name)})()
        message = type("Message", (), {"content": "", "tool_calls": [call]})()
        self.choices = [type("Choice", (), {"message": message})()]
        self.usage = type("Usage", (), {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10})()
        self._cost = cost


def _tools_argv(tmp: Path, cap: float) -> list[str]:
    groups = Path(__file__).resolve().parent / "fixtures" / "tool_preference" / "groups.json"
    return ["tools", "preference", "--groups", str(groups), "--model", "m", "--reps", "1", "--factors", "assertive",
            "--concurrency", "1", "--out", str(tmp / "pref.json"), *_cap(cap)]


def _tools_base(request: llm.Request) -> str:
    return request.tools[-1]["function"]["name"]


def _tools_reply(_request: llm.Request, name: str, usage: UsageRecord) -> llm.Reply:
    return llm.Reply(text="", usage=usage, finish_reason="tool_calls", response=_ToolResponse(name, usage.cost_usd))


# ── repo hits judge ─────────────────────────────────────────────────────────────────────────────────────────

HITS_JUDGE = "anthropic/claude-opus-5-5"
HITS_TASK = "review_replay_pr3098"
HITS_GOLD = [{"id": f"g{i}", "file": "src/calc.py", "line": 10 * i, "kind": "correctness",
              "comment": f"finding {i} is wrong", "addressed": True} for i in (1, 2, 3)]


def _hits_cell(batch: Path, arm: str, spec: dict[str, Any], lines: tuple[int, ...]) -> None:
    """One replay cell graded by the real grader: its answer holds one finding per gold line."""
    findings = [{"file": "src/calc.py", "line": n, "severity": "minor", "rule": "", "message": f"finding {n // 10}"}
                for n in lines]
    answer = "Review done.\n```json\n" + json.dumps(findings) + "\n```\n"
    metrics, details = graders_main.split_result(review.grade_replay(spec, batch / "_eval" / "content" / "tasks" / HITS_TASK,
                                                                    answer))
    run = batch / f"{HITS_TASK}__{arm.replace(':', '-')}__m-1__r1"
    run.mkdir(parents=True)
    grade = {"status": "graded", "pass": None, "success": None, "score": metrics["recall"], "score_only": True,
             "reasons": []}
    record = {"task": HITS_TASK, "arm": arm, "model": "m-1", "rep": 1, "score_task": True, "grade": grade,
              "harness_version": "1.0", "score_max": 1.0, "model_resolved": None,
              "agent": {"cost_usd": 0.1, "num_turns": 10, "timed_out": False, "is_error": False, "rc": None,
                        "over_budget": False, "network": "none"}}
    for name, text in {"meta.json": "{}", "result.json": json.dumps(record), "task.json": json.dumps(spec),
                       "answer.txt": answer,
                       "grade.json": json.dumps({"schema": "repo_grade.v1", "grader": "dokimi:review_replay",
                                                 "pass": None, "metrics": metrics, "details": details,
                                                 "errors": []})}.items():
        (run / name).write_text(text, encoding="utf-8")


def _hits_argv(tmp: Path, cap: float) -> list[str]:
    batch = tmp / "replay"
    task_dir = batch / "_eval" / "content" / "tasks" / HITS_TASK
    task_dir.mkdir(parents=True)
    (task_dir / "gold.json").write_text(json.dumps(HITS_GOLD), encoding="utf-8")
    spec = {"id": HITS_TASK, "family": "review", "grader": "dokimi:review_replay",
            "score": {"metric": "recall", "max": 1}}
    (task_dir / "task.json").write_text(json.dumps(spec), encoding="utf-8")
    _hits_cell(batch, "guidance:none", spec, (10, 20))
    _hits_cell(batch, "guidance:raw", spec, (10, 20, 30))
    return ["repo", "hits", "judge", str(batch), "--judge", HITS_JUDGE, *_cap(cap)]


def _hits_base(_request: llm.Request) -> str:
    return json.dumps({"label": "same point", "reason": "the judge read the same point"})


# ── eval personas discover: one call, priced from the list before it is made ────────────────────────────────

PERSONAS_NO_LIST_PRICE = 5.0  # the cap of the cell whose model has no list price (S2)
PERSONAS_CAPS = {"S1": 0.000001, "S2": PERSONAS_NO_LIST_PRICE}


def _personas_argv(tmp: Path, cap: float) -> list[str]:
    model = "no-such-model-in-the-price-map" if cap == PERSONAS_NO_LIST_PRICE else DEFAULT_GENERATOR_MODEL
    return ["eval", "personas", "discover", "--product", "lib", "--out", str(tmp / "lib.json"), "--model",
            f"openai/{model}", "--description", "A library", *_cap(cap)]


def _personas_base(_request: llm.Request) -> str:
    persona = {"id": "hpc_dev", "name": "HPC Developer", "description": "Writes parallel loops.",
               "skill_level": "advanced", "concerns": ["overhead"], "typical_questions": ["How?"]}
    return json.dumps({"personas": [persona]})


# ── eval draft-evals: one draft and one self-check call per uncovered core or rare_critical node ─────────────

DRAFT_NEED_GRAPH = Path(__file__).parent / "fixtures" / "artifacts" / "need_graph.v1.json"  # n1 core, n2 rare_critical
DRAFT_CAPS = {"S1": 0.000001}  # the cap of the cell whose first call the budget refuses


def _draft_argv(tmp: Path, cap: float) -> list[str]:
    """A skill with one eval that maps to no node, so both graph nodes it lacks are drafted, and its map."""
    from dokimi.eval_coverage import graph_digest, read_eval_rows
    from dokimi.eval_coverage_map import PROMPT_VERSION, write_map
    skill = tmp / "skill"
    (skill / "evals").mkdir(parents=True)
    row = {"id": "e1", "prompt": "save a dpnp array", "expected_output": "uses asnumpy", "checks": ["uses asnumpy"]}
    (skill / "evals" / "evals.json").write_text(json.dumps({"skill_name": "x", "evals": [row]}), encoding="utf-8")
    graph_path = tmp / "need_graph.json"
    graph_path.write_text(DRAFT_NEED_GRAPH.read_text(encoding="utf-8"), encoding="utf-8")
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    (eval_row,) = read_eval_rows(skill)
    entry = {"source": eval_row.source, "id": eval_row.id, "row_digest": eval_row.digest,
             "graph_digest": graph_digest(graph), "model": DRAFT_MODEL, "prompt_version": PROMPT_VERSION, "draws": 1,
             "nodes": [], "confirmed_by": "model", "agreement": None}
    write_map(tmp / "coverage-map.json", [entry], [])
    return ["eval", "draft-evals", str(skill), "--graph", str(graph_path), "--draft-evals", str(tmp / "drafts.json"),
            "--extract-model", DRAFT_MODEL, *_cap(cap)]


DRAFT_MODEL = "amazon-bedrock/us.anthropic.claude-sonnet-5-5"


def _draft_base(request: llm.Request) -> str:
    """The drafter answers with a row for the node its prompt names; the mapper maps the row to that node."""
    prompt = llm.prompt_text(request)
    if "TARGET NODE (" in prompt:
        target = prompt.split("TARGET NODE (", 1)[1].split(")", 1)[0]
        marker = f"TARGET:{target}"
        return json.dumps({"prompt": f"Process a file for {target} ({marker})",
                           "expected_output": f"The agent handles {target} ({marker})",
                           "checks": [f"the agent handles {target}"]})
    eval_text = prompt.split("\nEVAL\n", 1)[1] if "\nEVAL\n" in prompt else ""
    return json.dumps({"nodes": [n.split(")", 1)[0] for n in eval_text.split("TARGET:")[1:] if n[:1] == "n"]})


def _novelty_cells(partial: Quote) -> dict[str, tuple[Codes, Quote]]:
    """A command that stops on the cap, an unpriced call or a permanent error and keeps a partial file."""
    return _expect(S0=(0, Q0), S1=(3, partial), S2=(3, partial), S3=(1, Q_NOVELTY), S4=(1, Q_NOVELTY), S5=(0, Q0),
                   S6=(1, Q_NOV_FAIL), S7=((1, 5), Q_NOV_S7), S8=(3, Q_FIRST_UNPRICED))


COMMANDS = [
    Command("skill novelty atoms", _atoms_argv, _atoms_base, _novelty_cells(Q_NOVELTY)),
    Command("skill novelty probe", _probe_argv, _novelty_base, _novelty_cells(Q_NOVELTY), s2_from=3, s6=(2, 2.0)),
    Command("skill novelty analyze", _analyze_argv, _novelty_base, _novelty_cells(Q_NOVELTY), s6=(2, 2.0)),
    Command("skill routing", _routing_argv, _pick_base, _novelty_cells(Q_NOVELTY)),
    Command("catalog routing", _catalog_argv, _pick_base, _novelty_cells(Q_NOVELTY)),
    Command("tools preference", _tools_argv, _tools_base,
            _expect(S0=(0, Q0), S1=(3, Q_TOOLS), S2=(3, Q_TOOLS), S3=(0, Q_ITEM), S4=(1, Q_TOOLS), S5=(0, Q0),
                    S6=(3, Q_TOOLS), S7=((0, 5), Q_ITEM_S7), S8=(3, Q_TOOLS)),
            make_reply=_tools_reply, pricing_in_response=True),
    Command("repo hits judge", _hits_argv, _hits_base,
            _expect(S0=(0, Q0), S1=(3, Q_HITS), S2=(3, Q_HITS), S3=(0, Q_ITEM), S4=(1, Q_HITS), S5=(0, Q0),
                    S6=(3, Q_HITS), S7=((0, 5), Q_ITEM_S7), S8=(3, Q_HITS))),
    Command("eval personas discover", _personas_argv, _personas_base,
            _expect(S0=(0, Q0), S1=(3, Q_PERSONAS), S2=(3, Q_BUDGET), S3=(1, Q_ROW1), S4=(1, Q_ROW1), S5=(0, Q0),
                    S6=(1, Q_ROW1), S7=((1, 5), Q_ROW1_CRASH), S8=(0, Q_PERSONAS_UNPRICED)), target=1,
            caps=PERSONAS_CAPS),
    Command("eval draft-evals", _draft_argv, _draft_base,
            _expect(S0=(0, Q0), S1=(3, Q_BUDGET), S2=(3, Q_BUDGET), S3=(1, Q_DRAFT), S4=(1, Q_DRAFT), S5=(0, Q0),
                    S6=(3, Q_BUDGET), S7=((1, 5), Q_ROW1_CRASH), S8=(3, Q_BUDGET)),
            caps=DRAFT_CAPS),
]

# ── Rows for the commands that PRs #1775, #1853 and #1908 fixed: one kind of call each ──────────────────────

def _kind(*needles: str, model: Optional[str] = None, starts: tuple[str, ...] = ()) -> Callable[[llm.Request], bool]:
    def pick(request: llm.Request) -> bool:
        text = llm.prompt_text(request)
        if model is not None and model not in (request.model or ""):
            return False
        if starts and not text.lstrip().startswith(starts):
            return False
        return all(n in text for n in needles)
    return pick


QUESTIONS = ["What is oneTBB?", "How to use parallel_for?", "Explain task_arena internals"]
ROLES = {"DOMAIN EXPERT": {"technical_accuracy": 80, "relevance": 80, "depth": 70},
         "USER ADVOCATE": {"realism": 75, "clarity": 85, "usefulness": 80},
         "QA ENGINEER": {"evaluability": 90, "answerability": 85, "specificity": 80}}


def _questions_argv(leaf: str) -> Argv:
    def argv(tmp: Path, cap: float) -> list[str]:
        q = tmp / "questions.json"
        q.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
        return ["eval", "questions", leaf, "--questions", str(q), "--product", "oneTBB", "--concurrency", "1",
                "--out", str(tmp / "report.json"), *_cap(cap)]
    return argv


def _classify_base(_request: llm.Request) -> str:
    return json.dumps({"difficulty": "beginner", "trivial": False, "reason": "test"})


def _review_base(request: llm.Request) -> str:
    text = llm.prompt_text(request)
    dims = next(d for heading, d in ROLES.items() if heading in text)
    return json.dumps({"reasoning": "ok", "flags": [], **dims})


KIND_SCENARIOS = ("S0", "S3", "S4", "S5", "S7")


def _kind_cells(quote: Quote) -> dict[str, tuple[Codes, Quote]]:
    """One kind of call: the cap scenarios would stop the run before it, so only S0, S3 to S5 and S7 run."""
    return {"S0": (0, Q0), "S3": (1, quote), "S4": (1, quote), "S5": (0, Q0), "S7": ((1, 5), Q_NOV_S7)}


def _kind_row(name: str, argv: Argv, select: Callable[[llm.Request], bool], quote: Quote, group: str) -> Command:
    return Command(name, argv, _novelty_base, _kind_cells(quote), select=select, only=KIND_SCENARIOS, target=1,
                   group=group)


COMMANDS += [
    Command("atoms: faithfulness call (#1775)", _atoms_argv, _atoms_base, _kind_cells(Q_1775),
            select=_kind("Does the source text below support"), only=KIND_SCENARIOS, target=1, group="1775"),
    _kind_row("probe: answer call (#1775)", _probe_argv, _kind(starts=("Reference material:", "Question:")),
              Q_1775, "1775"),
    _kind_row("analyze: need-graph call (#1775)", _analyze_argv, _kind("TASK NAME:"), Q_1775, "1775"),
    _kind_row("analyze: value call (#1853)", _analyze_argv, _kind("judge how it functions"), Q_1853, "1853"),
    _kind_row("shorten: retention call (#1853)", _shorten_argv, _kind("Can the STATEMENT be recovered"), Q_1853,
              "1853"),
    _kind_row("probe: second-judge call (#1853)", _judge2_argv, _kind(model="judge2-m"), Q_1853, "1853"),
    Command("eval questions analyze (#1908)", _questions_argv("analyze"), _classify_base,
            _expect(S0=(0, Q0), S1=(1, Q_ANALYZE_CAP), S2=(1, Q_ANALYZE_UNPRICED), S3=(1, Q_QUESTIONS),
                    S4=(1, Q_QUESTIONS), S5=(0, Q0), S6=(1, Q_QUESTIONS), S7=((1, 5), Q_QUESTIONS_CRASH),
                    S8=(1, Q_ANALYZE_UNPRICED)), group="1908"),
    Command("eval questions review (#1908)", _questions_argv("review"), _review_base,
            _expect(S0=(0, Q0), S1=(1, Q_REVIEW_CAP), S2=(1, Q_REVIEW_UNPRICED), S3=(1, Q_QUESTIONS),
                    S4=(1, Q_QUESTIONS), S5=(0, Q0), S6=(1, _both(Q_QUESTIONS, Q_REVIEW_CAP)),
                    S7=((1, 5), Q_QUESTIONS_CRASH), S8=(1, Q_REVIEW_UNPRICED)),
            group="1908", saved={"S1": False, "S2": False, "S6": False, "S8": False}),
    Command("eval questions review: a question reviewed before the stop (#1908)", _questions_argv("review"),
            _review_base, _expect(S1=(3, Q_REVIEW_CAP), S2=(3, Q_REVIEW_UNPRICED)), only=("S1", "S2"), group="1908",
            caps={"S1": 4.0}, s2_from=4, saved={"S1": True, "S2": True}),
]
BY_NAME = {c.name: c for c in COMMANDS}

#: The paid leaf (its path in the parser tree) each row drives.
LEAF_OF = {
    "skill novelty atoms": "content novelty atoms",
    "skill novelty probe": "content novelty probe",
    "skill novelty analyze": "content novelty analyze",
    "skill routing": "skill routing",
    "catalog routing": "catalog routing",
    "tools preference": "tools preference",
    "repo hits judge": "repo hits judge",
    "eval personas discover": "eval personas discover",
    "eval draft-evals": "eval draft-evals",
    "atoms: faithfulness call (#1775)": "content novelty atoms",
    "probe: answer call (#1775)": "content novelty probe",
    "analyze: need-graph call (#1775)": "content novelty analyze",
    "analyze: value call (#1853)": "content novelty analyze",
    "shorten: retention call (#1853)": "content shorten",
    "probe: second-judge call (#1853)": "content novelty probe",
    "eval questions analyze (#1908)": "eval questions analyze",
    "eval questions review (#1908)": "eval questions review",
    "eval questions review: a question reviewed before the stop (#1908)": "eval questions review",
}
