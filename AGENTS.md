# Agent guide

This repo is dokimi, A/B testing for agent context: it measures whether documentation, a
skill, an MCP doc source, or an agent persona prompt improves a coding agent's
answers and task outcomes. The content it measures (skills, executable tasks,
golden question sets) lives in content repositories and is passed in by path:
`skill:<path>`, `--tasks-root`, `--questions`.

Run package commands from `dokimi/`. The importable package is
`dokimi/dokimi/` relative to the root. Repository self-evals live in
[`.agent-eval/`](.agent-eval/README.md) and workflows in `.github/workflows/`.
For PR review, open [REVIEW.md](REVIEW.md) and scan the full diff before
investigating individual findings.

## Done means `make ci-local` is green

```bash
make dev        # once, from the repo root
cd dokimi
../.venv/bin/python cli.py --help
make ci-local   # runs local equivalents of PR checks and reports skips
make ci-local CI_LOCAL_ARGS='--offline --jobs static,typecheck'   # fast inner loop
```

CI jobs that check repository guidance can run
`dokimi repo scan . --json --fail-on=fail` from the checkout root.

On a historical self-eval task, use the Python installed in the eval image if
`.venv` is unavailable. Run `python -m pytest` from `dokimi/` and check the
selected revision for a helper before invoking it.

Run touched tests first with `../.venv/bin/python -m pytest` and allow a
10-minute timeout for the full suite. Before opening a PR, resolve every
`FAIL` and confirm the relevant checks ran. Report any relevant skips.
If you pipe a check through `head`, `tail` or `tee`, enable `set -o pipefail`
so the check's failure reaches the shell. See [CONTRIBUTING.md](dokimi/CONTRIBUTING.md)
for local coverage and skips. `ci-local` finds the remote pointing to
`intel/dokimi` by URL (`CI_LOCAL_ARGS='--remote <name>'` overrides it).
CI also holds a PR to:

- 80% coverage of changed lines (when 20+ are measurable): add tests with the change.
- mypy on the whole package, no module exempt: fix a type error rather than
  adding an `ignore_errors` override to `pyproject.toml`.
- Imports follow the layers in `dokimi/tests/test_import_architecture.py`: no
  upward import, no new cycle, LLM SDKs only in `dokimi.llm`, spawns only in
  `dokimi.process`. Its baselines only shrink.
- No growth without a rationale: split files over 800 lines (tests 1000) or
  functions over complexity 10. Lower recorded baselines after shrinking with
  `python scripts/check_growth.py --update`. See the contributing guide for
  the rationale required to add or raise a baseline entry.
- Extract shared code instead of copying it. `scripts/check_duplicates.py`
  detects clones of 40+ AST nodes even when locals are renamed.
- Name the error handler on every UTF-8 `.encode()`, `write_text` and write-mode
  `open` in `dokimi/dokimi/`: `errors="surrogatepass"` into a hash, `"replace"` for
  written or sent text, `"strict"` where the raise is the guard
  (`scripts/check_encoding_errors.py`, no baseline).
- Report a directory a listing cannot list: walk with an `onerror=` that reports, or
  list through the helpers of `dokimi/dokimi/digest_entries.py` (`listed_entries`,
  `children_matching`, `pack_files`), instead of `os.walk` with no `onerror`,
  `glob`, `rglob` or `iglob`, which skip it and return a smaller tree
  (`scripts/check_listings.py`; its baseline `scripts/listing_baseline.txt` only shrinks).
  Pass `dokimi.files.raise_unlistable` as that `onerror=` instead of a private
  `def _raise(e): raise e` (`scripts/check_tree_walks.py`, `# walk-ok: <reason>`).
- Catch `RecursionError` next to a `json`, `yaml` or `tomllib` parse inside a
  `try`, or read a JSON file with `dokimi.files.read_json_input`
  (`scripts/check_deep_parse.py`, `# deep-ok: <reason>`). Catch `ValueError` there too when
  the `try` names only the decode error (`JSONDecodeError`, `TOMLDecodeError`, `YAMLError`): an
  integer of over 4300 digits raises a plain `ValueError`, which they do not catch (the same
  script's second rule, `# digits-ok: <reason>`; its baseline `scripts/digit_limit_baseline.json`
  only shrinks).
- Read a count from a parsed harness or CLI result as a finite number of 0 or more
  (`harnesses/claude_json._count`), not `int(x)` (`scripts/check_count_reads.py`,
  `# count-ok: <reason>`, a baseline that only shrinks).
- Split lines with `dokimi.markdown_blocks.lines`, not `str.splitlines`, in a module that
  reads Markdown line numbers (`scripts/check_line_splits.py`, `# lines-ok: <reason>`, a
  baseline that only shrinks).
