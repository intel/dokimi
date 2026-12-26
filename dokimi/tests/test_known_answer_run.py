# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run with a known answer: the writers of one result file print the same numbers (#1815, part of #1595).

``evaluate`` and ``arms run`` run on one fake model that answers and judges (``llm.use_adapter``). It knows a
planted fact only when the doc that holds it is in its prompt, and judges 85 for the right answer and 35 for any
other, plus noise from a hash of the question and the answer, so both flows score one answer the same. The doc
source, the answer and judge loops, the result files, the statistics and the writers are the tree's own code.
Each scenario is run once; the relations are checked on what the writers print:

- every writer of the eval file prints the same context mean, baseline mean and delta (the pipeline's summary,
  ``report generate`` as JSON and as Markdown, ``report eval``, ``dashboard generate`` as JSON and as DASHBOARD.md,
  and the closing lines of the judge step, in the pipeline and in ``eval score pointwise``), the two decimals of
  ``baseline save`` and ``baseline compare`` agree with them within 0.05, and every writer of the arms file
  prints the same (``report model-compare``, the ``arms run`` report, its console summary);
- a printed delta is the difference of the means printed beside it, within the rounding;
- one row is excepted from both: when the context arm lacks a pair, the ``arms run`` Summary prints the baseline's
  mean over every question the baseline scored, with the note of ``report/arms_pairs.py`` (#1584);
- ``evaluate`` and ``arms run``, neither given ``--top-k``, print the same numbers on the same docs: both ask the
  doc source for the default 3 docs (#1969);
- swapping the conditions in a file swaps the means and flips the sign of the delta;
- the planted fact gives an interval above 0 and the placebo one that holds 0, read from ``report eval``.

Left out:

- ``benchmark run --reps N``'s mean of the runs' context means (``commands/benchmark.py``, ``_run_reps``): it reads
  ``with_avg`` of the pipeline's own result, the number the pipeline's summary prints, and averages it over the runs.
- An HTML report of ``report/generator.py``: ``report generate`` writes Markdown and JSON only.
- A verdict from the arms flow: one run prints ``1 run`` in its Sig. column, so it needs ``arms run --reps 2``.
- The other partial outcomes (an answer call that raises, an answer cut at the output ceiling, a judge reply that
  is not JSON, a judge call that raises): they add 14 s and found nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from dokimi import caching, cli, llm, records
from dokimi.metrics.usage import UsageRecord
from dokimi.report.arms_pairs import PAIRS_NOTE

PRODUCT = "Zentrix"
MODULES = ["Aster", "Birch", "Cedar", "Dahlia", "Elm", "Fern", "Gorse", "Hazel", "Iris", "Juniper", "Kelp", "Lotus"]
CODES = {m: f"ZQX-{1000 + 37 * i}" for i, m in enumerate(MODULES, 1)}
FILLER = ("Zentrix modules are configured through the zentrix.toml file. Each module keeps its own section "
          "with a name, a priority and the code that unlocks it. ") * 3
QUESTION = "What is the activation code of Zentrix module {m}? Give the code exactly. [set 0]"
ASKED = re.compile(r"activation code of Zentrix module (\w+)\? Give the code exactly\. \[set 0\]")
TOLERANCE = 0.15  # three numbers, each rounded to 0.1
# llm.Request has no task field, so the model tells the calls apart by these phrases of the prompts; a reworded prompt changes them here.
JUDGE_PROMPT = "evaluating the quality of an answer"
PERSONA_PROMPT = "identifying user personas"
QUESTIONS_PROMPT = "generating technical questions"

Triple = tuple[Optional[float], Optional[float], Optional[float]]  # context mean, baseline mean, delta


@dataclass(frozen=True)
class Scenario:
    planted: bool = True
    empty: frozenset[tuple[str, str]] = frozenset()  # (module, arm) pairs whose answer is empty


SCENARIOS = {
    "planted": Scenario(),
    "placebo": Scenario(planted=False),
    "baseline_gap": Scenario(empty=frozenset({("Aster", "baseline")})),
    "context_gap": Scenario(empty=frozenset({("Aster", "context")})),
}


# ── The model ──────────────────────────────────────────────────────────────────────────────────────────────


def _text(request: llm.Request) -> str:
    parts: list[str] = []
    for message in request.messages:
        content = message.get("content")
        if isinstance(content, list):
            parts.extend(b.get("text", "") for b in content if isinstance(b, dict))
        elif content:
            parts.append(str(content))
    return "\n".join(parts)


class KnownAnswerModel:
    """Answers from its prompt only, judges by the code the answer names. Anything else it is asked gets ``{}``."""

    def __init__(self, empty: frozenset[tuple[str, str]], noise: int = 10) -> None:
        self.empty, self.noise = empty, noise

    def __call__(self, request: llm.Request) -> llm.Reply:
        text = _text(request)
        if JUDGE_PROMPT in text:
            reply = self._judge(text)
        elif ASKED.search(text):
            reply = self._answer(text)
        elif PERSONA_PROMPT in text:  # one persona, so the run reaches the golden questions
            reply = json.dumps({"personas": [{"id": "integrator", "name": "Integrator", "description": "wires",
                                              "skill_level": "intermediate", "concerns": [], "typical_questions": []}]})
        elif QUESTIONS_PROMPT in text:  # none generated: the set is the golden one
            reply = "[]"
        else:
            reply = "{}"
        usage = UsageRecord(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.0,
                            model=request.model, provider=request.provider)
        return llm.Reply(text=reply, usage=usage, finish_reason="stop")

    def _answer(self, text: str) -> str:
        asked = ASKED.search(text)
        assert asked, "the caller found the question"
        module = asked.group(1)
        arm = "context" if "# Zentrix module" in text else "baseline"
        if (module, arm) in self.empty:
            return ""
        found = re.search(rf"activation code of Zentrix module {module} is (ZQX-\d+)", text)
        if found:
            return f"FOUND: the activation code of module {module} is {found.group(1)}. Put it in zentrix.toml."
        return f"NOTFOUND ({arm}): I do not know the activation code of module {module}; ask the vendor."

    def _judge(self, text: str) -> str:
        answer = re.search(r"(FOUND: the activation code of module (\w+) is (ZQX-\d+)|NOTFOUND \(\w+\)[^\n]*)", text)
        question = ASKED.search(text)
        key = (question.group(0) if question else "") + "|" + (answer.group(1) if answer else "")
        right = bool(answer and answer.group(2) and CODES.get(answer.group(2)) == answer.group(3))
        jitter = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) % (2 * self.noise + 1) - self.noise
        score = max(0, min(100, (85 if right else 35) + jitter))
        return json.dumps({"correctness": score, "completeness": score, "specificity": score, "code_quality": score,
                           "actionability": score, "factual_grounding": score, "aggregate": score,
                           "reasoning": "known answer"})


# ── Inputs and the CLI ─────────────────────────────────────────────────────────────────────────────────────


def write_inputs(root: Path, planted: bool) -> tuple[Path, Path]:
    """The golden questions and one doc per module. The placebo has the same words and lengths, the code replaced."""
    docs = root / "docs"
    docs.mkdir(parents=True)
    for m in MODULES:
        fact = f"The activation code of Zentrix module {m} is {CODES[m]}."
        if not planted:
            fact = f"The activation code of Zentrix module {m} is kept by the vendor."[:len(fact)].ljust(len(fact), ".")
        (docs / f"module_{m}.md").write_text(f"# Zentrix module {m}\n\nThe {m} module of Zentrix. {FILLER}\n\n{fact}\n",
                                             encoding="utf-8")
    questions = [{"id": f"zen-{m}-0", "text": QUESTION.format(m=m), "persona": "integrator",
                  "category": "configuration", "difficulty": ("easy", "medium", "hard")[i % 3]}
                 for i, m in enumerate(MODULES)]
    path = root / "questions.json"
    path.write_text(json.dumps({"library": PRODUCT, "description": "known answer", "questions": questions}),
                    encoding="utf-8")
    return docs, path


def run_cli(argv: list[str], model: Optional[KnownAnswerModel] = None) -> dict[str, Any]:
    """``dokimi *argv`` in this process, with the model as the LLM adapter; its exit code and what it printed."""
    out, err = io.StringIO(), io.StringIO()
    code: Any = 0
    old = sys.argv
    sys.argv = ["dokimi", *argv]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), contextlib.ExitStack() as stack:
            if model is not None:
                stack.enter_context(llm.use_adapter(model))
            try:
                cli.main()
            except SystemExit as stop:
                code = 0 if stop.code is None else stop.code if isinstance(stop.code, int) else 1
    finally:
        sys.argv = old
    return {"code": code, "out": out.getvalue(), "err": err.getvalue()}


