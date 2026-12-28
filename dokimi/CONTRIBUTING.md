<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Contributing

Thanks for your interest in improving dokimi. This guide covers the
mechanics; for architecture and design context start with
[docs/architecture.md](docs/architecture.md).

## License of contributions

By submitting a contribution you agree that it is licensed under the
[Apache License 2.0](../LICENSE), the same license as the project.

Every new file starts with the SPDX header, in its comment syntax (Markdown
uses an HTML comment, after any front matter):

```python
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
```

The year is the year the file is added. CI's license header step checks the
header; the files exempt (JSON, generated locks, text agents read verbatim,
changelog fragments) are listed in
[`.github/.licenserc.yaml`](../.github/.licenserc.yaml). `make ci-local` does
not run this job; check locally with Docker, from the root of a clone (in a
`git worktree` it also scans untracked files such as `.venv`):

```bash
docker run --rm -v "$PWD:/github/workspace" -w /github/workspace \
  apache/skywalking-eyes:0.9.0 -v error -c .github/.licenserc.yaml header check
```

## Development setup

With Python 3.11+:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"        # editable install + dev tooling
```

The package exposes a console entry point:

```bash
dokimi --help           # equivalent to `python -m dokimi`
```

Optional feature sets are available as extras: `ragas` (`eval score ragas`, which
`dev` includes), `ocr` (Docling ingestion), `mcp`, and `embeddings`. Install
what you need, e.g. `pip install -e ".[dev,ocr]"`.

## Before you open a PR

From the repo root, `make dev` builds `.venv` with CI's Python, the lock and
every CI tool; `make ci-local` then runs every PR workflow step (read from
`.github/workflows/`, so it cannot drift) and prints a pass/fail/skip table.
`make hooks` adds a pre-push hook with the fast offline subset. By hand,
the same checks CI runs are:

```bash
ruff check .                              # lint
mypy                                      # type check (config in pyproject.toml)
deptry .                                  # declared deps match the imports ([tool.deptry])
python -m dokimi.schema_check benchmarks/spec.v1.yaml     # validate the benchmark spec
python -m dokimi.config_check             # registry drift check
pytest                                    # tests (offline: connecting off loopback fails the test)
```

CI additionally holds a PR to:

- **Coverage of changed lines ≥ 80%** (when 20+ lines are measurable) —
  `diff-cover coverage.xml --compare-branch=<remote>/main` after
  `pytest --cov=dokimi --cov-branch --cov-report=xml` (CI measures it on the
  Python 3.14 leg), where `<remote>` is the remote pointing at `intel/dokimi`
  (`origin` in CI). `make ci-local` finds that remote by URL and prints the ref
  it compares against; pick another with `CI_LOCAL_ARGS='--remote <name>'`.
- **mypy on the whole package.** No module is exempt: fix the type errors rather
  than adding an `ignore_errors` override to `pyproject.toml` (`tests/test_mypy_config.py`
  fails on one).
- **The import contract.** `tests/test_import_architecture.py` holds the layers
  (front end → tracks → evaluation → components → foundation; nothing imports `cli` or
  `commands`), fails a new import cycle, and keeps provider SDKs behind `dokimi.llm` and
  child processes behind `dokimi.process`. Its baselines only shrink.
- **No growth in file length or complexity.** A first-party `.py` file over 800
  lines (1000 under `tests/`) or a function over cyclomatic complexity 10 (ruff's
  C901 count) fails `tests/test_growth_ratchet.py` unless `scripts/growth_baseline.json`
  records it; a recorded one may shrink, never grow, and its entry comes down with
  it (`python scripts/check_growth.py --update`). Raising or adding an entry needs a
  `"rationale"` of at most 300 characters. `--report` prints the totals; the static
  job adds them to its step summary.
- **Every UTF-8 encode and text write names its error handler.** The `Encoding error
  handlers` step (`python scripts/check_encoding_errors.py`, also in `make ci-local`)
  fails a `.encode()` or `.encode("utf-8")`, a `write_text(..., encoding="utf-8")` or a
  write-mode `open(..., encoding="utf-8")` in the package with no `errors=`, and
  names the file and line. A name that is not UTF-8 or a `"\ud800"` escape reaches such
  a site as a lone surrogate, which strict UTF-8 refuses with a traceback and exit 5
  (#1617). Use `errors="surrogatepass"` where the bytes go into a hash or digest (valid
  text hashes as before), `errors="replace"` where the text is written or sent (the
  surrogate becomes `?`), and `errors="strict"` where the raise is the guard. It has no
  baseline and no waiver (#1619).
- **Every directory listing reports a directory it cannot list.** The `Directory listings`
  step (`python scripts/check_listings.py`, also in `make ci-local`) fails an `os.walk`
  with no `onerror=` and a call of `.glob`, `.rglob` or `.iglob` in the package that has
  no row in `scripts/listing_baseline.txt`, and names the file, line and function. Such a
  call skips a directory it cannot list without an error, so the caller works on a smaller
  tree. Walk with an `onerror=` that reports, list through the helpers of
  `dokimi/digest_entries.py` (`listed_entries`, `children_matching`, `pack_files`), or add
  a row `path | function | reason` for review, where the reason starts with `handled:`,
  `benign (own directory):`, `benign (no result changes):`, `benign (package directory):`,
  `unclear:` or `bug:` and says what the code does. The baseline only shrinks: a row whose
  site is gone fails the check, which names the row to delete, and `BASELINE_ROWS` in the
  script is lowered with it (#1620).
- **A count read from a parsed harness or CLI result is a finite number of 0 or more.** The
  `Count reads` step (`python scripts/check_count_reads.py`, also in `make ci-local`) fails
  an `int(x)` of a value that is not a literal, a `len(...)` or a regular-expression group,
  in `dokimi/harnesses/` and `dokimi/llm_cli.py`, past the per-file counts of
  `scripts/count_reads_baseline.json`, and names the file and line. `json.loads` accepts
  `NaN` and `Infinity`, so `int()` raises `ValueError` or `OverflowError` out of the reader,
  and it takes `True` and a negative as a count (#1978, #1980, #2006). Read the
  count with `harnesses/claude_json._count`, which keeps a finite number of 0 or more (a
  fraction is truncated) and returns `None` for anything else. The
  baseline only shrinks (`--update` lowers it); a value that is not read from a document
  ends its line with `# count-ok: <reason>`.