- Give every `# noqa`, `# type: ignore` and `# nosec` a reason after ` - `
  (`scripts/check_suppression_reasons.py`).
- Put a helper two test files share in a non-`test_` module of `tests/`, or a
  fixture in `tests/conftest.py`; a test file does not import another
  (`scripts/check_test_cross_imports.py`).
- Do not keep a package function that only tests call
  (`scripts/check_test_only_code.py`). These four and `check_tree_walks.py` keep
  a baseline in `scripts/` that only shrinks: lower it with `--update`.
- Tests assert observable behavior. Mock network and LLM calls. A new test of
  a command that calls a model fakes the model through `llm.use_adapter`, as
  `tests/test_exit_table.py` does. Write tests as "Tests on a busy runner"
  below says. See `scripts/check_test_narrowing.py` for `Test-narrowed: <reason>`
  when reducing existing coverage.
- Keep touched comment blocks to two lines and link to any backstory.
  Catch expected exceptions, log unexpected ones with their traceback, or
  re-raise. Explain a necessary broad catch in `# noqa: BLE001 - <reason>`.
- An entry in `tests/gate_registry.py` for each new comparison that decides a
  verdict, an exit code, a pass flag or a spend stop. `tests/test_gate_nonfinite.py`
  holds it to "no pass on a NaN" and to its declared infinities; under `gate/` it
  finds a `Check` with no entry itself. Its baseline only shrinks.
- Keep outcome tests and their documented promises in sync. `pytest --outcomes`
  checks `tests/outcomes/`, including enforced journey criteria that require
  passing `cjm-*` evidence. See [CONTRIBUTING.md](dokimi/CONTRIBUTING.md).

`dokimi release check --help` describes the executable Level 1 release checks and their exit codes.
Use `dokimi scan choice --help` for training-only and web-search visibility scans.
Use `dokimi scorecard build --help` to combine saved AI-Ready evidence into the release and component cards.
Use `dokimi scorecard import-sandbox --help` to import a saved Sandbox v0.4 scan one delivery profile at a time.
Use `dokimi scorecard findings --help` to combine release, Choice and agent evidence into grouped findings. Use `--findings` to link the report to a card and `dokimi recheck --help` to verify a selected check.
For a live agent retest, pass `--tasks` and `--out-dir` to `dokimi recheck` with the original mode and model route. The independent checker and its controls decide the outcome.

## Tests on a busy runner