def artifact(run_dir: Path, kind: str) -> Path:
    """The file of the ``kind`` artifact that the run directory's ``run.json`` lists."""
    listed = [a["path"] for a in json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["artifacts"]
              if a["kind"] == kind]
    assert len(listed) == 1, f"{run_dir}/run.json lists {listed} for {kind}"
    return run_dir / listed[0]


def ok(run: dict[str, Any], what: str) -> dict[str, Any]:
    assert run["code"] == 0, f"{what} exited {run['code']}: {run['err'][-600:]}"
    return run


def scored(run: dict[str, Any], what: str, sc: Scenario) -> dict[str, Any]:
    """A scenario with an empty answer has lost that call: the leaf exits 1 once its files are written."""
    if not sc.empty:
        return ok(run, what)
    assert run["code"] == 1, f"{what} exited {run['code']}: {run['err'][-600:]}"
    assert re.search(r"^1 of \d+ model call\(s\) failed; the result is in ", run["err"], re.M), run["err"][-600:]
    return run


# ── The writers: the context mean, the baseline mean and the delta each one prints ────────────────────────


NUM = r"([+-]?\d+(?:\.\d+)?|—|-)"


def _f(s: str) -> Optional[float]:
    return None if s in ("—", "-") else float(s.strip("*"))