- **A module that reads Markdown line numbers splits lines as Markdown does.** The
  `Line splits` step (`python scripts/check_line_splits.py`, also in `make ci-local`) fails
  a `.splitlines(` call, in `dokimi/` and `scripts/`, in a module that imports `markdown_it`
  or `dokimi.markdown_blocks`, past the per-file counts of
  `scripts/line_splits_baseline.json`, and names the file and line. `str.splitlines` also
  ends a line at a form feed, U+2028 and a few other characters where markdown-it-py does
  not, so a line number taken from it points at another line (#2237, #2289). Split with
  `dokimi.markdown_blocks.lines`. The baseline only shrinks (`--update` lowers it); a call
  whose line numbers never meet Markdown's ends its line with `# lines-ok: <reason>`.
- **Three Markdown readers agree with markdown-it-py on code, headings and comments.**
  `tests/test_markdown_reference.py` compares `novelty.spans.segment`,
  `repos.l0.markdown.split` and `novelty.routing.headings_as_queries` with the block tokens
  of `markdown-it-py`: which lines are code, headings and HTML comment blocks. Its inputs
  are the generated documents of `tests/markdown_constructs.py` (blocks in containers and
  indents, pairs, and a white space axis: tabs, a no-break space and quote markers spelled
  in several ways) and every Markdown file of
  the repository (a leading front matter block is cut). The known differences are rows of
  `tests/data/markdown_reference_baseline.txt`, which only shrinks; a group kept by design
  carries a `# kept:` line with its reason under its header. For a new discrepancy,
  fix the reader, or, where dokimi differs from CommonMark by design, add the row with a
  reviewer's say (it changes `BASELINE_ROWS` and `BASELINE_DIGEST`); for a row that passes
  now, delete it and lower `BASELINE_ROWS`. A reader is added as one function and one
  entry in `READERS` in `tests/markdown_reference.py`, its discrepancies as rows. Inline
  structure and the line numbers a reader reports are not compared (#1672).
- **The writers of one result file print the same numbers.** `tests/test_known_answer_run.py`
  runs `evaluate` and `arms run` on one fake model that knows a planted fact only when the doc
  that holds it is in its prompt, in four scenarios (the planted fact, a placebo, one baseline
  answer empty, one context answer empty). Every writer of the eval file (the pipeline's
  summary, `report generate`, `report eval`, `dashboard generate`) and of the arms file
  (`report model-compare`, the `arms run` report and console summary) prints the same context
  mean, baseline mean and delta, and a delta is the difference of the means beside it. One row
  is expected to differ: with the context arm short of a pair, the `arms run` Summary's
  baseline mean covers every question the baseline scored, with the note of
  `report/arms_pairs.py`. A new writer of either file joins the test (#1815).
- **No gate passes on a NaN.** `tests/test_gate_nonfinite.py` holds each entry of
  `tests/gate_registry.py` (a comparison that decides a verdict, an exit code, a pass
  flag or a spend stop) to one property: a NaN as the value or as the threshold gives a
  fail, a refusal with a named error or "not measured", never a pass, and an infinity
  passes only where the entry declares it with its reason (`+inf` meets a floor). Under
  `dokimi/gate/` a test collects every `Check` and fails on one with no entry or no line
  of `NOT_A_COMPARISON`; elsewhere a PR that adds such a comparison adds its entry. For a
  failure, make the gate fail, refuse or report "not measured" (`as_number(...,
  finite=True)` of `dokimi/gate/_numbers.py`, or a validating type of `cli_types`), or
  declare an infinity that is the plain reading. A pass that stays is a row of
  `tests/data/gate_nonfinite_baseline.txt`, which only shrinks (`BASELINE_ROWS`), with a
  reviewer's say; its reason starts with `guarded upstream:` (the entry calls the guard
  and the test asserts it refuses), `no input reaches it:` or `bug:` with the open
  issue (#1779).
- **Tests that fail loudly.** `pytest` fails a test that runs over 60 s
  (`@pytest.mark.timeout(N)` allows more), turns a warning into an error, and
  shuffles the test order (pytest-randomly). The header prints
  `--randomly-seed=N`; pass it to replay that order, or `-p no:randomly` for file
  order. A third-party warning gets a narrow `filterwarnings` ignore in
  `pyproject.toml` with the reason. The plugins come from `requirements-test.txt`:
  a venv without them stops with `Unknown config option: timeout`, so reinstall.
  `tests/conftest.py` imports litellm once at session start, so a warning its
  import raises fails the session under its own name, not whichever test imports it first.
- **Changed tests repeat.** The `Repeat changed tests` step (Python 3.14 leg, pull
  requests only) runs each `tests/test_*.py` the PR adds, modifies or renames 20 times
  under `-n auto` with `--randomly-seed` 1 to 20 (`scripts/repeat_changed_tests.py`), at
  most 10 files; the log names the rest. It stops at the first failing seed and prints it
  for replay. Run it locally with `python scripts/repeat_changed_tests.py --base <remote>/main`.
- **Not a PR check. Seeds run weekly.** The weekly and manual run of `ci.yml` also runs the `Tests (seed)`
  job: the whole suite on `main` (a manual run too, whichever branch it is started on) under `-n auto` in four legs, each with its own
  `--randomly-seed` (`GITHUB_RUN_NUMBER * 10 + leg`). The `Pick the seed` step prints the seed
  and the job summary shows it; replay a failing leg with `pytest -n auto --randomly-seed=<seed>`.
- **Not a PR check. Weekly calibration cells run weekly.** The weekly and manual run of `ci.yml` also runs the `Run weekly calibration cells` step on the Python 3.14 leg of `Tests`: `pytest -n auto -m weekly tests/test_calibration_registry.py`, the cells of the calibration registry (#2046) too slow for a PR, which skip themselves without `-m weekly`.
- **User outcomes hold.** `pytest --outcomes` checks each promise in
  `tests/outcomes/*.json` (what a doc tells the user, the code that keeps it,
  and evidence ids) against the tests that ran. A test claims an id with
  `@pytest.mark.outcome("<id>")`. An id no test claims, or a claimed test that
  fails, fails the job; if every claimed test is skipped, the job is inconclusive.
  `outcomes-result.json` says which. Changing a promised behaviour means changing
  the doc, the test and the contract together. `pytest --outcomes -m outcome` runs
  only the evidence. The same session checks the journey trace: each criterion
  in `tests/outcomes/journeys.yaml` with `enforce: true` needs its `cjm-*`
  evidence ids claimed by passing tests. It writes `--journeys-report`
  (default `journeys-result.json`, plus `.md`); see
  [traceability](docs/user-journeys/traceability.md#what-the-check-enforces).
- **Docs build** — `mkdocs build --strict`, from `dokimi/`. `make dev` already
  installs its packages with Python 3.13, and `make ci-local` runs it. The docs
  dependency lock targets Python 3.11.5 and later, the range supported by the
  patched SoupSieve dependency. To install the docs dependencies by hand, use
  `pip install --no-deps -r requirements.lock.txt -r requirements-docs.lock.txt`. It fails on
  a link or `#anchor` between pages that does not resolve, on a link into the
  source tree whose file does not exist (an anchor into such a file is not
  checked), and on a list that nests differently on the site than on GitHub
  (Python-Markdown wants nested items indented 4 spaces and a blank line before
  a list). A new page goes in two places: the `docs/documentation-index.md`
  index (`tests/test_docs_links.py` checks it) and `nav:` in `mkdocs.yml` (the
  build fails on a page missing from it). `mkdocs serve` previews the site.
- **Dependencies match the imports** — `deptry .` (config in `[tool.deptry]` of
  `pyproject.toml`). A third-party module the package, `cli.py` or `scripts/`
  imports is declared in `[project.dependencies]` and `requirements.txt` (or an
  extra), even when another dependency already pulls it in; a runtime dependency
  nothing imports is dropped; the `dev` extra's tools are never imported by the
  package. A dependency that is declared only to cap a transitive version gets a
  `per_rule_ignores` entry with the reason.
- **Workflow lint** — `zizmor --offline --min-severity medium .github/workflows actions`
  (from the repo root) when you edit a workflow or a composite action.
- **Changelog fragment** — a PR that changes the package (`dokimi/`) adds one to
  `changelog.d/` (`scriv create`) instead of editing `CHANGELOG.md`; see
  [changelog.d/README.md](changelog.d/README.md). A change with no user-visible
  effect gets the `skip-changelog` label instead; adding or removing the label re-runs the check.
- **Comment blocks of at most two lines** — `python scripts/check_comment_blocks.py
  --base <remote>/main --head HEAD`. A run of three or more `#` comment lines in a
  Python, shell, YAML or TOML file, a Makefile or a Dockerfile fails once the PR adds
  or edits a line in it, so shorten an old block when you edit it. Keep the reason,
  and link an issue or PR for the backstory.
- **Fix notice** (#1707) — `python scripts/fix_notice.py --base <remote>/main`. On a PR
  whose title (or, with none, first commit) starts with `fix`, it blames the package lines
  the PR deletes or rewrites at the merge base. It speaks when the commit that wrote most
  of them is a fix of the last 14 days and wrote 3 or more: "This PR rewrites 12 lines
  that #A wrote 3 days ago". It warns, in the job summary and as a notice, and a notice never
  fails the job (exit 0); exit 2 is a usage error or a base ref git does not know, and fails it;
  `make ci-local` runs it as `ci.yml:static / Fix notice`. In CI it reads the title the PR has when
  the run starts and dates the earlier fix against the PR's own head commit, not the merge commit;
  `ci.yml` does not run on a title edit, so a PR renamed to a fix gets the notice at its next push,
  reopen or label change. Then name the kind of
  input your bug belongs to, test the other members of that kind at the code you change,
  and list the shapes you test and those you leave out, with a reason, in the description.
  When the class was fixed before, add the class check with a baseline of the remaining
  sites, or say why no check fits.

**pre-commit.** `.pre-commit-config.yaml` at the repo root runs the fast
offline checks on the files a commit stages: `ruff check` (the version and
config CI uses), zizmor on the workflows and actions, YAML/JSON/TOML syntax, conflict
markers, files over 500 KB, and gitleaks on the staged changes (the
`Scan commits` step in `ci.yml`'s `static` job scans a PR's commits the same way). From the repo root:

```bash
pip install pre-commit && pre-commit install   # `make dev` already installs pre-commit
pre-commit run --all-files                     # the whole tree, as CI's pre-commit step does
```

mypy and pytest are not hooks: they need the full environment and pytest takes
minutes. `make ci-local` runs both; `make hooks` runs mypy before a push.

**Mutation of changed lines.** On every pull request, `ci.yml`'s `mutation-diff` job runs
`scripts/mutate_changed.py`: it mutates the package lines the PR changes and runs the tests
covering each. The surviving mutants go to its step summary and to one sticky PR comment that
`cli-interface-comment.yml` posts from the job's artifact (the job itself holds a read-only
token, fork PRs included); it is updated on every push and marked clean once none survives. The job also keeps its whole report (`mutation-diff.json`: every mutant with its path and status, the inconclusive ones too) for 35 days as the artifact `mutation-diff-report`, which nothing posts. A
survivor that cannot change behaviour takes `# mutation-ok[<operator>]: <reason>` at the end of
its line or alone on the line above, naming the survivor's operator (several: `[a, b]`); only
that operator's mutants on the line are then listed as waived with the reason. A `mutation-ok`
with no operator, an unknown one or no reason waives nothing and is listed. The job is warn-only until the repository variable `MUTATION_GATE` is
set: `scoped` fails it on an unwaived survivor under a path of `scripts/mutation_gate_paths.txt` (the modules that decide a number, a verdict or an exit code;
a change to that list is reviewed) and reports one elsewhere as a warning; `true` fails it on an unwaived survivor anywhere; any other value is warned
about in the job's log and gates nothing. A person sets the variable, after the team agrees to the trial of four weeks (X069 in the research register).
When the job fails, the survivors marked `yes` in the Gated column of its summary (or the `::error` lines) are the cause: add an assertion that kills the mutant, or,
when the change cannot alter behaviour, a `# mutation-ok[<operator>]: <reason>` with the survivor's operator and a reason, not a bare `mutation-ok`, which waives nothing.
An `inconclusive` survivor fails nothing. It ships off: replayed on
ten merged PRs, 7 leave a survivor, most of them a clause of a condition no test needs.

**Mutation pilot.** mutmut (pinned in `requirements-mutation.txt`, locked apart from the tools lock) mutates the
measurement core: the statistics in `dokimi/eval/stats.py` and
`binary_stats.py`, the score, regression, critical-band and trust gates in
`dokimi/gate/` (not `novelty_gate.py`) and the response-cache key in
`dokimi/caching.py` (the list is `only_mutate` under `[tool.mutmut]` in
`pyproject.toml`). A mutant that survives is a change to that code, such as
a flipped comparison, an off-by-one or a dropped term, that no test notices.
The `mutation` workflow runs it weekly and on demand and writes the score per
module and the survivors to the job summary; it never fails a build. From
`dokimi/`: `mutmut run --max-children 8`, then `mutmut results` and
`mutmut show <name>` for a survivor's diff. A test that kills a survivor
asserts the value the mutant changes. Some survivors are equivalent (the mutant
computes the same result, e.g. a `<` that differs only at a value no input
reaches); leave those alone. `mutants/` is scratch and git-ignored.

**Fuzzing.** [atheris](https://github.com/google/atheris) fuzzes the parsers
that read untrusted text: judge and agent replies (`llm_json`, the YES/NO, A/B
and retention verdicts, `parse_json`) and Markdown frontmatter. Each target in
`fuzz/targets.py` asserts the parser's contract: its documented return type, or
its documented error, for any input. The `fuzz` workflow runs them for 60 s on a
pull request that touches those parsers and 10 minutes weekly, and uploads a
crashing input; `tests/test_fuzz_targets.py` replays `fuzz/corpus/` and
Hypothesis text through the same targets in every test run. Locally (Linux
x86_64, CPython 3.12+): `pip install --require-hashes -r
requirements-fuzz.lock.txt`, then from `dokimi/` `PYTHONPATH=. python
fuzz/fuzz_parsers.py fuzz/corpus -max_total_time=60`, and `PYTHONPATH=. python fuzz/fuzz_parsers.py crash-<sha1>` to replay a
crash. A new parser of untrusted text gets a target and seeds (byte 0 is the
target's index in `targets.NAMES` (append-only), the rest is the UTF-8 text; see
`targets.decode`).

Dependencies install from `requirements.lock.txt`; the docs build's from
`requirements-docs.lock.txt` on top of it, and the tools CI, `make dev`, the
release job and the eval image use (`requirements-ci.txt`) from
`requirements-ci.lock.txt`. That lock also pins the build backend, setuptools:
package-smoke and the release job build with `python -m build --no-isolation`,
so the published sdist and wheel are not built by a backend resolved fresh from
PyPI. The core lock, `requirements-core.lock.txt` (input `requirements-core.txt`: the
same ranges of PyYAML, jsonschema, regex, markdown-it-py and packaging as
`requirements.txt`), supports the guidance-only path (`eval check --schema-only`,
`repo scan`, `report summary`) and offline `skill drift` replay.
`actions/setup` installs it for `deps: core`, which the `validate` and
`scan` jobs of `repo-eval.yml` pass; `deps: full`, the default and what `tasks-check`
uses, installs `requirements.lock.txt`. ci.yml's `core-lock` job installs only the core
lock and runs those commands on `tests/fixtures/core_lock_guidance/`, so an import of
a full dependency on that path fails there. The mutation workflow adds mutmut's closure
(`requirements-mutation.txt`) from `requirements-mutation.lock.txt`, and the
fuzz workflow atheris from `requirements-fuzz.lock.txt` (compiled for Linux
x86_64: atheris has no sdist), which nothing else installs, and pip-audit audits with the others. The conda-lock workflow installs py-rattler and PyYAML
(`requirements-conda-lock.txt`) from `requirements-conda-lock.lock.txt` with
`--no-deps --require-hashes`. When you change a range in
`requirements*.txt`, regenerate the lock with the command in its header: run it
from `dokimi/`, and add `--upgrade` to pick up new versions (without it, uv
keeps the current pins). The main and tools lock headers pass
`--override=requirements-overrides.txt`, which keeps filelock at 4.2.1 or later
against the `filelock<4.0` cap of litellm before 1.108.4. Every install of
`requirements.lock.txt` still passes `--no-deps` until
[#383](https://github.com/intel/dokimi/issues/383) drops both (`SECURITY.md` says
why). The command's `--exclude-newer=P7D` skips releases
less than 7 days old; if a security fix is newer than that, its vulnerability PR
fails to resolve, so regenerate the lock by hand without the flag. The docs lock
and the tools locks (`requirements-ci.lock.txt`, `requirements-core.lock.txt`,
`requirements-mutation.lock.txt`, `requirements-fuzz.lock.txt`) are constrained to the main one,
so regenerate them (command in each header, the docs lock after the tools lock)
after the main lock changes too; on a `renovate/**` branch the
`conda-lock-renovate.yml` workflow does it (`scripts/resolve_stacked_locks.py`,
without `--upgrade`), by hand anywhere else.
`tests/test_dependency_locks.py` fails while a pin they share differs.

Renovate (`.github/renovate.json5`) proposes updates on Mondays for releases at
least 7 days old: one grouped PR for all minor and patch updates, one PR per
major, a monthly lock refresh, and security fixes as soon as an advisory
appears. A pre-commit hook rev and the tool's pin in `requirements-ci.txt` (the
tools lock CI and `.agent-eval/Dockerfile` install) come in one PR of their own
for ruff and zizmor, with ruff's pin in the dev extra too; gitleaks in
the gitleaks pin in `ci.yml` follows the same rule. Renovate compiles the main
lock, but not the stacked ones in constraint order (it skips the fuzz lock), so the
workflow above re-solves them on its branch; pip-audit in CI audits them too.

Guidelines:

- **Open PRs from a fork.** Push your branch to your fork of `intel/dokimi`
  and open the PR against `main`. Don't push branches to `intel/dokimi`
  itself, even if you have write access. The rule is for contributors and
  agents; bot update branches (`dependabot/*`, `renovate/*`) are the
  exception. From a clone of `intel/dokimi`:

  ```bash
  gh repo fork --remote --remote-name fork   # adds the fork as `fork`; origin stays intel/dokimi
  git push -u fork <branch>
  gh pr create -R intel/dokimi --base main --head <you>:<branch>
  ```

  Without `--remote-name fork`, `gh repo fork --remote` renames `origin` to
  `upstream` and makes the fork `origin`, so `origin/main` is the fork's
  `main`, not `intel/dokimi`'s.
- **Base every PR on `main`.** Don't stack PRs on each other's branches; if a
  change depends on an open PR, wait for it to merge or combine the two.
- **Keep changes focused.** One logical change per PR; it makes review and
  bisecting easier.
- **Add tests** for behavioral changes. The suite lives in `tests/` and runs
  fully offline (LLM/network calls are mocked; the `fake_llm` fixture scripts
  every `dokimi.llm.LLM` reply). A change that adds or removes provider calls on
  a judge, panel, answer or validation path updates its pinned count in
  `tests/test_provider_call_budgets.py` (the `provider_calls` fixture counts them).
- **Update docs** in the same PR when you change behavior. Stale docs are
  treated as bugs — see the docs-drift checklist below.
- **Don't commit ad-hoc run output.** Generated artifacts belong under
  `reports/`/`results/` (git-ignored). Only commit curated fixtures that are
  part of a reproducible benchmark.

## Adding things

- A new static metric: [docs/contributing-metric.md](docs/contributing-metric.md)
- A new doc source: [docs/adding-doc-source.md](docs/adding-doc-source.md)
- A terminal-bench task: [docs/contributing-terminal-bench-task.md](docs/contributing-terminal-bench-task.md)

Versioning, the changelog and releases: [docs/releasing.md](docs/releasing.md).

### Adding or renaming a CLI flag

Every concept a `dokimi` flag can name is one row of `CONCEPTS` in
`dokimi/cli_flags.py`: its canonical spellings, its type and the synonyms banned for it.
`tests/test_cli_flags.py` walks every parser of `dokimi.cli.build_parser()` and fails when
a banned synonym is not a `FLAG_MOVES` tombstone for its leaf and has no reason row in
`tests/data/cli_flags_allowlist.txt`, or a local flag ends in a stem the registry owns
(`out`, `model`, `judge`, `usd`, `budget`, `token`, `reps`, `json`, `format`, `strict`)
without one, or a local flag is not lower kebab-case (`--sample_out`, `--sampleOut`)
without one. The canonical spelling is named in the message. A command adds a flag with
`cli_flags.add(parser, concept, ...)`, which refuses a spelling that is not canonical for the
concept, and the CLI answers a `FLAG_MOVES` spelling with the new argv (exit 2).

- **New flag.** Use the canonical spelling of its concept. A new concept needs a row in
  `CONCEPTS`, which reviewers look at.
- **Value checks.** A new count, USD amount or share takes its kind from `dokimi/cli_types.py`
  (`register(sub, positive_int)` is handed its `positive_int`); a new flag must not copy one.
- **Snapshot.** From `dokimi/`, after `make dev`, run `make cli-snapshot` and commit
  `docs/reference/cli-interface.json` with the change. CI's `typecheck` job and
  `tests/test_cli_flags.py` check it against the code, so a flag change without a
  regenerated snapshot fails the PR. The ratchet checks spellings, switch or value shape,
  explicit metavars, choices and the parser types for `int`, `float` and `usd` kinds. A
  reviewer checks the parser types for other kinds.
- **Non-canonical spelling.** Only if the flag must keep it, add one row to
  `tests/data/cli_flags_allowlist.txt` with the reason after `#`, for example
  `--runner-out  # the spelling the external runner already passes`. A row needs a reason:
  a row without one fails (`LEGACY_NO_REASON` in `tests/test_cli_flags.py` is empty).
  An allowlist row exempts its spelling on every command. A lower kebab-case local
  flag whose last word is not a registry stem needs no row.
- **Removing or renaming.** An allowlist row that no parser uses fails the test, and so
  does a row for a spelling that is now canonical. Delete the row when the flag goes.
- **Why the snapshot test runs on one Python.** The dumper hashes validators with
  `ast.dump`, whose output differs between Python versions. The snapshot is written by the
  pinned interpreter (`make dev`, Python 3.13), and its content check runs there only: the
  `typecheck` job on every PR, and the Python 3.13 test leg on `main`. The other test legs
  run the ratchet and the structural checks.

### Bad input files: the bad-path contract and the wrong-shape cases

`tests/test_cli_fault_contract.py` gives every path parameter of the CLI a bad path or a bad file and holds it to the exit codes of `docs/quickstart.md`; its known failures are the rows of `tests/data/cli_fault_allowlist.txt`, which only shrink. `tests/test_cli_wrong_shape.py` adds, for every file parameter whose good value in `tests/cli_faults.py` is a JSON object with keys, a file that parses and is wrong in one place: each top-level key removed, set to `null`, or given another JSON type. A variant can be a valid file, so a case fails only on a traceback or exit 5, a model call before a refusal, something left behind after one that the good value does not leave too, or a connection to a remote host that the good value does not reach; exit 0 passes. The cases that fail today are the rows of `tests/data/cli_wrong_shape_baseline.txt` (`command | parameter | variant | cause`); a row is deleted when its command is fixed, and `BASELINE_ROWS` pins the count. A new `GOOD_CONTENT` entry gives its parameter variants with no new test. The sweep, off by default, adds the keys one level down and a value nested 100,000 lists deep: `DOKIMI_WRONG_SHAPE_SWEEP=1 pytest tests/test_cli_wrong_shape.py -k sweep`.

## Docs-drift checklist

When your change touches user-facing behavior, confirm:

- [ ] Quickstart / README commands still match the CLI.
- [ ] Any new flag or artifact field is documented.
- [ ] Code examples in docs still run.
- [ ] Links resolve.

A page in `docs/` names the code it documents in YAML front matter above its
license header: `depends_on:`, a list of globs from the repository root
(`dokimi/dokimi/novelty/**`; `**` crosses `/`, while `*` and `?` stay within one
path segment). The `Docs pages to review` step in `ci.yml`'s `static` job is advisory: it lists the page on
any PR that changes a matching file without touching the page, and those findings
exit 0. Only a malformed `depends_on` (exit 1) or an undiffable base (exit 2) fails
the job. `tests/test_docs_review_triggers.py` fails on a glob that matches no
tracked file.

## Subsystem ownership

The repo spans three loosely-coupled subsystems; see
[CODEOWNERS](../.github/CODEOWNERS) for review routing:

- **static benchmark** — `dokimi/runner`, `metrics`, `ingest`, `gate`
- **LLM eval** — `dokimi/eval`, `questions`, `personas`, `treatments`
- **executable tasks** — `dokimi/harnesses`. The task definitions
  themselves are evaluation content and are contributed to the external content
  repository; the format they must follow is specified in
  [docs/contributing-terminal-bench-task.md](docs/contributing-terminal-bench-task.md).