A test has 60 s (`timeout` in `dokimi/pyproject.toml`), CI runners are often
loaded, and CI's `Repeat changed tests` step runs each changed test file 20
times. A test that is slow, or right only on a fast machine, fails there (#1596).

- Wait on a state, not the clock: `wait_until` or `wait_for_event` of
  `tests/waiting.py`, not `time.sleep`, a `threading.Timer` or a short `join(2)`.
  Record a retry back-off instead of sleeping it:
  `monkeypatch.setattr("time.sleep", sleeps.append)`, then assert `sleeps`.
- A timeout a real child must beat is a race. When a process or thread has to
  print a line, write a pid or set a trap before the timeout fires, fire the
  timeout once that state is there (`fire_timeout_once`,
  `fire_timeout_once_written`, `hold_the_clock_until` in `tests/waiting.py`),
  not after `timeout_sec=0.5`: a Python start alone can take seconds on a busy
  runner. Keep a short timeout only where the child just has to be killed; a
  step that must finish gets 30 s or more. Such a race seldom fails on a rerun,
  even under load, so remove the clock rather than prove the test stable.
- Bound growth, not time: no `assert time.monotonic() - start < 2`. Count the
  work, or use `growth()` of `tests/growth_timing.py` with the test's own limit.
  Measure a grace period from the interrupt, not from the start of the process.
- Pay a fixed cost once per process or module: the parser tree with
  `cli_parser()` of `tests/repo_eval_fixture.py`, a parse of the package with
  `functools.cache`, a git history in a module fixture copied per test.
- Run `dokimi <argv>` with `run_main` of `tests/cli_inprocess.py`, not
  `python -m dokimi` (~0.4 s a call); keep a subprocess only where the
  interpreter start or the entry point is checked. A fake that only prints is
  an `sh` script.
- Make a venv with `without_pip` of `tests/fast_venv.py` (pip is 2 s a venv),
  unless pip is what the test checks.
- For a deep-nesting input, YAML takes `OPEN` or `CLOSED` of `tests/deep_yaml.py`
  (a longer line makes PyYAML slow); JSON takes `"[" * 100_000`, since
  `json.loads` reaches the `RecursionError` at a depth that grows with the
  Python version (~1,000 on 3.11, ~10,000 on 3.12, more on 3.14).

`scripts/check_test_timing.py` fails a new sleep, timer, `Event().wait(n)` on a
fresh event or clock bound in `tests/`; one that must stay ends its line with
`# timing-ok: <reason>`.

## Before changing a subsystem, read its doc

- Any module, or where new code goes: `dokimi/docs/architecture.md`.
- A static metric: `dokimi/docs/contributing-metric.md`.
- A doc source: `dokimi/docs/adding-doc-source.md`.
- Repository evaluation (`dokimi/dokimi/repos/`, `cli.py repo …`):
  `dokimi/docs/repo-evaluation-contract.md`.
- Skill novelty (`dokimi/dokimi/novelty/`, `cli.py content novelty …`):
  `dokimi/docs/skill-novelty.md`.
- Executable tasks (Docker + oracle solution + pytest verifier) or harnesses:
  `dokimi/docs/contributing-terminal-bench-task.md`. Tasks live in a
  content repository; the framework reads a checkout via `--tasks-root`.
- Docs or CLI: update code references when a command, flag, path or module
  changes. Add every new doc page to the index used by
  `dokimi/tests/test_docs_links.py` (`dokimi/docs/documentation-index.md`, or
  `dokimi/docs/README.md` on older branches) and to `nav:` in `dokimi/mkdocs.yml`.
  From `dokimi/`, run
  `../.venv/bin/python -m pytest tests/test_docs_links.py tests/test_docs_code_refs.py`
  to check the page, links and CLI references.

Registries, bundled in the package (`dokimi/dokimi/`) so they ship in the wheel:

- `dokimi/dokimi/products.yaml`: product identity and doc sources.
- `dokimi/dokimi/intents.yaml`: problem/intent domains, and the only
  domain→product mapping.
- `dokimi/dokimi/config/products.yaml`: LLM/runtime config for the eval track;
  its product identity follows `products.yaml` (`config_check` fails on drift).

`dokimi/docs/coding-harnesses.md` describes the external task and checker contract of `dokimi agent run`. `dokimi agent replay --help` describes the offline November pilot replay.

For AI-Ready tasks, tag the source and run `dokimi eval check ./evals --controls --mode host --json` before including them in Usage or weighted coverage.

Measure each shipping helper on the same tasks and agents with `dokimi agent run --arms base,assets`.

## Persisted formats

- Every artifact format is a versioned JSON Schema in
  `dokimi/dokimi/schemas/` (`<kind>.vN.json`). Edit a version in place only
  to widen it. A change that would reject an artifact already written under it
  is a new version: add `<kind>.v<N+1>.json`, point
  `artifacts.SCHEMA_VERSIONS` at it, and list the old version in `SUPERSEDED_VERSIONS`.
  Keep the old fixture and add one for the new version under
  `dokimi/tests/fixtures/artifacts/`. Check both with `tests/test_schema_compat.py`
  and verify a normal writer emits the new version. CI's `schema_compat` step
  (`ci.yml`, `static`) checks compatibility against the PR base.
- Answer and eval JSON name the two answer conditions `with_docs` and
  `without_docs`, and every stored run uses them: writers, readers, schemas
  and data files keep those keys. Text people read (report headings, console
  output) may label the conditions however it reads best.
- Code that reads answers, eval or arms records goes through
  `dokimi/dokimi/records.py` (`read`/`load`/`records`), not
  `.get("with_docs")` on the dict: it is the one place that knows the keys
  the writers write. `dokimi/tests/test_records_guard.py` fails a new such read
  and lists the exceptions, which only shrink.

## What goes in the tree

- Runs write to git-ignored output dirs under `dokimi/`: `results/`,
  `reports/`, `answers/`, `eval/` (not the `dokimi/dokimi/eval/` package),
  `baselines/`. Logs, coverage files and tarballs stay local too.
- `dokimi/data/` holds only the fixtures this repo's own tests and
  examples read: `data/skills/fastcontext/`, `data/agent_profiles/`,
  `data/explore_tasks/`, `data/reach-conformance/`, `data/suites/`. The other skills there, `data/skills/dokimi-design-evals/`
  and `data/skills/dokimi-fix-opportunities/`, are guidance for using dokimi itself.
  `tests/test_bundled_skills.py` checks their links and commands. Question sets,
  product skills and tasks belong in their content repository.
- A file the package reads at run time goes inside `dokimi/dokimi/` and into
  `[tool.setuptools.package-data]`, or the installed wheel goes without it.
- Design rationale, status and plans go in the PR description or an issue;
  the tree has no ADRs or status reports. The one exception is the research
  register, `dokimi/research/records/`: one record per idea, experiment,
  finding, decision or implementation link, negative results included (`dokimi/docs/research-register.md`).
- A new file starts with the SPDX header (`Copyright (C) <year> Intel
  Corporation` / `SPDX-License-Identifier: Apache-2.0`) in its comment syntax.
  CI's license header step (static job) checks it and `make ci-local` does
  not: exemptions and the local command are in `dokimi/CONTRIBUTING.md`.

## Commits and pull requests

- Commit with `git commit -s`: the repo is public and takes DCO sign-off
  (`CONTRIBUTING.md` at the root).
- A PR that changes `dokimi/dokimi/`, `dokimi/data/` or the `[project]` (bar
  `project.version`) / `[tool.setuptools]` tables of `dokimi/pyproject.toml` adds a changelog fragment under
  `dokimi/changelog.d/` (`scriv create`), never an edit to `CHANGELOG.md`; the
  `Fragment for package changes` step in `ci.yml`'s `static` job enforces it. Versioning and releases:
  `dokimi/docs/releasing.md`.
- Every change to `main` is a PR opened from a fork, based on `main`. Add the
  fork as its own remote:
  `gh repo fork --remote --remote-name fork`, then `git push -u fork <branch>`
  and `gh pr create -R intel/dokimi --base main --head <you>:<branch>`. Push
  branches only to the fork, even with write access to `intel/dokimi` (bot
  branches, `dependabot/*`, `renovate/*` and the release App's `release/next`,
  are the exception; `dokimi/docs/releasing.md`).
- When a change depends on an open PR, wait for it to merge or put both in one
  PR; PRs are not stacked on each other's branches.

## Before opening a PR

Review your diff against [REVIEW.md](REVIEW.md). For the commands below, set
`base_ref` to the upstream `main` ref named by `make ci-local`, for example
`intel/main` or `origin/main`.

- For each test of changed behaviour, break the code it covers (flip a
  condition, drop a branch), confirm the test fails, then revert the break.
  CI's `Mutation of changed lines` job (`dokimi/scripts/mutate_changed.py`)
  does this for the package lines a PR changes, up to 80 mutants, and lists
  each surviving mutant in its step summary and in one sticky PR comment,
  updated on every push. A survivor whose module has a
  candidate test file that did not run is `inconclusive`, not a gap. Kill a
  survivor with an assertion; one that cannot change behaviour (equivalent)
  takes `# mutation-ok[<operator>]: <reason>` (the Operator column of the
  survivor) at the end of its line or alone on the line above, which waives
  only that operator's mutants there (a waiver with no operator, an unknown
  one or no reason waives nothing and is listed).
  It warns; with the repository variable `MUTATION_GATE` set to `scoped` an
  unwaived survivor under a path of `dokimi/scripts/mutation_gate_paths.txt`
  (`--gate-paths`) fails the job, and set to `true` one anywhere does
  (`--fail-on-survivor`). From `dokimi/`, run
  `../.venv/bin/python scripts/mutate_changed.py --base "$base_ref" --max-mutants 80`.