def _triple(m: Optional[re.Match], order: tuple[int, int, int], what: str) -> Triple:
    assert m, f"{what}: the numbers are not where the writer prints them"
    context, baseline, delta = (_f(m.group(i)) for i in order)
    return context, baseline, delta


def printed_by_pipeline(out: str) -> Triple:
    m = re.search(r"Results:\s*\n\s*Context avg:\s*" + NUM + r"\s*\n\s*Baseline avg:\s*" + NUM + r"\s*\n\s*Delta:\s*" + NUM, out)
    return _triple(m, (1, 2, 3), "the pipeline's summary")


def printed_by_generate(eval_file: Path, questions: Path, out: Path) -> Triple:
    ok(run_cli(["report", "generate", "--product", PRODUCT, "--eval", str(eval_file), "--questions", str(questions),
                "--out", str(out), "--format", "json"]), "report generate")
    stats = json.loads(out.read_text(encoding="utf-8"))["stats"]
    return stats["with_docs"]["avg"], stats["without_docs"]["avg"], stats["delta"]["avg"]


def printed_by_report_eval(eval_file: Path, out: Path) -> tuple[Triple, str]:
    ok(run_cli(["report", "eval", "--product", PRODUCT, "--eval", str(eval_file), "--name", "a", "--out", str(out)]),
       "report eval")
    md = out.read_text(encoding="utf-8")
    m = re.search(r"\| \*\*All\*\* \| [^|]+ \| " + NUM + r" \| " + NUM + r" \| \*\*" + NUM + r"\*\* \|", md)
    return _triple(m, (1, 2, 3), "report eval's All row"), md


def printed_by_dashboard(results_dir: Path, out: Path) -> tuple[Triple, Triple, Triple]:
    """dashboard.json, then DASHBOARD.md's Overview row and its product section."""
    ok(run_cli(["dashboard", "generate", "--results-dir", str(results_dir), "--out-dir", str(out)]), "dashboard")
    product = json.loads((out / "dashboard.json").read_text(encoding="utf-8"))["products"][0]
    md = (out / "DASHBOARD.md").read_text(encoding="utf-8")
    row = re.search(r"\| \*\*[^*|]+\*\* \| " + NUM + r" \| " + NUM + r" \| " + NUM + r" \|", md)
    section = re.search(r"Context-arm score\*\*: " + NUM + r"/100\n- \*\*Baseline score\*\*: " + NUM
                        + r"/100\n- \*\*Delta \(context benefit\)\*\*: " + NUM + r"\n", md)
    return ((product["avg_with_docs"], product["avg_without_docs"], product["avg_delta"]),
            _triple(row, (1, 2, 3), "DASHBOARD.md's Overview row"),
            _triple(section, (1, 2, 3), "DASHBOARD.md's product section"))


def printed_by_markdown_report(eval_file: Path, questions: Path, out: Path) -> Triple:
    ok(run_cli(["report", "generate", "--product", PRODUCT, "--eval", str(eval_file), "--questions", str(questions),
                "--out", str(out), "--format", "markdown"]), "report generate --format markdown")
    m = re.search(r"\| Average \| " + NUM + r" \| " + NUM + r" \| \*\*" + NUM + r"\*\* \|",
                  out.read_text(encoding="utf-8"))
    return _triple(m, (1, 2, 3), "the Markdown report's Average row")


def printed_by_closing_lines(out: str, what: str) -> Triple:
    """The judge step's closing lines (``orchestrator/arm_answering.py``, ``eval/judge.py``)."""
    m = re.search(r"Evaluation complete:\s*\n\s*Context avg:\s*" + NUM + r"\s*\n\s*Baseline avg:\s*" + NUM
                  + r"\s*\n\s*Average delta:\s*" + NUM, out)
    return _triple(m, (1, 2, 3), what)


def printed_by_pointwise(answers_file: Path, out: Path, model: "KnownAnswerModel") -> Triple:
    run = ok(run_cli(["eval", "score", "pointwise", "--product", PRODUCT, "--answers", str(answers_file), "--out",
                      str(out), "--judge", "openai/judge-m", "--concurrency", "2"], model), "eval score pointwise")
    return printed_by_closing_lines(run["out"], "eval score pointwise's closing lines")


def printed_by_baseline(eval_file: Path, name: str) -> dict[str, Triple]:
    """``baseline save``'s line and the Current column of ``baseline compare``'s table: two decimals each."""
    saved = ok(run_cli(["baseline", "save", "--from-eval", str(eval_file), "--name", name]), "baseline save")
    m = re.search(r"with=" + NUM + r"\s+without=" + NUM + r"\s+delta=" + NUM, saved["out"])
    compared = ok(run_cli(["baseline", "compare", "--eval", str(eval_file), "--baseline", name]), "baseline compare")
    table = re.search(r"Context avg\s+" + NUM + r"\s+" + NUM + r"\s+\S+\s*\n\s*Baseline avg\s+" + NUM + r"\s+" + NUM
                      + r"\s+\S+\s*\n\s*Avg delta\s+" + NUM + r"\s+" + NUM, compared["out"])
    assert table, f"baseline compare's table is not where it is printed:\n{compared['out'][-600:]}"
    return {"baseline save": _triple(m, (1, 2, 3), "baseline save's line"),
            "baseline compare": (_f(table.group(2)), _f(table.group(4)), _f(table.group(6)))}


def printed_by_arms_report(md: str) -> Triple:
    base = re.search(r"\| `baseline` \| " + NUM + r" \| \(baseline\)", md)
    docs = re.search(r"\| `docs` \| " + NUM + r" \| " + NUM + r" \|", md)
    assert base and docs, f"the Summary table of the arms report has no baseline and docs rows:\n{md[:1500]}"
    return _f(docs.group(1)), _f(base.group(1)), _f(docs.group(2))


def printed_by_arms_console(out: str) -> Triple:
    m = re.search(r"Summary \(avg aggregate\):\s*\n\s*baseline\s+" + NUM + r"[^\n]*\n\s*docs\s+" + NUM
                  + r" \(delta " + NUM + r"\)", out)
    return _triple(m, (2, 1, 3), "the arms run console summary")


def printed_by_compare(arms_file: Path, out: Path) -> Triple:
    ok(run_cli(["report", "model-compare", "--regular-runs", str(arms_file), "--run-ids", "a", "--out", str(out)]),
       "report model-compare")
    md = out.read_text(encoding="utf-8")
    m = re.search(r"\| \*\*a\*\* \| (\d+) \| (\d+)[^|]* \| " + NUM + r" \| " + NUM + r" \| (?:\*\*)?" + NUM, md)
    return _triple(m, (3, 4, 5), "report model-compare's row")