- For a bug fix, find every other site with the same bug class. Fix the ones
  within this PR's scope; list the rest in the description or an issue.
- Inputs: a fix names the kind of input its bug belongs to ("a JSON value of
  the wrong type", "a directory that cannot be listed") and tests the other
  members of that kind at the code it changes, not only the reported one. The
  description lists the shapes it tests and the ones it leaves out, with a reason.
- The second fix of a class: when the same class has been fixed before, at
  this code or at a sibling site, the PR adds the class check with a baseline
  of the remaining sites, or its description says why no check fits. From
  `dokimi/`, `python scripts/fix_notice.py --base "$base_ref"` says when a fix
  rewrites lines that a fix of the last 14 days wrote.
- Where it applies, run the changed command on a bad input: missing file,
  empty file, wrong shape, `None` where a value is expected, a Windows path.
  Say in the description what you could not run.
- Trace new error paths and tests to the contract: a new `raise`, `sys.exit`
  or refusal names, in its message, docstring or the PR, the doc, contract or
  issue that asks for it; a test of new behaviour cites the doc line it checks.
  From `dokimi/`, run `../.venv/bin/python scripts/list_new_error_paths.py --base "$base_ref"`.
  It lists a `raise`, a `sys.exit` or `SystemExit` call, or a literal `exit_code=N`
  in the committed PR diff. Check uncommitted edits, `parser.error` and numeric
  returns directly.
- An unclear requirement goes in the PR description's "Open questions", not
  into code that guesses: no error path or test the spec cannot be quoted for.
- Check that the PR title, description, docstrings and changelog fragment say
  what the code does (exit codes especially).
- Re-review your own fix commits during review with the same care.