# ── Swapping the conditions of a file ──────────────────────────────────────────────────────────────────────


def swapped_eval(eval_file: Path, out: Path) -> Path:
    data = json.loads(eval_file.read_text(encoding="utf-8"))
    for rec in data["evaluations"]:
        context, baseline = rec.pop(records.CONTEXT, None), rec.pop(records.BASELINE, None)
        rec[records.CONTEXT], rec[records.BASELINE] = baseline, context
        if isinstance(rec.get("delta"), (int, float)):
            rec["delta"] = -rec["delta"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data), encoding="utf-8")
    return out


def swapped_arms(arms_file: Path, out: Path) -> Path:
    data = json.loads(arms_file.read_text(encoding="utf-8"))
    data["baseline_arm"] = "docs"
    out.write_text(json.dumps(data), encoding="utf-8")
    return out


# ── The runs ───────────────────────────────────────────────────────────────────────────────────────────────


@dataclass
class Outcome:
    eval_writers: dict[str, Triple]
    swapped_eval_writers: dict[str, Triple]
    arms_writers: dict[str, Triple]
    judge_writers: dict[str, Triple]  # the closing lines of the judge step, from the answers
    baseline_writers: dict[str, Triple]  # two decimals
    swapped_baseline_writers: dict[str, Triple]
    swapped_compare: Triple
    report_eval_md: str
    arms_md: str
    arms_console: str
    one_armed: dict[str, int]  # per file: its records that carry no score in one condition


def count_one_armed(path: Path) -> int:
    return sum(sum(rec.score(c) is not None for c in rec.scores) < 2 for rec in records.load(path).records)


def eval_writers(eval_file: Path, questions: Path, results_dir: Path, tmp: Path) -> tuple[dict[str, Triple], str]:
    """What each writer of the eval file prints for it, and report eval's text. ``tmp`` is new for each call."""
    tmp.mkdir()
    report_eval, md = printed_by_report_eval(eval_file, tmp / "report-eval.md")
    dashboard, overview, section = printed_by_dashboard(results_dir, tmp / "dashboard")
    return {"report generate": printed_by_generate(eval_file, questions, tmp / "generate.json"),
            "report generate (markdown)": printed_by_markdown_report(eval_file, questions, tmp / "generate.md"),
            "report eval": report_eval,
            "dashboard": dashboard, "dashboard overview": overview, "dashboard section": section}, md


def run_scenario(root: Path, sc: Scenario) -> Outcome:
    docs, questions = write_inputs(root, sc.planted)
    pipeline_dir, runs = root / "pipeline", root / "runs"
    runs.mkdir()
    ev = scored(run_cli(["evaluate", "--product", PRODUCT, "--description", "A fictional accelerator SDK",
                     "--questions", str(questions), "--doc-source", f"local:{docs}", "--out-dir", str(pipeline_dir),
                     "--name", "ev", "--model", "openai/answer-m", "--judge", "openai/judge-m"],
                    KnownAnswerModel(sc.empty)), "evaluate", sc)
    eval_file, questions_file = artifact(runs / "ev", "eval"), artifact(runs / "ev", "questions")
    writers, report_eval_md = eval_writers(eval_file, questions_file, pipeline_dir, root / "w")
    writers["pipeline"] = printed_by_pipeline(ev["out"])
    swapped_dir = root / "swapped"
    swapped = swapped_eval(eval_file, swapped_dir / "eval" / "swapped.json")
    swapped_writers, _ = eval_writers(swapped, questions_file, swapped_dir, root / "sw")
    model = KnownAnswerModel(sc.empty)
    judge_writers = {"pipeline judge step": printed_by_closing_lines(ev["out"], "the pipeline's judge step"),
                     "eval score pointwise": printed_by_pointwise(artifact(runs / "ev", "answers"),
                                                                  root / "pointwise.json", model)}
    baselines, swapped_baselines = printed_by_baseline(eval_file, "b"), printed_by_baseline(swapped, "s")

    run = scored(run_cli(["arms", "run", "--product", PRODUCT, "--questions", str(questions), "--arm",
                      f"baseline,docs:local:{docs}", "--model", "openai/answer-m", "--judge", "--judge-model",
                      "judge-m", "--judge-provider", "openai", "--concurrency", "2", "--out-dir",
                      str(root / "arms"), "--out-md", str(root / "arms.md")], KnownAnswerModel(sc.empty)), "arms run", sc)
    arms_file = artifact(root / "arms", "arms")
    arms_md = (root / "arms.md").read_text(encoding="utf-8")
    (root / "mc").mkdir()
    return Outcome(
        eval_writers=writers, swapped_eval_writers=swapped_writers, judge_writers=judge_writers,
        baseline_writers=baselines, swapped_baseline_writers=swapped_baselines,
        arms_writers={"report model-compare": printed_by_compare(arms_file, root / "mc" / "a.md"),
                      "arms run report": printed_by_arms_report(arms_md),
                      "arms run console": printed_by_arms_console(run["out"])},
        swapped_compare=printed_by_compare(swapped_arms(arms_file, root / "swapped-arms.json"), root / "mc" / "s.md"),
        report_eval_md=report_eval_md, arms_md=arms_md, arms_console=run["out"],
        one_armed={"eval": count_one_armed(eval_file), "arms": count_one_armed(arms_file)})


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory):
    """Each scenario, run once for the module: the fake model sleeps and bills nothing, and nothing leaves the host."""
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
        mp.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _s: None))
        mp.setenv("OPENAI_API_KEY", "sk-known-answer")
        mp.setattr("dokimi.eval.reranker.SENTENCE_TRANSFORMERS_AVAILABLE", False)  # no embedding model, no download
        mp.setattr("dokimi.questions.validator.SENTENCE_TRANSFORMERS_AVAILABLE", False)
        mp.setattr("dokimi.questions.QuestionValidator._deduplicate", lambda self, qs, protect=None: (qs, []))
        found = {}
        for name, sc in SCENARIOS.items():
            root = tmp_path_factory.mktemp(name)
            mp.setenv("DOKIMI_RUNS_DIR", str(root / "runs"))
            mp.chdir(root)
            found[name] = run_scenario(root, sc)
        return found


@pytest.fixture(params=list(SCENARIOS))
def scenario(request, outcomes):
    return request.param, outcomes[request.param]


# ── The relations ──────────────────────────────────────────────────────────────────────────────────────────


def disagreement(writers: dict[str, Triple]) -> str:
    """Empty when every writer prints one triple, else each writer with what it prints."""
    if len(set(writers.values())) <= 1:
        return ""
    return "; ".join(f"{name} prints {t}" for name, t in writers.items())


def test_the_scenarios_leave_the_pairs_they_name_incomplete(scenario):
    name, outcome = scenario
    expected = 1 if name.endswith("_gap") else 0
    assert outcome.one_armed == {"eval": expected, "arms": expected}, f"{name}: records with one condition scored"


def test_writers_of_the_eval_file_print_the_same_numbers(scenario):
    name, outcome = scenario
    assert not (diff := disagreement(outcome.eval_writers)), f"{name}: one eval file, different numbers: {diff}"


def test_the_judge_step_closing_lines_print_the_numbers_of_the_eval_file_they_write(scenario):
    name, outcome = scenario
    writers = {"report eval": outcome.eval_writers["report eval"], **outcome.judge_writers}
    assert not (diff := disagreement(writers)), f"{name}: the judge step and the eval file, different numbers: {diff}"


def test_the_baseline_writers_print_the_numbers_of_the_eval_file_to_two_decimals(scenario):
    name, outcome = scenario
    reference = outcome.eval_writers["report eval"]
    for writer, printed in outcome.baseline_writers.items():
        assert printed == pytest.approx(reference, abs=0.051), f"{name}: {writer} prints {printed}, not {reference}"


def test_writers_of_the_arms_file_print_the_same_numbers_but_one_row(scenario):
    name, outcome = scenario
    writers = dict(outcome.arms_writers)
    if name == "context_gap":
        summary_context, summary_baseline, report_delta = writers.pop("arms run report")
        console_context, console_baseline, console_delta = writers.pop("arms run console")
        assert (console_context, console_baseline) == (summary_context, summary_baseline), "report and console differ"
        compare_context, compare_baseline, compare_delta = writers["report model-compare"]
        assert summary_context == compare_context, f"{name}: the context mean is over the pairs in both writers"
        assert (report_delta, console_delta) == (compare_delta, compare_delta), (
            f"{name}: the Summary's delta is paired: report {report_delta}, console {console_delta}, "
            f"model-compare {compare_delta}")
        assert summary_baseline != compare_baseline, (
            f"{name}: the Summary's baseline mean is over every question the baseline scored ({summary_baseline}), "
            f"model-compare's over the pairs ({compare_baseline}): the two must differ")
    assert not (diff := disagreement(writers)), f"{name}: one arms file, different numbers: {diff}"


def test_evaluate_and_arms_run_print_the_same_numbers_on_the_same_docs(scenario):
    name, outcome = scenario  # neither command is given --top-k: one default breadth for both (#1969)
    both = {"evaluate": outcome.eval_writers["pipeline"], "arms run": outcome.arms_writers["report model-compare"]}
    assert not (diff := disagreement(both)), f"{name}: the same docs, the same model, different numbers: {diff}"


def test_the_summary_says_when_its_baseline_covers_more_questions_than_the_pairs(scenario):
    name, outcome = scenario
    assert (PAIRS_NOTE in outcome.arms_md) == (name == "context_gap"), f"{name}: the note under the Summary"
    assert (PAIRS_NOTE in outcome.arms_console) == (name == "context_gap"), f"{name}: the note under the console summary"


def test_a_printed_delta_is_the_difference_of_the_means_beside_it(scenario):
    name, outcome = scenario
    printed = {**outcome.eval_writers, **outcome.judge_writers, **outcome.baseline_writers, **outcome.arms_writers}
    for writer, (context, baseline, delta) in printed.items():
        if name == "context_gap" and writer.startswith("arms run"):
            continue  # the excepted row: the baseline mean covers more questions than the delta does
        assert context is not None and baseline is not None and delta is not None, f"{name}: {writer} prints a dash"
        assert abs(context - baseline - delta) <= TOLERANCE, (
            f"{name}: {writer} prints {context} and {baseline} with delta {delta}, not {context - baseline:.1f}")


def test_swapping_the_conditions_swaps_the_means_and_flips_the_delta(scenario):
    name, outcome = scenario
    for writer, swapped in outcome.swapped_eval_writers.items():
        context, baseline, delta = outcome.eval_writers[writer]
        assert swapped == pytest.approx((baseline, context, -delta), abs=1e-6), (
            f"{name}: {writer} prints {swapped} for the swapped eval file, not {(baseline, context, -delta)}")
    for writer, swapped in outcome.swapped_baseline_writers.items():
        context, baseline, delta = outcome.baseline_writers[writer]
        assert swapped == pytest.approx((baseline, context, -delta), abs=1e-6), (
            f"{name}: {writer} prints {swapped} for the swapped eval file, not {(baseline, context, -delta)}")
    context, baseline, delta = outcome.arms_writers["report model-compare"]
    assert outcome.swapped_compare == pytest.approx((baseline, context, -delta), abs=1e-6), (
        f"{name}: report model-compare prints {outcome.swapped_compare} for the swapped arms file, "
        f"not {(baseline, context, -delta)}")


@pytest.mark.parametrize(("name", "holds_zero"), [("planted", False), ("placebo", True)])
def test_the_planted_fact_gives_an_interval_above_zero_and_the_placebo_one_with_zero(outcomes, name, holds_zero):
    ci = re.search(r"95% CI on the delta \| \[([-\d.]+), ([-\d.]+)\]", outcomes[name].report_eval_md)
    assert ci, f"{name}: report eval prints no interval of the delta"
    low, high = float(ci.group(1)), float(ci.group(2))
    assert (low <= 0 <= high if holds_zero else 0 < low <= high), f"{name}: report eval's interval is [{low}, {high}]"
