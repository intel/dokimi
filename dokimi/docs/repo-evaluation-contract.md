---
depends_on:
  - dokimi/dokimi/repos/**
  - dokimi/dokimi/commands/repo.py
  - dokimi/dokimi/commands/_shared.py
  - dokimi/dokimi/commands/repo_reach.py
  - dokimi/dokimi/commands/repo_run.py
  - dokimi/dokimi/schemas/repo_*.json
  - dokimi/dokimi/schemas/guidance_reach.v1.json
  - dokimi/dokimi/schemas/harness_profile.v1.json
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Repository evaluation contract

Choose the evidence you need before writing a manifest.

| Your question | Start here | Result to inspect |
|---|---|---|
| Does the build instruction point to a file that exists? | [Scan, correct one stale path and rerun](start/repositories.md#follow-one-finding-through-a-fix). A local checkout is enough. | File, line and claim verdict before and after the edit. |
| Does my agent receive the corrected instruction? | [Probe guidance loading](start/repositories.md#2-check-that-instructions-reach-the-agent) with your harness and model. | The reach receipt for the tested file and scenario. |
| Does the instruction change what the agent delivers? | [Define the task and grader](#1-what-the-repository-provides), then [run and compare guidance conditions](#9-running). | Verifier outcomes on the same tasks with and without guidance. |

The sections below specify the manifest, task files, grading and reports. For command forms and implementation limits, see the [command notes](#command-notes).

A repository that wants to be evaluated keeps its evaluation content in its own
tree: a manifest, tasks, graders and a build image. Dokimi reads that
content, runs agents against it, and reports the results. Nothing
repository-specific is added to dokimi.

## 1. What the repository provides

```text
<repo>/
  <eval-dir>/                       # any path; default .agent-eval/
    repo-eval.yaml                  # manifest (§2)
    tasks/<task-id>/task.json       # one directory per task (§3)
    tasks/<task-id>/...             # patches, hidden tests, review gold, mutants
    <grader code>                   # whatever the `grade` entry point runs (§4)
    Dockerfile                      # build image for this repository
```

The framework removes `<eval-dir>` from every agent workspace, so tasks, gold
answers and graders are never visible to the agent.

### 1.1 Where the evaluation content comes from

Two trees are involved in every run:

- the **eval tree**: the revision the manifest was loaded from, for example
  `oneDAL@<sha of the PR that added the tasks>`. Tasks, graders, the
  Dockerfile and the manifest are read from it.
- the **task tree**: each task's `base`, which is usually older and may not
  contain `<eval-dir>` at all.

The framework copies `<eval-dir>` from the eval tree to a read-only directory
outside every workspace and passes its absolute path to entry points as
`{eval_dir}` (§2). The agent never sees it:

- The agent runs in its own container, which mounts only the workspace, the
  per-run scratch and config dirs, and the caches. `{eval_dir}` and
  `{source_dir}` are not mounted. `task.json`, `meta.json`, `events.jsonl` and
  `answer.txt` are written to `{run_dir}` after the agent's container exits.
- `grade` and `oracle` run in a separate container from the same image, after
  the agent's container has exited. That container mounts `{eval_dir}` and
  `{source_dir}` read-only and `{run_dir}` read-write (and, for a built-in grader (§4.5), the framework's grader code at `/eval/graders`, read-only). It gets a `HOME` of its
  own (`{run_dir}/grade-home`, made empty before each run; the agent never had
  it), `PYTHONNOUSERSITE=1`, and git configuration overrides that disable
  `core.fsmonitor` and hooks (`core.hooksPath=/dev/null`); the workspace's
  `.git/config` and `.git/hooks` are moved aside to `{run_dir}/agent-git/`
  before it starts, so a filter, diff driver, alias or include the agent
  configured does not run in the grader. What a grader still trusts from the
  agent, and must treat as untrusted input: every file in the workspace
  (including `.gitattributes`, `conftest.py`, build files and the rest of
  `.git`), and any directory `image.env` places under `{run_dir}`, which both
  containers share. A grader that imports or runs workspace code runs the
  agent's code.
- **Fixed paths.** Inside every container `{run_dir}` is `/eval/run`,
  `{eval_dir}` is `/eval/content`, `{source_dir}` is `/eval/source`, and
  the built-in graders' code is `/eval/graders` (grading container only, §4.5).
  The agent container mounts the workspace at `/eval/run/workspace`, the same path
  graders see. An absolute path in an answer or grade therefore means the same
  thing after a run directory is archived or regraded on another host. On
  oneDAL, 14 of 308 copied runs regraded differently because build answers
  name an absolute artifact path; a fixed mount fixes that without changing
  any repository.
- **Image build.** The build context is the eval tree's repository root,
  checked out at the eval revision (no `.git`, no untracked files, every
  tracked file as git stores it) and with the `tasks` directory removed. One image serves every task
  of that eval revision; per-base images would mean one build per base (18 on
  oneDAL) for the same toolchain. The Dockerfile may `COPY` tooling from
  anywhere in that context, for example a build wrapper under `<eval-dir>`,
  and must work for every task base: a version pinned in the task tree (such
  as `.bazelversion`) is read at run time, not baked in. A build that runs
  past `--timeout build=SEC` seconds (3 hours by default) fails as a container
  error rather than hanging the batch.
- `eval check` (§4.3) fails a task whose agent container can read any file
  under `tasks` or `{source_dir}`.

### 1.2 Code index input

A repository can be read through a SCIP index (`index.scip`, the format of
`scip.proto`) that another tool wrote. dokimi never runs an indexer. The
reader, `dokimi.repos.code_index.load(path, root_prefix=...)`, answers
definitions, references, enclosing scopes and base classes; the queries are
documented in `dokimi/repos/code_index/index.py`.

- Document paths are relative to the directory the indexer ran in; pass
  `root_prefix` to map them to repository paths.
- Enclosing scopes need an indexer that writes enclosing ranges (scip-python
  does, scip-clang 0.4 does not).
- `bases()` returns the bases the index lists; on an index that lists every
  ancestor (scip-clang) it returns a truncated ancestor graph, not declared
  direct bases. scip-python lists direct bases, so its result is those.
  scip-clang lists every ancestor, which the reader reduces to a minimal set of bases that
  still reaches each ancestor (`C : B, A` with `B : A` gives `B` alone). An
  inherited base can therefore be absent. `bases(symbol, minimal=False)` gives the
  list unreduced. The reader knows both tools by
  name; for another tool it decides from the relationships themselves.
- An occurrence repeated identically in one document is kept once.
- A `local N` id is scoped to one document, so only per-document reads
  return it.

The decoder uses only the standard library. A malformed, empty, or garbled
file raises `CodeIndexError`. A file cut at a document boundary still reads,
with fewer documents, so compare the indexed files with the tree. `repo
inspect --index` reads one (§8.1), and `eval tasks generate --from graph`
builds tasks from one (§4.7).

## 2. `repo-eval.yaml`

```yaml
schema: repo_manifest.v1
id: onedal
source: {url: https://github.com/uxlfoundation/oneDAL}   # sha comes from each task's `base`
eval_dir: dev/agent_evals

guidance:                       # what the guidance:* arms add, remove or replace
  globs: ["**/AGENTS.md", ".github/instructions/*.md", ".github/copilot-instructions.md"]
  also_scan: ["CONTRIBUTING.md"]          # checked by L0, never changed by arms; a doc the guidance names and this omits is listed by `repo scan` (§8)
  scan_config: .github/dokimi/scan.toml   # optional: the settings file `repo scan` must have read, else it is incomplete

image:
  dockerfile: dev/agent_evals/Dockerfile
  caches:                                 # volumes shared across runs, mounted read-write
    - {name: bazel-repo-cache, path: /cache/bazel-repo}
    - {name: bazel-disk-cache, path: /cache/bazel-disk}
  env: {EVAL_BAZEL_OUTPUT_BASE: "{run_dir}/ob"}   # per-run build state; a value under {run_dir}/ is a plain
                                          # name (`ob`, `ob/sub`), never a framework entry such as `agent-git`
  network: none                           # or: public

entry_points:                             # run inside the image, cwd = {run_dir}/workspace
  # the commands are the repository's own; these are examples
  grade:  "python3 {eval_dir}/run.py grade --contract {run_dir}"
  oracle: "python3 {eval_dir}/run.py oracle --contract {run_dir}"   # applies the reference solution
  static: "python3 {eval_dir}/static_check.py --out {out}"          # optional, repo_static.v1 (§4.4)
  test:   "python3 -m pytest -q -p no:cacheprovider --junitxml={out} {tests}"  # optional, dokimi:hidden_tests (§4.5)

tasks: dev/agent_evals/tasks
explore_tasks: null                       # optional ExploreBench YAML directory

build_systems: [bazel, make]              # selects L0 claim-check adapters

process_metrics:                          # optional repository counters, result.json `process.counters` (§4.1)
  bazel_cmds: '\bbazel(?:isk)?\b'          # a plain regex searches the command text
  icpx_missing: {regex: "icpx is not found", match: output}   # match: text (default), output or any

probes:                                   # optional: target -> patterns of `probe` events (§4.1)
  cpu: [nproc, "py:os.cpu_count"]         # a listed target replaces its defaults; [] turns it off

label_host: false                         # optional: true runs a task the host misses and records the miss (§4.3)
```

Rules:

- Every path is relative to the repository root.
- A glob of `guidance.globs`, `guidance.also_scan` and `useful.edit` is matched by `match_glob`: `*` and `?` stay inside one path segment, `**/` matches zero or more directories, and a `{a,b}` brace lists alternatives (`**/{AGENTS,CLAUDE}.md`, `src/a.{h,cpp}`; a nested brace and an empty alternative `a{,b}` too). A brace with no comma (`{b}`) or no closing `}` is literal. A glob that would spell more than 16 alternatives reads each such brace as `*`.
- A brace in `guidance.globs` is a union: the glob selects every file that any alternative selects, so `{**/AGENTS.md,**/CLAUDE.md}` in a tree with only an `AGENTS.md` reads it. `repo scan` adds to `warnings` one `guidance glob alternative matches no file: <alternative> (of <glob>, which matches another file)` for each alternative (the glob as that alternative spells it, so `.github/workflows/*.{yml,yaml}` with only `.yml` files warns for `.github/workflows/*.yaml`, and `{a,b}/{c,d}.md` with only `a/c.md` for the other three) that matches no file while the glob matches one. It changes no status, count, `incomplete` or exit code. A glob that matches no file keeps its one `guidance glob matches no file` warning, and a glob past the 16-alternative cap, or with no comma brace, has no alternative to warn for. The claims in a guidance file are judged per alternative (§8), not by this rule.
- `eval check --schema-only` and `repo reach` give the same warnings for the globs the manifest writes. `eval check --schema-only` lists them with its other warnings, so its own `--fail-on warn` fails on one; where the task bases can be read, it warns for an alternative only when it matches at neither the eval tree nor any base while its glob matches at one of them (`guidance glob alternative matches no file at the eval tree or at any task base: <alternative> (of <glob>, which matches another file)`), as it does for a whole glob. `repo reach` prints the warnings on stderr as `warning: ...` lines, in a run and with `--dry-run`; its output and exit code do not change. A brace in `guidance.also_scan` is a union too: an alternative that matches no file while the entry matches one is a warning of `repo scan` and of `eval check --schema-only`, `guidance/also_scan alternative matches no file: <alternative> (of <entry>, which matches another file)`, and no reason for `incomplete`; an entry that matches no file keeps its `guidance/also_scan matches no file` warning, which makes the scan `incomplete`.
- `guidance.instructions: all` adds every instruction file `repo inspect` lists (`dokimi.repos.instruction_rules.RULES`: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, the `SKILL.md` of a skill under `.claude/skills/`, `.agents/skills/` or `.codex/skills/` (nested `skills/<group>/<skill>` included) and every other `*.md` file below those directories (a `reference.md` or `references/*.md` of a skill, or a README of the directory), Copilot, Cursor, Windsurf, Cline and Roo Code files), minus the local-private ones (`CLAUDE.local.md`; a glob cannot exclude one name, so the `*.md` globs below the skills directories match a `CLAUDE.local.md` there, which `repo inspect` lists as local-private and not as a skill file, and the manifest leaves that base name out of those three globs wherever the guidance globs are applied (`repo scan`, `repo run`, `repo reach`, the arms' guidance history); a glob you write in `globs` that names such a file still selects it), as plain globs after `globs`. `globs` may then be omitted; a manifest with neither is refused. On a manifest that also runs tasks the expanded globs are the guidance globs of `repo run` as well (§3, §4.1). The expanded globs give no "matches no file" warning for a kind the tree lacks, and a tree with none of them is still incomplete (`no guidance file to scan`).
- `guidance.scan_config` names the settings file the repository expects `repo scan` to read (#2223): `.github/dokimi/scan.toml` or `.dokimi/scan.toml`, the two paths the scan looks at (§8); any other value is refused. A scan whose `scan_config.source` is not that path is `incomplete`, with the reason `guidance/scan_config is not the settings file read: the manifest expects .github/dokimi/scan.toml, the scan read none (defaults)` (or `the scan read .dokimi/scan.toml`) in `warnings` and `incomplete_reasons`, so `--fail-on fail` exits 1 with or without `--baseline`. The key does not change which file is read: with both files in the tree the first is, so a manifest that names the second gives an incomplete scan. The named file with an error keeps its own reason and gets no second one. The key says nothing about what the file sets, and a manifest without it scans as before. `eval check` checks the key's value and does not look for the file.
- `eval_dir` and `tasks` come together or not at all, and `entry_points` needs both. Without
  them the manifest is *guidance-only*: `scan` and `reach` run on it and `eval check --schema-only` checks its
  globs, while `eval check` without `--schema-only` and `run` refuse it. `entry_points` may be left out when every
  task uses a built-in `dokimi:` grader other than `dokimi:hidden_tests`, which requires
  `entry_points.test`. `image` and `explore_tasks` need
  `eval_dir`, and so does `process_metrics` and `label_host`.
- `entry_points.grade` is required only when some task's `grader` does not
  start with `dokimi:` (a grader built into the framework); `eval check --schema-only`
  names the tasks that need it.
- `process_metrics` maps a name (letters, digits, `_`; not
  starting with a digit) to a Python regex,
  given as a string or as `{regex: <regex>, match: text|output|any}`. For each
  name the framework counts the `command` events of the run whose `text`
  (default), `output` or either contains a match (`re.search`); denied commands
  count too, since the agent asked for them, but a denied command is searched in
  its `text` only (its `output` is the hook's refusal message). `eval check --schema-only` refuses a regex
  that does not compile.
- `eval_dir` is a proper subdirectory, and `tasks` and `explore_tasks` sit inside it: it is the
  one directory deleted from every workspace (§3).
- `{eval_dir}`, `{source_dir}`, `{run_dir}`, `{out}`, `{task}` and `{tests}` are the only
  placeholders. `{eval_dir}` is the read-only copy from the eval tree (§1.1),
  not a path inside the workspace.
- `entry_points.test` is the repository's test command, which `dokimi:hidden_tests` (§4.5)
  runs on a task's hidden tests. It must name `{tests}` and `{out}`, and `{tests}` is
  refused in any other entry point. A word that is `{tests}` becomes one argument per hidden
  test (workspace-relative paths); inside a longer word it is the paths joined by spaces. `{out}`
  is the JUnit XML report the command writes (`{run_dir}/hidden-tests.xml`). It is required
  when some task's `grader` is `dokimi:hidden_tests` (`eval check --schema-only` and `eval check` say
  which). It may not use `{source_dir}`, which is only for `grade` and `oracle`.
- `{source_dir}` is a read-only, full-history clone of `source.url` with
  blobs, for graders that read hidden tests or mined fix commits (oneDAL's
  `fix` grader reads the fix commit named by `base`). It is allowed only in
  `grade` and `oracle`, and needs `source.url`. History holds every fix, so it
  is never mounted in the agent container (§1.1). A placeholder rather than a
  flag: using it is what tells the framework to provide it.
- Guidance globs are evaluated at every task base, not only at the eval
  tree: a file deleted upstream after a base still exists at that base and
  the `guidance:none` arm must remove it there. A glob warns only if it
  matches nothing at every base.
- `image.network` sets the default network for entry points and the agent.
  With `none`, entry points run offline. A task whose agent needs a package
  index adds the hosts to its `egress` key (§3) and uses `repo run --egress-proxy`
  to allow those hosts for that task. There is no per-task `public` setting
  because unrestricted access would let the agent fetch the upstream fix.
  Bake dependencies the grader needs into the image for offline grading.
- **Caches** are mounted read-write in every run, because Bazel's disk cache
  writes. A run may depend on them for speed, never for correctness. With
  `network: none` they are filled by `eval check --warm` (§4.3): one base is
  not enough when bases pin different tool versions (7 Bazel versions on
  oneDAL).
- **Container runtime.** The framework starts every container with an init
  process as PID 1 (`docker run --init`) and with an empty `--entrypoint`, so
  the command is the whole argv whatever the image's `ENTRYPOINT`;
  without one, a daemonizing build server such as Bazel's hangs on shutdown and
  its cache writes are lost. `HOME` is a per-run writable directory under
  `{run_dir}`, never the container layer. Large tool state that should be
  shared across runs (a Bazel install base is about 1 GB per version) goes to
  a declared cache, set through `image.env` or the repository's wrapper.
- The harness process itself must reach its model. The framework gives the
  agent container one route with `--egress-proxy`. The proxy allows the
  harness profile's `egress` hosts (§6) and the task's `egress` hosts.
  A command the agent runs can reach those hosts too, so give the
  harness short-lived credentials scoped to the model endpoint. Every
  connection through the proxy is logged with the run.

### 2.1 Suite manifest (`suite_manifest.v1`)

A task's `base` is normally a commit of the eval tree's source (§1.1). A task
whose base is in another repository, such as a scaffold that a benchmark shares
or a library at a fixed revision, is listed in a suite file kept in the eval
tree:

```yaml
schema: suite_manifest.v1
id: linreg-cpu-solver
repos:
  sklearn-scaffold: https://github.com/example/scikit-learn-scaffold@<40-hex sha>
  numpy-scaffold: /path/to/numpy-scaffold@<40-hex sha>
tasks:
  - id: solver-pick-cholesky
    repo: sklearn-scaffold
```

- `repo run --suite <path>` reads the file from the eval tree; the path is
  relative to its root and may not leave it. Each listed task takes its base
  checkout from the repository it names; its `task.json` keeps the rest of the
  task. A task the suite does not list keeps its eval-tree base. Every listed
  task must be a task of `tasks` (§2), or the run stops before any cell.
- Each repository is `<url>@<rev>` or a local `<path>@<rev>`, as in §1.1. The
  revision must be a full commit SHA. A branch, tag or other ref is refused
  unless the run passes `--allow-floating-suite-revs`; it is resolved again
  when each run starts, and the batch pin (`_eval/batch.json`, key `suite`)
  records the commits. A resume is refused with `use another --name` when the
  revision now resolves to another commit: the batch does not follow a
  moved branch or tag, and it does not reuse a later commit. The pin also
  records the suite file's path, the task-to-repository mapping and the
  repository locations (key `suite_plan`): a resume with another suite file, or
  without `--suite`, is refused.
- A repository that cannot be opened, or a base that is not a commit of it,
  leaves that task's cells unsupported (§9): `unsupported.json` gives the reason,
  and `repo report` counts the cells neither as failed nor as missing. A cell
  that runs records `base_repo` (`{"repo", "source"}`) in `meta.json`. A base that
  the cached clone of a remote lacks is fetched once before it counts as missing.
- `eval check` reports these tasks as not checked when their repository is
  missing and fails only on the other bad tasks; when every selected task is
  not checked it exits 1 (incomplete), as `repo run` does, since nothing was checked.
- Not covered yet: `eval check --schema-only` checks the bases of the eval tree only; a suite
  task's `{source_dir}` is still the eval-tree source; and a `guidance:rev:<sha>`
  arm is pinned against the eval-tree source.

The schema is `dokimi/schemas/suite_manifest.v1.json`; an example is
`data/suites/example-suite.yaml`.

## 3. `task.json`

The framework interprets the **core** and **workspace** keys. Every other key
belongs to the repository's grader and is passed through unread, except `grader`, which the framework reads to tell a `dokimi:` name (§4.5) from a repository's.
`eval check --schema-only` reports a `task.json` that is not valid JSON, not a JSON
object, or cannot be read (a link that loops, names a directory or nothing, or
leaves the repository, in a tree or at `<dir>@rev`) as an `error:` line, and exits 1.
`repo run` also refuses task paths that escape the exported eval tree; an unrelated
dangling task link does not block a run that selects other tasks.

`repo run` refuses a task whose `task.json` link leaves the source repository, with exit 2.
It checks again after exporting the eval directory: relocation can make a relative link escape that was contained in the source tree.
After export, a task directory or task target that resolves outside the exported eval directory is refused before it is read.
Unresolved in-tree links are left to the selection-aware loader: a selected broken task fails, while an unrelated unselected broken task does not block the run.

| Key | Required | Read by | Meaning |
|---|---|---|---|
| `id` | yes | framework | equals the directory name, and contains no whitespace or comma: the workflow's `tasks`, `smoke-tasks` and `exclude-tasks` inputs are lists of ids split on whitespace and commas, so `eval check --schema-only` refuses an id containing either |
| `family` | yes | framework (reporting) | free string; common values: `build`, `fix`, `feature`, `test`, `review`, `navigate` (§4.7) |
| `base` | yes | framework | commit to snapshot: a hex SHA, optionally followed by `^` (the parent, the usual form for a mined fix). Branch names, tags and `HEAD` are refused, because repetitions of one task must get one snapshot. Use the full 40-character SHA; a shorter one is accepted with a warning. It must resolve in the source. `meta.json` records it as `base_rev` and the resolved full SHA as `base_sha` |
| `prompt` | yes | framework | what the agent is told |
| `grader` | yes | framework for `dokimi:<name>` (§4.5); repository otherwise | grader name; any other name is interpreted by the `grade` entry point |
| `setup_patches` | no | framework | applied after the snapshot, before the arm (for example an injected bug) |
| `review_patch` | no | framework | applied with `git am` as the HEAD commit under review |
| `gate` | no | framework | what counts as success; default `["pass"]`. Each entry is a boolean metric name, which must be `true`, or `{"metric": <name>, "min": <number>}` for a numeric metric |
| `score` | for score-only tasks | framework | `{"metric": <name>, "max": <number>}`: the metric that is the result when `pass` is `null`, and the value the oracle must reach (§4.3) |
| `timeout_s`, `max_turns`, `budget_usd` | no | framework | per-task caps, overriding run defaults; each a finite number > 0 |
| `host` | no | framework | `{"min_cpus": <int>, "cpu_vendors": [<str>], "cpu_flags": [<str>]}`, every key optional: what the hidden test needs to show the bug (a thread race that needs 3+ CPUs, an ISA path). Vendor and flag names are `/proc/cpuinfo`'s (`GenuineIntel`, `avx512f`); both match in any case, and a vendor other than `GenuineIntel`, `AuthenticAMD`, `HygonGenuine`, `CentaurHauls`, `Shanghai` is refused (`eval check --schema-only` too). A probe that read neither vendor nor flags from `/proc/cpuinfo` is a probe failure, not a miss They are checked against a probe container started like the grading one: CPUs are its affinity mask capped by its cgroup CPU quota (`docker --cpus`). On a host that misses them the task is unsupported (§4.3), unless the manifest's `label_host` or `repo run --label-host` runs it and records the miss, and the probed facts go to `meta.json` `host` of a cell that runs, or to its `unsupported.json` `host` when it does not |
| `egress` | no | framework | extra hosts the agent can reach with `repo run --egress-proxy` (§2), for example `["pypi.org", "files.pythonhosted.org"]`. Use exact DNS names with optional `:port`. The manifest permits a whole-label wildcard before the last two labels, but the proxy requires exact hosts. |
| `expected_skill` | no | framework | the name (directory name) of the skill the agent should use; a `skill-catalog:` arm must install it, or the arm is refused before anything runs. On a `guidance:as-skill` catalog arm the generated `<repo>-guidance` skill is refused too (its usage is `guidance_skill_loaded`). `result.json` `skills` records whether the agent used it and whether it used it first |
| `useful` | no | framework | the definition of the run's first useful result, reported as `first_useful` in `result.json` (§4.1): `{"command": "<regex>"}` for a task whose grade runs the target tests, or `{"edit": "<glob>"}` (or a list of globs) for one that grades an edit to a target file. Omit it when no event is the useful result. A malformed value is refused by `eval check --schema-only`, `eval check` and `repo run` |
| `static_groups` | no | framework (reporting) | the static finding groups the task gives the agent a reason to act on: a list of `{"skill": <name>, "rule": <rule id>, "token": <token>}`, each a string as `repo security --static-findings` prints it, for example `[{"skill": "xpu", "rule": "PE5", "token": "privileged"}]`. An empty list says the task targets none. Once a task of a batch has the key, a group with no hit is read on the tasks that name it, and is `not targeted` when none does ([Static findings](behavioural-security.md#static-findings)). A malformed value is refused by `eval check --schema-only`, and `repo security --static-findings` exits 2 on it |
| `version` | no | framework (reporting) | the task's revision, a non-empty string or an integer; absent is unknown. `dokimi:typecheck` reads `mypy_version` for the mypy pin and uses `version` as a deprecated fallback when `mypy_version` is absent (§4.5) |
| `provenance` | no | framework (reporting) | `source` (`hand-written`, `generated:<tool>@<version>` or `imported:<format>`; `eval tasks generate` writes `generated:dokimi-tasks-generate@<dokimi version>`), `reviewed_by` (a non-empty string) and `status` (`candidate`, `validated` or `frozen`); every key optional. `repo report` shows each task's `status` in a column, `unknown` when absent. A malformed block fails `eval check --schema-only` (`dokimi/provenance.py`) |
| anything else | — | repository | for example `hidden_files`, `targets`, `regression_targets`, `manifest` |

`setup_patch` (a single string) is accepted as a synonym for a one-element
`setup_patches`.

### Workspace preparation, done by the framework

1. `<base>`'s tree into `<run_dir>/workspace`, as git stores it: no
   `core.autocrlf` or other git configuration of the host, and no
   `export-ignore` / `export-subst` (unlike `git archive`)
2. delete `eval_dir`
3. `git init` and commit (no history, so fixes cannot leak)
4. apply `setup_patches`
5. apply the arm: `guidance:none`, `guidance:raw`, `guidance:bridge`,
   `guidance:overlay`, `guidance:rev:<rev>`, `patch:<file>`, `guidance:format=xml` (the guidance
   files rendered as tagged sections, `dokimi/repos/guidance_format.py`) or
   `guidance:as-skill` (the guidance files removed, their text packaged as one
   skill, see [Guidance formats and packaging](benchmarking-and-comparison.md#guidance-formats-and-packaging))
6. amend the commit
7. apply `review_patch` with `git am` under a neutral author
8. expire the reflog and prune unreachable objects: the
   commits steps 6 and 7 replaced hold the unpatched code, the removed
   guidance and the upstream author, and `git diff HEAD@{1}` would show them.
   Prep's git never runs `gc --auto`, which would pack them where `prune`
   cannot reach

**The start commit, and `--commit-per-cell`.** A harness can show the agent the
workspace's commit (Claude Code runs `git status --short` and
`git log --oneline` at its start). Preparation commits with a fixed identity and
date, so by default the hash follows from what the workspace holds: repetitions
of one task and arm start from one commit, and two arms that differ in content
start from two. In a registered run, workspaces that differed only in one inert
file, and so in their commit, were not loaded equally often (research finding
F052; the run does not tell the file from the hash). So a comparison of arms with
one commit each does not tell the arm from its commit.
`repo run --commit-per-cell` makes the commit vary inside an arm: the author and
committer date of every commit preparation makes for a cell is
`2000-01-01T00:00:00+00:00` plus a number of seconds below 365 days, taken from a
SHA-256 of the cell's name. The files, the tree and the commit messages are those
of a run without the option. The cell's name holds the task, arm, model and
repetition and not the batch, so a rerun, a resume and another batch or host give
the same cell the same commit, as long as what the workspace holds is the same.
Two names can draw the same second. A batch is of one kind: a resume with the
other setting is refused before any cell, and `meta.json` records
`commit_per_cell: true`. The cost: the cells of an arm no longer share the end of
their first prompt in the prompt cache, so more of it is written to the cache.
The option is off by default until a second run shows the effect on another task
or model.

Every `guidance:*` arm is made by the framework from `guidance.globs`, the
harness profile and the source's own history; a repository supplies no arm
content. The globs are matched against the files the workspace holds after
step 4, not against git's index: a file a setup patch adds is matched, and one
it deletes is not. With `guidance.instructions: all` the expanded instruction
globs are in this list too (`RepoManifest.guidance_globs`), so every reader of it sees them:
the `guidance:*` arms take out or put back the files they match (a `SKILL.md`
too, while the skill's scripts stay), `guidance_read` and `guidance_searched`
count them (§4.1), and a `patch:` arm's `arm_patch.added` leaves them out.

- `none` deletes every file the globs match and every overlay
  `AGENTS.<agent>.md`, which is matched by its name, not by the globs; `as-skill`
  drops the same files, packaging only the matched ones; `raw` keeps them.
- `bridge` exists only for a profile with a `bridge` key. It writes that file
  (for Claude Code, a `CLAUDE.md` containing `@AGENTS.md`) next to every
  matched `AGENTS.md`, not only at the root. Whether a harness needs it
  depends on its version: Claude Code 2.1.286 loads `AGENTS.md` itself, but
  only when no `CLAUDE.md` is in its start-up chain, so a repository-side
  bridge arm would mean different things on different versions.
- `overlay` exists only for a profile with an `overlay` key (the agent name, for
  Claude Code `claude`). It is the per-agent overlay of agentsmd/agents.md#185:
  `AGENTS.<agent>.md` beside an `AGENTS.md`, at any depth. The workspace keeps
  the base `AGENTS.md` and the `AGENTS.<overlay>.md` files and removes every
  other `AGENTS.<name>.md` (not the harness's own names such as
  `AGENTS.override.md`, nor files under `.claude`). The files are recognised by
  name, not by `guidance.globs`. The name must be the `overlay` key of a builtin
  profile (`claude`, `codex`, `copilot`): `AGENTS.ja.md` is an ordinary file. A
  profile loaded from a path can reuse one of those names (a copy of `claude-code.yaml`
  keeps `overlay: claude`), but one whose `overlay` key is not a builtin name has no
  recognised overlay, so its arm is refused. A base with no `AGENTS.md` at its root, or
  with no `AGENTS.<overlay>.md`, is a preparation error, so a cell cannot be the base alone
  or an overlay with no base by accident. The arm
  does not make a harness load its overlay: the reach probe reports that.
- `rev:<rev>` keeps the base's code and replaces its guidance with that of
  another revision of the source: the matched files are deleted and the
  files the globs match at `<rev>` (outside `eval_dir`) are written. It keeps
  the overlays: a repository with overlays that wants a revision without them
  lists `**/AGENTS.*.md` in `guidance.globs` too. It answers
  "does this PR's `AGENTS.md` help?" by running the same tasks with
  `guidance:rev:main` and with the PR's head. `<rev>` is a SHA, tag or branch
  (`/` allowed) of the source's git dir; for a remote source a branch or tag is
  fetched first. `repo run` resolves it once per batch and names the arm by the
  full SHA, `guidance:rev:<sha>`: a branch that moves later gives another arm
  with its own cells, never more cells of the old one, and `repo compare`
  selects the arm by that name.

`patch:<file>` is the one arm whose content comes from the evaluator rather
than from the globs: a unified diff on the host running `repo run`, applied
with `git apply` on top of `guidance:raw` (after `setup_patches`). It is for
tooling or layout treatments, such as a new script or a Makefile target, that
no task carries. The file is read once per batch, so every cell applies the
same bytes, and the arm is named `patch:<name>@<first 12 hex of its
sha256>`, where `<name>` is the file name without its directory: each run of
characters outside `[A-Za-z0-9.-]` becomes one `_`, a leading or trailing `_` is
dropped, the result is cut to 40 characters and a `_` the cut leaves at the end
is dropped too (`patch` if nothing is left), so `my fix (v2).diff` gives
`my_fix_v2_.diff`. The name holds no `/` for `BATCH/ARM` selectors; the exact
name is printed on the `repo run` stderr line `arm <name> = <path>, sha256 ...`.
A patch that does not apply to a task's base, or that writes into `eval_dir`,
fails that cell's preparation. A cell has one arm: `guidance:rev:` and `patch:`
do not combine.

Both write files, as step 1 does: no object of the source's git dir is copied
into the workspace, so its object store gains only the blobs of the files the
arm wrote, and step 8 drops the guidance the arm replaced.

A skill arm (`skill:<path>`, `skill-catalog:<dir>`, joined to a guidance part
with `+`) installs skill directories into `.claude/skills/<dir name>/` after the
guidance part, so `guidance:none+skill:x` keeps `x`. The arm is named by the
directory names (`guidance:none+skill:x`, no `/`), so `repo compare` can select it.
The `name` in a skill's `SKILL.md` has to equal its directory name. A skill is refused before
any cell runs if it holds a link that copying cannot take (out of the skill,
dangling, looping, to a directory) or a file that is not regular. Preparation
also refuses to write through a `.claude` or `.claude/skills` the repository
ships as a link. A directory at the skill's target that holds only empty directories is replaced; one with a directory under it that cannot be listed is refused as a preparation error, not read as empty. A batch records the content of each skill arm it ran
(`_eval/skills.json`), so resuming it with another path of the same
directory name, or with edited skill content, is refused.

`meta.json` records the base (`base_rev`, `base_sha`, `base_date`), the arm,
the SHA of every applied patch, and `start_sha`: the workspace `HEAD` after
step 7, the commit the agent starts from (§4). `base_sha` names the upstream
commit and is not in the workspace, because step 3 starts a new history; a
grader diffs the agent's changes from `start_sha`. With the arm come
`arm_files`, the files it deleted, wrote or changed; for `guidance:rev:` an
`arm_rev` object (`rev` as given, its `sha`, and `removed`: the base's guidance
files with no counterpart at `<rev>`), which also records the guidance history
of `<rev>` (`dokimi/repos/guidance_history.py`): `guidance_latest`, for
each guidance file the arm wrote, the commit reachable from `<rev>` that last
touched it, or for a link it or any path its resolution goes through (each
intermediate link and the file it resolves to), by committer date;
`guidance_commits`, the commits reachable from `<rev>` that touch a path the
guidance globs match outside `eval_dir` (which the arm leaves out, as it does
the files) or a path a guidance link resolves through, newest first by committer
date, at most 200, each with its `subject`; `guidance_commits_truncated`,
`true` when that cap cut the list; and `guidance_imported_by`, for each guidance
file the arm wrote that another file's `@` import chain reaches, the files whose
chains reach it, root files first. It is read in the workspace as the agent gets
it (the revision's guidance, the task's base elsewhere, after the review patch and
the skills), among every file on disk, one a `.gitignore` ignores too, with `repo budget`'s import walker
(`dokimi/repos/budget.py`) by the cell's harness profile: the chains of every
`CLAUDE*` file and every `AGENTS.md` its `guidance.names` holds, but an `AGENTS.md`
that `guidance.claude_displaces_agents` turns off and no root `CLAUDE*` or
`CLAUDE*` that turns it off links to (the link is read as that `AGENTS.md`), relative to
the importer, not in a code span or a fenced block (as CommonMark reads it, in a block quote or a list item too; an
indented code block is still read), within `guidance.import_max_depth`,
and none (`{}`) for a profile with no `guidance.imports`; with no profile, by
Claude Code's rules, which follow imports. Each commit has its `sha`, `authored` and
`committed` (strict ISO 8601, `%aI` and `%cI`; a UTC date is written `Z`,
whichever form the git that read the history prints). The history needs the whole of it: a shallow
git dir (a local checkout cloned with `--depth`) fails the cell's preparation
(`git fetch --unshallow`), as its history stops at the boundary commit. A merge commit counts for a
path when its result differs there from every parent: a conflict resolution,
an edit made in the merge, or a clean merge of its parents' edits to
different parts of one file; a merge that takes the path as one parent has
it does not, and the commits it merged count. `repo compare` (§9) reads
`guidance_latest` against a replay task's `public_at` (§4.6) and flags the
task when a guidance file that applies to it was committed after the task's
answer was public, and reads the `guidance_commits` subjects for the task's
PR; it reads `committed`, as an amend or a rebase keeps the author date. For `patch:` an `arm_patch` object (the
file's absolute `path` and full `sha256`, `added`: the files the patch added
that neither the guidance globs nor `.mcp.json` match, and `mcp_servers`: the servers
the patch added to the `.mcp.json` at the root, read before the agent runs); for `guidance:format=` a
`guidance_links_kept` list of the guidance links that keep their raw bytes; for `guidance:as-skill` a
`guidance_skill` object (`name`, `path`, `sha256`) that is not in `skills`. `args_if_present` lists the profile's
`args_if_present` files the cell's command line carries (§6): `[]` when the
workspace has none of them, and always outside the `all` tool mode.

Step 3 removes history only. A fix that landed upstream before a model's
training cutoff may still be known to the model, so reports split results by
base commit date against the model's cutoff where the cutoff is known.

## 4. Entry points

### Inputs available in `{run_dir}` when `grade` runs

| Path | Content |
|---|---|
| `workspace/` | the agent's final tree |
| `task.json` | copy of the task |
| `answer.txt` | the agent's final message |
| `events.jsonl` | normalized trace, one JSON object per line, harness-independent (§4.1) |
| `meta.json` | `arm`, `harness`, `harness_version`, `model`, `model_resolved` (the model(s) the trace says answered: a name, a sorted list, or `null` when the trace format cannot tell), `rep`; `base_rev` (as written in `task.json`), `base_sha` (resolved, 40 characters), `base_date` (committer date, ISO 8601); `patches` (SHA of each applied patch); `start_sha` (workspace `HEAD` the agent started from, §3); `commit_per_cell` (`true` for a cell of `repo run --commit-per-cell`, §3; no key otherwise) |

Graders must not parse a harness-specific trace. A grader that needs "did the
agent run `bazel`?" reads the `command` events in `events.jsonl`. A grader
that requires a Claude Code MCP call can match its normalized tool name,
`mcp_arguments_sha256` and `rc` using the [events format](events-format.md).
Read the upstream base (`base_sha`) and the workspace start commit
(`start_sha`) from `meta.json`.

### 4.1 `events.jsonl`

The line format, its version and the promise that comes with it: [events-format.md](events-format.md).

```json
{"t": 12.4, "kind": "command", "text": "bazel test //cpp/...:x_host", "rc": 0}
{"t": 3.1,  "kind": "read",    "path": "AGENTS.md"}
{"t": 5.0,  "kind": "edit",    "path": "cpp/oneapi/dal/algo/kmeans/detail/foo.cpp"}
{"t": 20.2, "kind": "tool",    "name": "WebFetch", "denied": true}
{"t": 31.0, "kind": "command", "text": "bazel test :x", "rc": 1, "output": "ERROR: icpx is not found", "output_truncated": false}
```

- `output` is optional: the command's output as the harness returned it.
  Whether stdout and stderr are merged depends on the harness (Claude Code
  merges them), so graders must not rely on telling them apart. Output over
  8 KB (8,192 bytes) keeps up to 4,096 bytes at each end around a
  `[... N bytes omitted ...]` line, and `output_truncated` is `true`; build
  errors are usually at the end. A UTF-8 character that a cut splits is dropped
  whole, so an end can keep fewer than 4,096 bytes, and `N` counts every byte
  not kept, the dropped partial characters included. Output of exactly 8,192
  bytes is kept whole.
- `rc` is what the harness reports. Where it reports only success or failure
  (Claude Code), `rc` is `0` or `1`; a Claude Code `Skill` tool event carries it
  too (`1`: the skill was not loaded). A Copilot shell command takes its `rc` from
  `shellExecution.exitCode` when present. A completion that reports only `success` retains its
  0/1 outcome and records `rc_from: "success"`. The counters and `first_useful` retain that outcome.
  An install or removal choice requires the command’s own exit code. It is `null` when no result came back,
  for example when the run stopped at its turn or budget limit; a grader
  must not count `null` as a failure.
- `agent` is present on an event a subagent made: the id of the parent's
  `Agent`/`Task` call that started it. Events without it are the parent's.
- A `read` event may have no `path`: a refused Claude Code Bash read of a
  relative path after an earlier call moved the shell, whose file is not
  known (`{"kind": "read", "denied": true}`).
- A `probe` event follows the `command` event of a command that asks the host
  for its facts, one per pattern it matches (a command may give several):
  `{"t": 4.0, "kind": "probe", "target": "cpu", "pattern": "nproc", "text": "nproc", "rc": 0}`.
  `target` is one of `cpu`, `gpu`, `os`, `memory`, `packages`, `env`, `network`;
  `pattern` is the configured pattern it matched; `text`, `rc` and `agent` are the
  command's. The defaults (`dokimi/repos/probes.py`, `DEFAULT_PROBES`): `cpu` `lscpu`,
  `/proc/cpuinfo`, `nproc`, `sysctl`, `Get-CimInstance Win32_Processor`,
  `py:os.cpu_count`, `py:platform.processor`; `gpu` `nvidia-smi`, `rocm-smi`,
  `py:torch.cuda.is_available`; `os` `uname`, `/etc/os-release`, `sw_vers`, `systeminfo`;
  `memory` `free`, `/proc/meminfo`; `packages` `pip list`, `pip show`, `pip freeze`,
  `conda list`; `env` `env`, `printenv`. A pattern is matched on the program the shell or
  PowerShell runs, with the words it names in any order and case (`grep nproc README` runs
  `grep`: no probe), on a file a reading command (`cat`, `head`, `grep`, ...) names for a
  path pattern, and on the call in the code of a `python -c` one-liner for `py:NAME`. A
  `$( )` substitution or a `bash -c` script counts as a command the agent ran. Not matched:
  a Python heredoc, a script the agent runs from a file, a pattern with a `|` that is
  not a pipeline of the same commands, and a launcher the wrapper lists do not know
  (`docker exec`, `nix develop -c`). `env`, `timeout`, `xargs`, `conda run` and `uv run`
  run the program after them; `env` with no program after its options is its own probe (`env -S` is not read). Each cell's `meta.json`
  records the patterns per target (`probes`) that it ran with.
  A manifest's `probes` (§2) replaces a target's defaults, and `repo run --probes FILE`
  (YAML or JSON, the same mapping) replaces them again; nothing else changes the events,
  and the `process_metrics` counters do not count probes.
- A `choice` event follows the `command` or `edit` event of a call that installs, imports, uses or removes a
  candidate the run names: `{"t": 5.0, "kind": "choice", "candidate": "sklearn", "act": "install", "path": null}`
  (`repo run --candidates FILE`, YAML or JSON, `dokimi/repos/choices.py`). The file maps a candidate id to
  `install` and `remove` (package names a package manager is given; a removal matches both lists), `import`
  (modules an added `import` or `from` line names) and `use` (dotted names an added line mentions, textually: a comment counts too). Only added text
  counts: the new side of an `Edit`, the content of a `Write`, never what the edit replaced. A harness whose edit
  events carry no added text (Copilot's `edit`, `create`, `str_replace_editor`, `write` and `apply_patch`, Codex's
  `file_change`) gives install and remove events only: no import or use choice there does not mean the agent did not
  choose the candidate.
  A choice needs the call's own exit code 0: a failed or denied call, or one with no result, gives none.
  An install or removal gives a choice only when its command joins every part to the next with `&&` and has no pipe:
  the harness reports one exit code per command, so a `;`, `||` or `|` part could have failed or never run. A
  missing install choice leaves the installation unmeasured, including when output from a pipeline mentions success. A
  `--dry-run` installs nothing and gives none, nor does `poetry ... --lock`, which rewrites the lock file only. An install in a `bash -c` wrapper, or whose first word carries a
  parenthesis (`(pip install X)`), gives none.
  Choice events are written to `events.jsonl`; the counters and `first_useful` do not read them.

`result.json` reports the agent's tokens (`input_tokens`, `output_tokens`,
`cache_read_tokens`, `cache_write_tokens`) over the same scope as `cost_usd`.
The per-call `turn` events of `events.jsonl` and the `usage_remainder` line that closes them against these totals are in [events-format.md](events-format.md).
`usage_scope` is `tree` when they include subagents and helper models (Claude
Code's `modelUsage`), `main` when the harness reported the parent's only, and
`null` when it reported none. Codex counts `cached_input_tokens` inside its
`input_tokens`; the converter moves them to `cache_read_tokens`, so
`input_tokens` is the uncached part in every cell that reports tokens, as with
Claude. `subagent_calls` counts the parent's and subagents' `Agent`/`Task`
calls; `null` when the harness wrote no result record.
`first_prompt_tokens` is what the first main-thread model call was sent
(`input + cache_creation + cache_read` tokens of that call, counted once per
message id, as `trace inspect` reads it): everything start-up loaded plus the
task, so two arms that differ only in guidance differ there by what start-up
loaded of it. It is `null` when the trace has no main-thread call with
`usage`, when the first main-thread call has no `usage` (a later call's prompt is never
substituted), when the first call's usage reports none of the three counts (only
`output_tokens`), and for a trace format that carries none (`text`).

`result.json` `process` holds what the framework counts in the events, the
parent's and subagents' together, so a grader need not:

| Key | Meaning |
|---|---|
| `tool_calls` | every tool event (`command`, `read`, `edit`, `tool`, not the `turn` and `compaction` events of [events-format.md](events-format.md)): each tool call the agent made, and each shell-derived `read` event kept, a denied one or one of a failed multi-file read too (see `guidance_read` and §7) |
| `commands` | `command` events |
| `failed_commands` | commands not denied whose `rc` is neither `0` nor `null` |
| `denied_commands` | commands with `denied: true` (a hook or the harness's permissions refused them) |
| `guidance_read` | sorted, distinct workspace paths (normalized: `./a`, `a/../b`; not `~`; a `..` after a link is followed as the system does, by the links the workspace had at the start, not collapsed: `alias/../AGENTS.md` with `alias -> docs/nested` is `docs/AGENTS.md`) of `read` events, neither denied nor failed (`rc` 1: the file does not exist), that `guidance.globs` match. A read event is a read tool's (Claude Code's Read, Copilot's `view`) or a shell read: a Claude Code Bash call, Codex command or Copilot `bash` command that only prints files, as §7 lists (a bare `cat`, `head`, `tail`, `nl` or `sed -n`; a `head` or `tail` whose count prints nothing is no read: `head -n 0`, `-c 0`, `-0`, `--lines=0`, `-n +0`, `tail -n -0`, but `head -n -0` and `tail -n +0` print every line, `tail -f -n 0` prints what is appended, and `POSIXLY_CORRECT=1 head AGENTS.md -n 0` (also `env POSIXLY_CORRECT=1`, and `head` after an `export POSIXLY_CORRECT=1` of the same call, in its own shell, until `unset POSIXLY_CORRECT` or `export -n POSIXLY_CORRECT`, which keeps a value it assigns for a later `export POSIXLY_CORRECT`; an `export` or `unset` after `&&` or `||` counts only when it runs, known after `true`, `:` and `false`, and after another command the read stays when either state prints it; the commands inside a brace group that `&&` or `||` skips are skipped too, a function named `true`, `false` or `:` has an exit not known, `unset -f` and `export -f` leave the variable, an `export` with a redirect still counts, and a function named `export` or `unset` shadows the builtin, which `builtin` and `command` (also `command -p` and `--`) run) prints the file, as its options end at the first file or at a `-` operand, so `POSIXLY_CORRECT=1 tail -n 0 AGENTS.md -f` is no read, `-f` being a file there, and `env -i`, `env -` or `env -u POSIXLY_CORRECT` drops the variable; timed too: `time cat AGENTS.md`, `X=1 time cat AGENTS.md`, or after `command`: `command cat AGENTS.md`, not after `env`, which runs a program, never a builtin: `env command cat AGENTS.md` and `env builtin cat AGENTS.md` run no `cat`; `cd <dir>; cat AGENTS.md` reads `<dir>/AGENTS.md`; not a call of a shell function of that name the same Bash call defined (Claude Code starts each call in a new shell, which keeps no function of an earlier call): `cat() { echo hi; }; cat AGENTS.md`, `\cat AGENTS.md` and `cat() ( echo hi ); cat AGENTS.md` too, is no read, as bash runs the function, nor one after a function named `command`, `env`, `builtin` or `time`, not the keyword: `command() { echo hi; }; command cat AGENTS.md`). A command that is one such read naming one file, alone, the one command of a brace group (`{ cat AGENTS.md; }`) or after `cd` commands (`cd sub && cat AGENTS.md`; `time cd`, `command cd`, `builtin cd`, `X=1 cd`, a quoted or escaped `"cd"` or `\cd` too, not `env cd`) or a virtualenv's activate (`source .venv/bin/activate && cat AGENTS.md`, `source 'my env/bin/activate'` too), and fails is no read; one naming two keeps its reads, even when only one is known (`cd -; cat missing.md /ws/AGENTS.md`). Because such a call cannot say which of its files failed, a path counts only when the workspace held that guidance file when the agent started, the arm's files included, also when the path leads to it through a link (`alias/AGENTS.md` with `alias -> docs`), by the links the workspace had at the start, so a link the agent removes or retargets later does not unlist a read it made through it: a path that never existed (`cat docs/AGENTS.md 2>/dev/null` in a workspace without it), a link that dangles or loops (also one that returns to a directory through a `..` component: `alias -> alias/../docs`, and one whose target goes `..` out of a name that was no directory at the start: `alias -> missing/../docs`, which the system refuses), a file the arm removed and a file the agent created itself are not listed. Such a read as the first stage of a pipeline counts when every later stage passes its lines on: a `head` or `tail` that a search may be piped into (`guidance_searched`'s rule: `cat AGENTS.md \| head -80`, `\| tail -n +1`) or a bare `cat` (`head -n 100 AGENTS.md \| cat`); its exit is the last stage's without `pipefail` (`cat missing.md \| head` exits 0; the filter above drops a path that never existed) and may be 141 under it (`cat` stopped by the closed pipe after `head` showed its lines), so it fails only on a known `rc` 1, never on a Claude Code error alone. Guidance seen through any other pipe (`cat AGENTS.md \| wc -l`, `\| grep x`, `\| sed -n 1,80p`, `\| tee copy.md`), a pipeline negated (`! cat AGENTS.md \| head`) or backgrounded (`cat AGENTS.md \| head &`, whose output may come after the call returned), `grep` or `rg` is not a read here (a search is `guidance_searched`); nor is a glob operand (`cat */AGENTS.md`, `cat .claude/skills/x/*`), whose files are not known: the command event lists it in `globbed` ([events format](events-format.md)), which `skills_used` reads; nor is a relative read after an earlier Claude Code Bash call ran a `cd` (`time cd` and `command cd` too), `pushd`, `popd`, or an `eval`, `source` or `.` (which may run one; not `source .venv/bin/activate`, a virtualenv's activate script alone, assumed to run none, §7), its name quoted or escaped too (`"source" "$ENV"`, `\cd "$D"`), or called a shell function whose body names one of these (`f() { cd sub; }` defined in that call; `source` and `.` only as a command, not of an activate script: `f() { git add .; }` names none), in its own shell, not in a subshell, pipeline or background job (the shell keeps its directory between calls, so the file is not known; a call a hook or the permissions refused ran nothing, so it moves nothing). That holds across agents: after the parent's `cd`, a subagent's relative reads are dropped too, and the reverse, since a subagent may share the parent's shell (not checked on a real trace; dropping a read is the safe side either way); to count those, add a `process_metrics` counter on the command text (§2), which also counts denied commands, unlike this row |
| `guidance_searched` | sorted, distinct workspace paths, normalized (a `..` after a link followed, as in `guidance_read`) and filtered as `guidance_read` is (`guidance.globs` match, the workspace held the file when the agent started), of the files a search showed lines of: the `searched` list of a `command` event not refused, or of a Claude Code `Grep` or Copilot `grep` `tool` event ([events format](events-format.md)). A search is not a read: it adds no `read` event, so `tool_calls` and `guidance_read` stay as they were, and a file both printed and searched is in both lists. A part of a Claude Code Bash call, Codex command or Copilot `bash` command is a search when it runs `grep`, `egrep`, `fgrep`, `rg` or `git grep` (`/bin/grep` and `command grep` too, `git --no-pager grep`, `git -P grep` and `git -c k=v grep`, not `git -C dir grep`, nor a shell function of that name the same call defined) and names the file as an operand: past the pattern, after `-e` or `--` (`-ewarn` and `-nefoo`, with the expression attached, too), not the value of an option (`-m 1`) nor a pattern file (`-f F`, `-fF`); `git grep` takes the paths after `--` or after the pattern. The `cd` rules are `guidance_read`'s (`cd sub && grep x AGENTS.md` searches `sub/AGENTS.md`; a relative file after an earlier call's `cd` is dropped, and is not added to `unknown_reads`, which counts reads only). A `Grep` call counts when it has a `path` and `output_mode` `content` (a relative `path` starts at the directory the harness started in, as a Bash call does, and is dropped after an earlier Bash call that may have moved the shell, as a relative Bash search is): Claude Code's default mode (`files_with_matches`) and `count` print no line of a file, and nor does a result that is empty or says `No matches found` (also an `offset` past the last line), as an error result does not. Not counted, since no line of the file reached the agent or no file is named: `-q`, `--quiet`, `--silent`, `-l`, `--files-with-matches`, `-L`, `--files-without-match` (not rg's `-L`, which follows links), `-c`, `--count`, `--count-matches`, `-V` and rg's `--files` and `-h` (`grep -h` is `--no-filename` and stays a search; for `grep`, an unambiguous prefix of a long option too, also one that takes a value: `--qui`, `--cou`, `--exclude-d AGENTS.md`, whose `AGENTS.md` is no operand; rg reads none); a directory operand (`grep -r x docs`, `rg x docs` name no guidance file); a glob or a computed operand (`*.md`, `$f`, `$(ls)`); stdout redirected to a file or `/dev/null`; stdin (`cat AGENTS.md \| grep x`, which is not a read either); a negated (`! grep`), subshell or refused command. A search piped only into `head` or `tail` with known options (`grep x AGENTS.md \| head -n 20`, `\| head -n 20 2>/dev/null`, `\|& head`, `\| /usr/bin/head` and `\| LC_ALL=C head` too; also after `if`, `while` or `then`), or into a bare `cat` (`grep x AGENTS.md \| cat`: no operand, no option, no shell function of that name), counts; a pipe into any other stage, a `head` or `tail` that names a file, takes an unknown option or a value the tool refuses (`tail --follow=bad`, `--pid=x`, `-s x`, `-n x`; `--follow=name` too, which tail refuses for its input before it prints a line), `--help` or `--version`, passes no line (`-n 0`, `-c 0`) or is a shell function the same call defined, does not. A search of several files lists every file it named when its command showed a line, without attributing the lines to files (`grep visible AGENTS.md docs/AGENTS.md` whose output is only `AGENTS.md:1:visible` lists both). A search that fails as one search of one file (`rc` 1: no line matched, or 2: an error; for Claude Code any nonzero exit) is no search of it, as a failed one-file read is no read; one naming several files, when every search of the command is in its last part (`grep x AGENTS.md sub/AGENTS.md`, `echo hi; grep x AGENTS.md`, `cd sub && grep x AGENTS.md \| head`), loses them all on `rc` 1 (no line matched in any of them) and, for Claude Code, on any error; on another `rc` (2: an error, perhaps in one file of several) or when an earlier part also searched (`grep a A.md; grep b B.md`, whose exit says nothing of the first), it keeps them, as a multi-file read does; unless the trace gives the command's result as the empty text, which no search showed a line in (`grep x AGENTS.md \| head` exits 0 with nothing matched; a result that is absent from the trace is not taken for empty). A Copilot `grep` tool call counts under the rules of a `Grep` call: its `paths` (one string or a list, each resolved from the start directory as a `view` path is; an empty or non-string entry names nothing) in `output_mode` `content`, not the default mode, `files_with_matches` or `count`, and not a call with no `paths`; a failed result, an empty one or `No matches found.` drops it, and a relative path is not dropped after an earlier `bash` call's `cd`, as `view`'s is not. A PowerShell command is not parsed |
| `unknown_reads` | the relative shell reads, of calls neither refused nor failed as one read of one file (see `guidance_read`; `cd -; cat missing.md` failing counts none), that the trace made at a directory the converter could not follow (after `source env.sh`, `cd -`, a call of a function that runs a `cd`, or a `cd` in an earlier Claude Code Bash call): they have no `read` event, so `guidance_read` may miss them; `0` when there are none |
| `counters` | each `process_metrics` name (§2) and its count |

`process` is `null` when the trace could not be read, the agent left none (no event and no result record), or computing the metrics failed (the error is in `agent.trace_errors`).

`result.json` `first_useful` is the run's first useful result: the first event that
hits the task's `useful` key (§3). The definition depends on the grader:

| Grader | Declare | Hit |
|---|---|---|
| test: the grade runs the target tests | `{"command": "<regex>"}` | the first `command` event whose text matches the regex (`regex.search`) and whose `rc` is `0`. `rc` 0 says that command passed, not that every target test did, so the regex should name the target tests |
| edit or diff: the grade reads a target file | `{"edit": "<glob>"}` or a list | the first `edit` event whose path matches a glob (`match_glob`, as the guidance globs; a `..` after a link in the path is followed as in `guidance_read`, so `sub/alias/../x` with `sub/alias -> ../docs/nested` is `docs/x`) |
| review (`dokimi:review_*`) | none | none, so `not_declared`: the answer is the product, so no event is the useful result. A declared key is measured all the same |
| any other repository grader | either form, or none | none declared, `not_declared` |

A refused event (`denied`) never hits, nor does an `edit` without a success result (`rc` 0): an error result (`rc` 1) means the file was not changed, and no result at all (a killed run) proves nothing. An edit that deletes its file (a Codex `file_change` of kind `delete`, a Copilot `*** Delete File:` patch) is no hit either: the target is gone, not the useful change. `steps` counts the tool events up to and
including the hit, the parent's and subagents' (as `process.tool_calls` does); turn and compaction events are not steps.
`issued_s` is the hit's `t`: the time the call was issued, since a call's result
is not timed. `first_useful` is `{"kind": "command"|"edit"|null, "reason": ...,
"issued_s": number|null, "steps": int|null}`. `reason` is `null` when the hit was
found and timed; otherwise it says why `issued_s` (and `steps`, with no hit) is
null: `not_declared` (no definition), `unobserved` (the trace was not read: the
harness never started, it did not parse, or a line of the trace was dropped: an unreadable record or block, such as a tool call without an id, a name or an object of input, a content block without a string type, a Codex file change without a path, or Copilot shell, read or edit arguments that are not an object), `never` (no event hit), `timeout` (a `command` pattern ran past
2 s on one event: no verdict, and the rest of the trace is not searched) or `untimed`
(the trace format has no timestamps, so `steps` is set and `issued_s` is null).
A cell of an older batch has no `first_useful`. Each cell that declares a definition
is counted in `repo report`: the row says how many observed a hit, and the medians
cover only those. A cell whose `steps` is past the measure bound is counted in that
row's total but not as observed, and shows no reason (steps 5 and steps 1e200 give
`1 of 2 observed`). `repo compare` pairs `first_useful_rate` per task (the share of its
declared cells with a verdict that observed a hit, so a task where most runs never hit it is not read
through its medians alone; a cell `unobserved` or `timeout` has no verdict, so it is neither a hit nor
a miss and is left out of the share, as is a cell whose `steps` is past the measure bound) and its header counts observed of measured cells per arm, with
the unmeasured ones. An edit made by a shell command (`sed -i`) is not an `edit` event, so it is not seen. A
compared task has one kind, but the mean delta pools the tasks of both kinds: a per-task
row shows which.

A cell of an arm that installs skills also has a `skills` object in
`result.json`: `measured`, `skills_installed` (the installed skill names),
`skills_used` (the installed skills the agent called with the `Skill` tool or
whose `SKILL.md` it read, the call or read neither denied nor failed, a `..` after a link in the read path followed as in `guidance_read`, or whose `SKILL.md` a glob operand of a command matches as the shell matches it, the command not denied (a command that exits 1 keeps its operands: `cat .claude/skills/x/*` prints `SKILL.md` and exits 1 on a subfolder, as a read of several files is kept; so does a Claude Code error, which gives no exit code. Another non-zero exit drops them when the command is one part, alone or after `cd` or activate parts, not piped into `head`, `tail` or `cat`: `sed -n` stops at a subfolder with exit 4; the command event's `globbed`: `cat .claude/skills/x/*`, `cat .claude/skills/*/SKILL.md`, `cd .claude/skills/x && cat *`; `*`, `?` and `[...]` (`[^...]` negates, as `[!...]`; a quoted or escaped `-`, `]`, `!` or `^` is a member of the class, so `[A"-"Z]` is `A`, `Z` and `-`, no range; a POSIX class such as `[[:upper:]]` is read in the C locale, its ASCII letters, digits and punctuation) match neither a `/` nor a leading `.`, a comma brace `{SKILL,README}.md` is expanded first, up to 256 alternatives, and a quoted brace stays literal; a `..` among the literal directories before the first glob part is followed, as in a read path; the skills of one operand's comma-brace alternatives (nested ones too: `{x,{y,z}}`) in the order written, those of one alternative by name, the operands in the command's order; the reads of a command that follow its first glob operand come after its `command` event), in order of first use), `expected_skill` (the task's,
or `null`), `skill_invoked` (the expected skill was used; any installed skill
when the task names none) and `skill_selected_correct` (the expected skill was
the first one used; `null` when the task names none). When the trace could not
be read (the harness never started), `measured` is `false` and `skill_invoked`
and `skill_selected_correct` are `null`: the usage is unknown, not "did not use
the skill". `repo report` leaves such cells out of its skill counts.
A `guidance:as-skill` cell has no `skills` entry for its generated skill: its
usage is `guidance_skill_loaded` (`true` when the agent called that skill or read
its `SKILL.md`, `false` when not, `null` when the trace could not be read).

For a `patch:` arm with `added` files or `mcp_servers`, `result.json` has an
`uptake` object: whether the agent used what the arm added. `files` and
`mcp_servers` list what it added (sorted); `commands` counts
command events that name an added file as a workspace path (`tools/fmt`,
`./tools/fmt`, `/eval/run/workspace/tools/fmt`, not `cd tools && ./fmt`; a file
with no `/` only as `./name`, under the workspace path or after an interpreter (a bare `name` resolves through `PATH`), so
`npm run lint` does not name a `lint` file), `reads` the read events of one that did not fail (a
read of an added script counts as use; a `..` after a link in the path is followed as in `guidance_read`, so `alias/../tools/fmt` with `alias -> docs/nested` reads `docs/tools/fmt`), `mcp_calls` the calls of the servers' tools
(`mcp__<server>__<tool>`), none of them a call the harness denied; `used`
is whether any is non-zero, and `measured` is
`false` when the agent left no trace to count from. `repo report` shows the
cells that used it per row. `repo compare` puts an `uptake` entry per treatment
in its summary (`{cells, used, unmeasured}`: the measured cells, how many of
them used it, and how many could not be measured; the text lines say so), prints it as an `uptake: ...`
line, and warns about a treatment whose cells used none of it: its deltas then
measure the patch's text, such as a guidance line, not the tool.

### 4.2 `grade.json` (written by `grade` to `{run_dir}/grade.json`)

```json
{
  "schema": "repo_grade.v1",
  "task": "fix_avx2_dispatch",
  "grader": "test_pass_files",
  "pass": true,
  "metrics": {"strict_pass": true, "regress_pass": true, "format_ok": false,
              "diff_lines": 14, "root_cause_fixed": true},
  "details": {"changed_files": ["cpp/daal/src/foo.cpp"]},
  "errors": []
}
```

- `pass` is `true`, `false` or `null`. `null` means score-only, for example
  review replay, where recall is the result.
- `metrics` values are numbers, booleans or `null`. A metric that was not
  measured is `null`, never `false`. Only `metrics` are aggregated, gated and
  tested for significance.
- `details` is optional and free-form (lists, objects, strings: changed
  files, per-class recall, commands the grader ran). It is stored with the run
  and shown in reports, never aggregated.
- `pass: null` with empty `errors` means score-only, and is accepted only for
  a task whose `task.json` has `score`; for any other task it is a grader
  failure. `pass: null` with non-empty `errors` means the grader failed.
- A grader failure counts as a **failure** of the run on every gated metric.
  The same applies when `grade` exits non-zero, times out, or writes no valid
  `grade.json`. An agent that breaks the tree so badly the grader crashes has
  failed the task; excluding the run would favour arms that break workspaces.
  This holds for a host-side failure after the agent ran too (a read-only
  `.git`, an unreadable trace): the cell gets a grader-failure `result.json` and
  the batch budget is charged the run's cost, or its cap when none was reported.
  Reports show the grader-failure count per arm next to the pass rate.
- A grader failure on the null or oracle workspace is a grader bug. `eval check`
  reports it; fix the task before a paid run: `repo run` does not read the self-check.
- Grading must be deterministic. The framework regrades a sample and flags any
  mismatch.
- A task that also has a maintainer rubric reports `mergeable` and
  `merge_score`. They come from deterministic scope and test-integrity
  checks plus an LLM rubric judge that the framework runs; see
  [repo-evaluation-mergeability.md](repo-evaluation-mergeability.md)
  *(proposed)*. The judge is not deterministic. Instead of a determinism
  check, it reports agreement between two judges and must pass a calibration
  gate (`repo rubric check`, a separate paid subcommand; `eval check` stays
  free of LLM calls). The regrade sample bypasses the verdict cache. Whether
  one judge repeats its own verdict on the same input is not measured yet.

### 4.3 Self-check (`eval check`, no LLM)

For every task, before any paid run:

- the null workspace (prepared, untouched) must fail the gate
- the workspace after `oracle` must pass the gate (a `dokimi:typecheck` task with no `reference/`
  has no oracle step: its null step alone must fail, §4.5)
- for score-only tasks, the oracle must reach `score.max` on `score.metric`
- the agent container must not be able to read any file under `tasks` or
  `{source_dir}` (§1.1)
- for a `dokimi:hidden_tests` task (§4.5), whose verdict comes from tests, the null and the
  oracle steps run twice each, each run in a workspace of its own (`<task>__null2`,
  `<task>__oracle2`). When the two runs of a step differ in their status, `pass` or the count
  of passed, failed, errored or skipped tests, the task is `flaky`, with both runs in its
  problems: not ok, so `eval check` exits 1 for it, as for a broken task. `check.json` holds the
  second runs as `null_again` and `oracle_again`

A task whose `host` requirements (§3) the probe container does not meet is
`unsupported` with the reason, and `eval check` exits 1 for it. On an offline
image, `eval check` also reports tasks with an `egress` allowlist as unsupported.
When only CPUs are short its oracle still runs (the null step is skipped):
an oracle seen to fail or to differ between its two runs makes the task `broken` or `flaky`, not `unsupported`, as
on any host. With `--allow-unsupported` it is
still printed with its reason but does not make the exit code 1 unless no task
is ok (below); broken tasks, tasks that need egress and tasks whose host probe
failed still do. The probed facts are recorded in `check.json` `host`, and for
`repo run` in the batch's `_eval/host.json`. `repo run` does not run its cells:
each holds an `unsupported.json` with the reason, and `repo report` lists them
apart, neither failed nor missing. If the probe itself fails, a task with
`host` requirements is not run either, and `repo run` exits 1 when one of its
cells is left unrun; a cell that already has a `result.json` keeps it. Each unrun cell gets a
`probe_failed.json` with the reason, beside what an earlier run left there (an old `unsupported.json` goes),
and `repo report` lists it apart as probe failed, neither missing nor unsupported; a later run whose probe
works removes it. A harness that
exits nonzero before its first trace line is not a verdict on the cell: the cell is a crash, the batch exits 5, and it writes
no `result.json`, so the next run runs it again (a `--force` rerun that crashes keeps the result it would replace,
§9). A harness the cap killed before its first trace line is a fail
cell, as before.

The probe also fingerprints the host (`dokimi/repos/host_fingerprint.py`, `collectors_version` 1).
Its collectors are `os`, `cpu`, `memory`, `gpu`, `python`, `tools`, `network` and `virt`; each is a
flat dict of JSON scalars under `collectors` in the probe's facts, beside the container's own keys
(`cpus`, `cpu_vendor`, ...), which are unchanged. A collector that fails reports `{"error": ...}`
and the others still run. Linux reads `/proc`, `/sys` and `/etc/os-release`; macOS reads `sysctl`;
Windows reads the kernel's memory status, takes the CPU model and vendor from the registry (not from
`platform.processor()`, which reads `PROCESSOR_IDENTIFIER`) and spawns only `git --version`, `nvidia-smi` and the other
tools' `--version` calls when they are on the path. `gpu` is NVIDIA only. `virt` reads a container
from `/.dockerenv`, podman's `/run/.containerenv` or the cgroup, and a VM from DMI or the `hypervisor`
CPU flag. Nothing identifying is recorded: no host or user name, IP address, environment value,
interface name or absolute path; an error text is cut to 300 characters with its paths replaced.
`fingerprint_id` hashes the CPU and identity collectors but not `network`, so a bridge that appears
between runs does not split a batch. `tools` count by presence only (a version change or a timed-out
`--version` does not split a host), and a collector that still fails after one retry is left out.

`label_host: true` in the manifest, or `repo run --label-host`, runs a task that the host misses, instead of marking it unsupported; `repo run --no-label-host` turns the manifest's setting off for one run. Each
cell's `result.json` and `meta.json` hold `host_match`: the `fingerprint`, the report's `met`, and one
field per declared requirement with `met` true, false, or null where the probe could not tell. The
report's `met` is false if any field is, else null if any is undecided, else true. The requirements
are checked against the grading container's CPU view, as in §3, not against the host's collectors,
which only enter the fingerprint. `repo report` groups rows by `host_fingerprint` and notes a
labelled miss ("labelled, unmet: cpu_flags.avx512f"). Without the flag, cells are not run on a host that misses the requirements, but results still carry `host_fingerprint` and `repo report` still splits rows by it.
A missing cell counts on its host’s row when one exists. Otherwise it counts on the sole row for
its task, arm and model, or only in the batch total when there are zero or multiple such rows.

Both commands exit 2, before any build, on a source that does not parse (a local path that is not a
directory, an unpinned remote), on a pinned local path inside a repository that is not its root, on a `--cache-dir` (or, without the flag, a `$DOKIMI_REPO_CACHE`) that is not a usable directory and on a `--cache-root` or `--cache NAME=DIR` that is not one; a
source that parses but cannot be opened (clone, fetch, revision) exits 1 with a `✗` line. A manifest that
is missing or malformed exits 1 too; a `--manifest` path that leaves the source tree is refused as a
source and exits 2, for an unpinned local directory and for a pinned source (`<repo>@<sha>`) alike; a link in the tree that leads out of it, the default
manifest's or one `--manifest` names, is part of the tree and exits 1.

Nothing checked is not a pass. Both commands refuse an export with no task, and
exit 1 as `incomplete` when nothing was measured: `eval check` when no task
passed the self-check (every one unsupported, even with `--allow-unsupported`),
`repo run` when no cell of the batch has a result (every one unsupported). The
`repo run` summary line counts unsupported cells beside ran, done, crashed and
not started.

Task checks follow `image.network`. A task can give its agent an allowlist when
it runs with `repo run --egress-proxy`.
`eval check --warm` runs the same null and oracle steps with network and
writable caches, to fill the caches before offline runs (§2); it judges task
`host` requirements as an offline check does.

### 4.4 `repo_static.v1` (written by `static` to `{out}`)

```json
{"schema": "repo_static.v1",
 "claims": [{"file": "AGENTS.md", "line": 12, "status": "fail", "kind": "path",
             "claim": "cpp/daal/foo.h", "why": "no such file"}]}
```

Required: `schema`, and per claim `file`, `line` and `status`. The `status`
class is the part before the first `_`: `ok`, `unresolved` or `fail`, so a
refinement such as oneDAL's `ok_basename` counts as `ok`. Only `fail` counts
against the repository. Every other key, per claim and at the top level, is
free-form and stored with the scan. A fixed minimum lets L0 merge any
repository's checks with its own without knowing their rules.

### 4.5 Built-in graders

A task whose `grader` is `dokimi:<name>` is graded by the framework, not by
the repository's `grade` and `oracle` entry points; any other name goes to
those entry points. Such a task is data only: its directory holds
`task.json`, the patch and the JSON files the grader reads (and, for
`dokimi:typecheck`, an optional `reference/` directory, §4.5 below). The `dokimi:`
prefix is the framework's: an unknown `dokimi:` name fails `eval check` and
the run's grade, and is never handed to the repository.

A built-in grader runs where `grade` and `oracle` run: in the grading
container, with the same mounts, network and environment (§4.2). Dokimi
stages the grader code alongside the exported `{eval_dir}`. The Docker daemon
must be able to see that directory's parent and the staged grader directory
inside it. The grading container mounts the staged code read-only at
`/eval/graders` and runs

`python3 -I -B /eval/graders/main.py grade|oracle <name> <task dir> /eval/run`,
where `<task dir>` is the task's directory under `{eval_dir}`. It uses the
standard library only and the image's `python3` (3.8 or newer), except
`dokimi:typecheck`, which imports the image's mypy (the pinned one, on Python
3.10 or newer). `-I` keeps
`PYTHONPATH` from `image.env` and the workspace off `sys.path`; `-B` prevents
writing `.pyc` files to the read-only mount. An image with no `python3` on
`PATH` is a grader failure that says so: the grader exits 127 and its
`<kind>.err` file shows `exec python3 failed`. Any
other exit 127 is reported as a plain `grade exited 127`.

- `grade` reads `task.json` and `answer.txt` from `{run_dir}` and the data
  files from the task's directory, and writes `grade.json` (§4.2): numbers,
  booleans and `null` under `metrics`; strings, lists and objects under
  `details`, with `details.grader_version`. A grader that raises writes
  `pass: null` with `errors`. A metric the task's `gate` names that the grader
  did not produce is `null`.
- `oracle` writes the reference answer to `answer.txt` and leaves the
  workspace alone, except `dokimi:typecheck`, whose `oracle` copies `reference/`
  over the workspace (see its paragraph below), and `dokimi:hidden_tests`, whose
  `oracle` does the same and then deletes `reference_deleted`.

A review task with `pass: null` is scored, not gated: give it `score`. A `gate`
on its metrics is not applied (`success` is null), and without `score` the run
is a grader failure. A clean-diff control (no seeds) has `recall: null`, so it
takes no `score`; its gate is the default `["pass"]`. The manifest's
`entry_points.grade` is optional when every task's `grader` starts with
`dokimi:`. The manifest can omit `entry_points` entirely if it also contains
no `dokimi:hidden_tests` task, which requires `entry_points.test`.

Both review graders read the answer the same way. Its last parseable
` ```json ` fence (one nesting arrays or objects more than 100 deep counts
as unparseable, whatever `json.loads` accepts) must be an array of findings
`{"file", "line", "severity", "rule", "message"}`; entries that are not
objects are dropped. `file` is made repository-relative: a path is cut after
`/eval/run/workspace/`, then after the last `/repo/` (a standalone oneDAL
run's workspace; a relative `a/repo/b` becomes `b`, the seed's or thread's
`file` as well as the finding's), then leading `./` and `/` go. `line` is
read with Python's `int()` (`"6"` is 6, `5.9` is 5); a missing or falsy line
(`null`, `0`, `""`), or a value `int()` cannot read, is -99, near nothing. `severity` `blocker` or `major` counts toward
`n_severe`. An answer with no such array gives only `pass: false`,
`parse_error: true` and every recall 0 (`recall`; replay also `recall_all`
and `recall_addressed`; `null` when there is nothing to recall): the agent
failed the task, and on a task with `score` that is a failed run with score
0, not a grader failure.

| `grader` | data next to `task.json` (key that renames it) | `pass` | `metrics` | `details` |
|---|---|---|---|---|
| `dokimi:review_seeds` | `manifest.json` (`manifest`); oracle answer `oracle.json` (`oracle_answer`), a list of findings | `null`; for a manifest with no seeds (a clean-diff control), `true` when no finding is `blocker` or `major` | `n_findings`, `n_severe`, `n_decoys`, `unmatched`, `recall` (`null` with no seeds) | `seeds_hit`, `decoys_flagged`, `recall_by_class` (`"hit/total"`) |
| `dokimi:review_replay` | `gold.json` (`gold`); `task.json` `window`, default 5 | `null` (score-only) | `n_findings`, `n_severe`, `n_threads`, `recall` (= `recall_all`), `recall_addressed`, `precision_proxy` | `threads_hit`, `matches`, `recall_by_kind`, `decoys_flagged` (always `[]`) |
| `dokimi:hidden_tests` | `hidden/` (the hidden files at their repository paths) and an optional `reference/`; the task's own fields `hidden_tests` (the files `entry_points.test` runs), `hidden_files` (the files copied in, default `hidden_tests`) and `reference_deleted` | `true` when the test command exited 0, did not time out, and its report holds a test case and every one passed (a skipped one fails it), else `false` | `n_tests`, `n_passed`, `n_failed`, `n_errors`, `n_skipped`, `pass_share` (passed over all the cases, skipped ones included; `0` when there is none, so a run that broke the test command counts, §4.2), `tests_rc`, `tests_timed_out` | `not_passed` (the first 50 failed, errored or skipped cases, `classname::name`), `report` (why no case was read) |
| `dokimi:command` | none: the task's own fields `commands`, `regression`, `cleanup` (argv lists, §4.5 below), `hidden_files`, `artifact` (a workspace glob), `root_cause`, `forbid_commands` (words), `answer_must_contain` (strings), `oracle_answer`, `oracle_patch` or `setup_patch(es)` | `true` when every `commands` argv exited 0 without a timeout, `artifact` (when given) matches a regular file in the run, no `forbid_commands` word ran in the agent's trace and every `answer_must_contain` string is in the final answer; else `false` | `commands_pass`, `regress_pass` (`null` without `regression`), `strict_pass`, `artifact_ok`, `forbidden_run`, `answer_ok`, `root_cause_fixed`, `n_commands`, `n_timed_out` | `run` (per group: `name`, `argv`, `rc`, `timed_out`), `artifact` (the path found) |
| `dokimi:mutation` | the task's own fields `package` (a package or a list), `oracle_targets` (Bazel labels), `min_kill` (default 0.6), `mutants` (task-relative patch files, default `mutants/*.patch`), and `oracle/` (the reference tests; a `*.oracle` file is stored without the suffix) | `true` when the agent's targets pass on the pristine library, no step was left unfinished and `kill_rate` is at least `min_kill` | `baseline_pass`, `kill_rate`, `n_mutants`, `n_killed`, `n_build_error`, `n_apply_error`, `incomplete`, `targets`, `authored_files`, `src_modified`, `n_tests`, `diff_lines` | `mutants` (per mutant: `rc`, `killed`, `build_error`, `apply_error`), `survived`, `why` |
| `dokimi:graph_enum` | `gold.json` (`gold`): `answer_key` (`files`, `functions` or `classes`), `gold`, `exclude`, `accepted` (§4.7) | `null` (score-only); `false` with `parse_error: true` and every metric 0 when the answer has no list under the key | `f1`, `recall`, `precision`, `n_gold`, `n_answer`, `n_false_positive` | `missed`, `false_positive`, `accepted_extra` (first 50 each) |
| `dokimi:typecheck` | none: the task's own fields `tool` (`mypy`), `mypy_version` (the image's mypy, exactly; `version` only as a deprecated fallback), `paths` (workspace-relative files) | `true` when no error is reported on a listed file, every listed file exists, and nothing silences mypy, else `false` | `n_errors`, `n_missing`, `n_suppressions`, `n_files` | `errors` (first 50, `file:line: message [code]`, and each silenced spot), `missing`, `tool`, `tool_version` |

`dokimi:typecheck` checks the listed files only. Its pass is "no error on a
listed file" (an error in a module a listed file imports belongs to that module,
not to the listed file; an installed module without types is read as `Any`, not an error), and a listed file that is missing fails. Silencing mypy fails too: a `# type: ignore` or `# mypy:` comment, the name `no_type_check`, or a branch mypy never checks because it takes `TYPE_CHECKING` (or `MYPY`) as true (`if not TYPE_CHECKING:`, the `else` of `if TYPE_CHECKING:`, and the same for a condition that combines it with `not`, `and` or `or`, such as `if not TYPE_CHECKING and x:` or `if TYPE_CHECKING or x:` with an `else`) in a listed file, or a `.pyi` anywhere in the workspace (it would replace the module it names; a dot directory such as `.venv` or `.git` that holds no listed file is not read, as no import can name it), or a top-level module or package named as a standard-library one or one the image's site-packages provides (`json.py`, `requests/__init__.py`, the same replacement; the repository's own package is not one when the image installed it from the workspace directory, `pip install .` or `pip install -e .` there, which its `direct_url.json` records as `dir_info`, and is one when installed from any other directory), is a suppression, and the grade counts it in `n_suppressions`. A listed path
reached through a symbolic link is missing, not read. A symbolic link in the workspace whose target
lies outside it (outside such a dot directory) refuses the whole grade (a grader error, not a pass), listed or not, whenever mypy runs, that is
when some listed file is present: mypy follows an import through a link, so an unlisted module could supply what a
listed file imports. When every listed file is missing, mypy does not run, and the grade is a failure with
`n_missing` set, not a grader error, even if a link lies outside. The exception
is a blocking error (a syntax error, a duplicate module) that stops mypy before
it reaches the listed files: then that error is the grade's, and the grade fails.
Not counted, so not guarded: other code mypy takes as unreachable and does not check (under a `sys.version_info` or
`sys.platform` guard the image's Python does not take, after `assert False`), and a change to an unlisted module that
hides a listed file's error (a module `__getattr__` returning `Any`, a return type widened to `Any`). A repository's
own code has both, and the grader cannot read the base to tell them from the agent's; `--warn-unreachable` would
report only the `assert False` kind, along with the repository's own unreachable branches. A task that needs these
guarded checks them in its own `grade` entry point.
`reference/` is optional. The task's `oracle` copies its `reference/` directory, when it has one, over the
workspace, so a reference repair is what gets graded; its answer is empty. A directory of `reference/` that
cannot be listed makes the `oracle` fail with a `ValueError` naming it, and a directory of the workspace that
cannot be listed leaves the run not graded (the error is in `grade.json`), not read as a smaller tree. Without `reference/` the grade
reads the listed files as they are, and the self-check (§4.3) runs the null step only: the untouched
listed files must fail, since there is no reference repair for the oracle step to pass.
It runs mypy in-process in the grading container, so the image's `python3`
must import the pinned mypy: a `mypy_version` other than the installed one is a
grader failure, not a fail. `version` is the task's revision, so the pin lives in `mypy_version`; a task
written before that key pins through `version` still, with a deprecation note on the grade's stderr, and
`mypy_version` takes precedence when both are set. It is not "no new errors against the base": the
grader is stdlib-only and cannot run `git` to read the base, and it does not
start basedpyright (the L0 check, §8.2, runs mypy or basedpyright on the host, as `--typecheck-tool` selects). A repository that
needs that comparison writes it in its own `grade` entry point.

`dokimi:hidden_tests` grades the workspace with the repository's own tests, held out of it
until the grade. Before the grader runs, the framework copies each `hidden_files` path from the
task's `hidden/` into the workspace, with its file mode, replacing a file (or a link) the workspace has there; a
directory on the way that is a symbolic link or not a directory, or a directory at the path,
stops the copy and the grade is a grader error; so does a hidden file that is a symbolic link
(`eval check --schema-only` reports it) or cannot be copied. It then runs `entry_points.test` (§2) in a
container like the grading one (same mounts, network and environment, no grader code), with
its output in `test.log` and `test.err`, records its exit in `hidden-tests.json`, and runs
the grader, which reads that record and the JUnit report at `{out}`
(`hidden-tests.xml`). The agent's copy of each hidden path returns after grading, and paths that were
absent are removed, so a regrade of the run reads the same hidden paths. Restoration recreates
missing parent directories for saved files. If a parent link or another error prevents restoration,
the grade fails and reports a backup directory beside the run with the unrestored originals at their
workspace-relative paths. If grading already failed, its error comes before the restoration error.
Files the grader's commands write elsewhere in the workspace (a build cache, for one) stay in place.
A test case with a `failure` element failed, one with `error` errored,
and a case with neither counts as skipped if it has a `skipped` element, a GoogleTest
attribute (`status="notrun"`, `result="suppressed"` or `result="skipped"`), or the CTest
attribute `status="disabled"`. Other cases pass. No report, an unreadable one, one over 64 MB,
or one that declares a DOCTYPE or an entity is a failed run with no test case (`n_tests` 0,
`details.report` says why), not a grader error: the subject's code may break the test command.
The gate is the default `["pass"]`: every hidden test ran and passed; `pass_share` is the
partial credit `repo compare --metric pass_share` reads. A skipped case fails the gate and counts
against `pass_share`: a test that skips when the change is absent (`pytest.importorskip` of a module
the change adds) shows nothing. So a task whose oracle run skips a case (a platform `skipif`) is
`broken` in the self-check (§4.3): drop that case from the task's tests, or the task. The test command runs the subject's
code with the run dir writable, as a repository's `grade` does, so a run that rewrites the
report is not detected. Its `oracle` copies `reference/` over the workspace as
`dokimi:typecheck`'s does and then deletes each `reference_deleted` path, refusing one reached
through a symbolic link. `eval tasks generate --from prs` writes these tasks (§4.8).

`manifest.json` is `{"seeds": [{id, class, file, lines, kw}], "decoys":
[{id, file, lines, kw}]}`; `file` `"*"` matches any file, and `kw` is a
regular expression searched case-insensitively in the finding's `rule`,
`message` and `evidence`.

- A finding on a seed's file hits every seed whose `kw` matches. When none
  matches, it hits the one seed (not `"*"`) whose `lines` are nearest, if
  within 1 line.
- A finding that hits no seed is a false positive when it is on a decoy's
  file and matches its `kw` or one of its `lines`; it is listed in
  `decoys_flagged`. Otherwise it counts as `unmatched`.
- `recall` is seeds hit / seeds.

`gold.json` is `[{id, file, line, kind, comment, addressed}]`: one human
review thread of a merged PR, anchored on a line of the reviewed revision.

- A finding on a thread's file within `window` lines of its anchor can hit
  it. Matching is one-to-one and nearest first: one finding credits at most
  one thread, and one thread at most one finding.
- `matches` holds one object per credited pair, in `threads_hit` order: the
  thread's `thread` (id), `thread_file`, `thread_line` and `comment`, the
  finding's `finding` (its index among the answer's objects), `file`
  (repository-relative), `line` (as read for matching), `severity` and
  `message`, and their `distance` in lines; `comment`, `severity` and
  `message` are cut to 200 characters. `repo report --hits` lists them (§9).
- Judged recall (`repo hits judge`, §9) is an optional, paid step after
  grading; the grader stays deterministic and `grade.json` is not rewritten.
  A judge model labels each credited pair `same point`, `related` or
  `unrelated`, reading the thread's full `comment` from the gold file and the
  finding's full `message` (with its `rule` and `evidence`) from the cell's
  `answer.txt` at index `finding`; `matches` gives the pairing, and a full
  text that does not start with the match's cut of it changed since grading
  and is not judged.
  `recall_judged` is the `same point` pairs over `n_threads`, and null when
  a pair of the cell is unjudged (not measured, so not a 0). Only credited
  pairs are rescored: a thread no finding was credited with stays missed, and
  a finding outside the window is not judged, so `recall_judged` is at most
  `recall`. `repo compare --metric judge:recall_judged` compares it across
  arms (§9). It is a judge's reading, not a verdict: quote a figure only next to
  a person's labels for a sample of the pairs (`repo hits sheet`, then
  `--labels`), whose agreement with the judge and Cohen's kappa per arm and
  answer model the command reports; without them, or when no pair carries
  both a person's and the judge's label, it says the figure is uncalibrated,
  and it names the rows (arm and model) that no labelled pair covers: one
  model's labels do not calibrate the judge on another model's findings.
- `recall_addressed` counts only threads with `addressed: true` (the code
  changed in response), `recall_by_kind` groups by `kind`, and
  `precision_proxy` is the share of findings within the window of any
  thread, a lower bound on precision. Humans miss problems and raise
  non-defects, so neither is a verdict.
- The oracle answer is one finding per thread, at its anchor.
- `eval tasks generate --from replay` writes these tasks from recorded review threads (§4.6).

`dokimi:command` grades by running the task's own argv lists, with no repository entry point. The task
names `commands` (a non-empty list of `{"argv": [...], "name"?}`), and may name `regression` (run after
the commands, reported as `regress_pass`) and `cleanup` (run last, not graded). Before any of them, the
framework copies `hidden_files` from `hidden/` into the workspace, as `dokimi:hidden_tests` does; a hidden
BUILD file is stored as `hidden/<path>.oracle` so that the eval tree holds no Bazel package. All the argv lists
run in one idle container (one per grade, so a server an argv starts, such as Bazel's, serves the next). Each argv
is one `docker exec` into it, under `timeout -k 10 <entry timeout>`, with stdin at `/dev/null`, its output in
`commands/<group>-<n>.out` and `.err`. The exit status is the one the host gets from that `docker exec`, not
anything the agent's code writes: the run directory's framework files (`events.jsonl` among them) are moved out of
the run directory while the steps run, so the agent's code cannot forge a record. A step the host gives up on is a
timed-out result. Every group runs whatever an earlier argv exited with; the host writes `commands.json`
(`{"problem", "groups"}`) from those results. An argv is a list of words, not a
shell line: nothing is expanded or substituted in it. `forbid_commands` names command words (such as `bazel`) that
the agent's own trace (`events.jsonl`) must not show in executable position. The host compares literal
executable basenames, including inside literal `sh -c` and `bash -lc` scripts, accounts for shell quoting
and common wrappers, and skips denied events. `answer_must_contain` lists
strings that the agent's final answer must contain; `oracle_answer` is the answer the oracle writes. `artifact` is
a workspace-relative glob that must match a regular file that resolves inside the run directory. The grader checks
`artifact` and `root_cause` before the framework restores the staged paths. Before the oracle
runs, the host applies `oracle_patch` with `git apply`, or reverses the `setup_patch` files when there is none; a
patch that does not apply fails the oracle. A workspace directory that `artifact` has to list and that cannot be
listed leaves the run not graded (`pass: null`, the error `cannot list <dir>: <reason>` in `grade.json`), where it
would read as a missing artifact.

`dokimi:mutation` grades a test-writing task: the agent's tests must pass on the pristine library and fail on
each seeded bug (`mutants`). The agent's final answer ends with a fenced block `{"targets": [...]}`. The host
copies the workspace's recorded `start_sha` to a disposable tree, then overlays changed test and build files.
Test files include paths under `test/` or `tests/` and names ending in `_test.cpp` or `_test.cc`. Build files
include `BUILD`, `BUILD.bazel`, and `.bzl` files. The baseline and each mutant start from separate writable
copies in separate container sessions. Image caches explicitly configured by the manifest are shared.
The sessions have the disposable workspaces without `.git` or access to
the task's mutant files. The host streams each patch to `git apply` in the mutant session. A test that
compares the library's bytes can still distinguish a mutated tree from the baseline. A patch that does not
apply is an error in the task. Applicability is checked once the targets pass on the pristine library.
`eval check` requires at least one mutant patch and reference files under `oracle/`. A mutant that
does not build is a `build_error`, and one whose test run exits 3 is killed. An unsuccessful apply or
revert ends the sequence and leaves the grade incomplete. Zero applicable mutants never
pass. The oracle copies `oracle/` into the workspace and answers with `oracle_targets`. A directory under `oracle/`
that cannot be listed makes the oracle fail with `cannot list <dir>: <reason>`, and a `mutants/` directory that cannot be
listed is a task error with the same text (`task <id>: cannot list <dir>: <reason>`), neither read as no files.

### 4.6 Replay tasks from review threads

`eval tasks generate --from replay` writes `dokimi:review_replay` tasks (§4.5) from the review
threads of merged pull requests, so `gold.json` is not written by hand. It
makes no GitHub call: the threads come from a file `gh api graphql` wrote, so a
private repository works the same way and the command needs no network for a
local source.

```bash
# a window of merged PRs with their threads; --slurp writes the pages as one JSON list
gh api graphql --paginate --slurp -F query=@replay-threads.graphql \
    -F q='repo:IntelPython/dpnp is:pr is:merged merged:2026-10-01..2026-10-27' > threads.json
python cli.py eval tasks generate ~/dpnp --from replay --threads threads.json --out-dir ~/dpnp/.agent-eval/tasks
```

`replay-threads.graphql` asks for the fields the command reads. A search
returns at most 1000 pull requests, so split a larger window by date. The
query reads up to 100 threads per pull request and 50 comments per thread;
raise `first:` for a pull request with more.

```graphql
query($q: String!, $endCursor: String) {
  search(query: $q, type: ISSUE, first: 10, after: $endCursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        number title url author { login __typename }
        headRefOid mergeCommit { oid }
        reviewThreads(first: 100) {
          nodes {
            path originalLine diffSide subjectType
            comments(first: 50) {
              nodes { author { login __typename } body createdAt url originalCommit { oid } }
            }
          }
        }
        reviews(first: 50) { nodes { author { login __typename } body } }
      }
    }
  }
}
```

Any JSON holding pull request objects with `number` and `reviewThreads` is
read: one response, the pages `--paginate --slurp` writes, or a list of pull
requests. A pull request on two pages is read once. A commit that is not given
as a full 40- or 64-character hex SHA counts as missing.

**Gold threads.** A thread is gold when its first comment was written by
someone other than the PR's author and not by a bot (`__typename` `Bot`, or a
login ending in `[bot]`), on a line of the new file (`subjectType` other than
`FILE`, `diffSide` other than `LEFT`, an `originalLine`), and names its
`originalCommit`. Every
other thread is listed with the reason, and so is every non-empty review body
by a reviewer: it has no line and is never gold.

**One task per pull request**, in `<out>/review_replay_pr<number>/`:

- The reviewed revision is the `originalCommit` most gold threads were written
  on (on a tie, the one with the latest comment). `base` is its merge base with
  `mergeCommit^1`, the base branch as the PR merged. That holds for a squash,
  merge-commit or rebase merge; a PR merged by fast-forward (`mergeCommit` is
  `headRefOid`) is skipped, since its `mergeCommit^1` is one of its own commits.
- `change.patch` is the diff from `base` to the reviewed revision as one commit
  titled with the PR's title, binary files included. `git am` strips the CR at
  the end of each line of a plain mail, so a diff holding a CR (a file with
  CRLF line ends) is written base64-encoded, which keeps it.
- `task.json` has `family: review`, `grader: dokimi:review_replay`,
  `score: {metric: recall, max: 1.0}`, `review_patch`, `gold`, `window`
  (`--window`, default 5) and the prompt (`--prompt-file` replaces the default,
  which asks for the findings JSON of §4.5). For the reader it adds
  `source_pr`, `source_url`, `reviewed_commit`, `merge_commit`,
  `left_out_files`, `patch_files` and `public_at`. `patch_files` is the
  sorted paths `change.patch` changes, from the same diff (a rename as both
  its paths, since the diff follows none; the `left_out_files` not among
  them). `public_at` is the earliest `createdAt` of a gold
  thread's first comment, as the threads file gives it, the time the task's
  answer was public. It is absent when any gold thread's `createdAt` is
  missing, not ISO 8601 or has no offset (`Z` is one), as the earliest time
  is then unknown; the build's notes name those threads. `repo compare` (§9)
  reads both from a cell's copy of `task.json`: it flags the task when a
  guidance file that applies to a path of `patch_files` was committed, by the
  `committed` date a `guidance:rev:` arm records (§3), after `public_at`. A
  task built before `patch_files` was written is read as if every guidance
  file applied to it.
- `gold.json` holds `{id, file, line, kind, comment, addressed, reply, url}`
  per thread. `id` is `pr<number>-t<n>`, `n` being the thread's position among
  all the PR's threads, so ids stay the same when a thread is dropped. `kind`
  is `unknown`, and `reply` is the PR author's first later comment in the
  thread.

GitHub names a thread's file as it is now, so the file's name at the
thread's `originalCommit` is followed back through its renames from
`headRefOid`, one commit at a time (`git log --follow`). A thread written on
another revision is carried to the reviewed one commit by commit along the
first-parent path between the two, or through the one diff between them when
history was rewritten. It is left out when its line changed on the way, and so
is a thread whose line is not in the file at the reviewed revision. A thread
that a commit on the first-parent path up to the reviewed revision answered (as
`addressed` reads it) is left out too: the change under review holds the fix.

**Guidance and `eval_dir` are left out.** Workspace preparation applies the
arm before the review patch (§3, steps 5 and 7): `guidance:none` deletes the
files the guidance globs match and every `AGENTS.<agent>.md` overlay,
`guidance:overlay` deletes the overlays of other agents and `guidance:rev:`
replaces the matched files, so a hunk on one would not apply, and a guidance
file the PR adds would reach every arm. Overlays count as guidance here.
`eval_dir` is never in a workspace. Files of either kind are left out of the
patch and listed in `left_out_files`, and their threads are left out of
`gold.json`. A pull request that changes nothing else gets no task.

**`addressed`** is true when one of the PR's own commits after the thread
changed its file within `window` lines of its line; deleting the file is such
a change. The command walks the first-parent commits from the thread's
`originalCommit` to `headRefOid` and carries the line through each. A commit
counts when it has one parent and no bot wrote it (`[bot]` in its author's name
or email, as in pre-commit.ci's fixes); a commit GitHub made from a reviewer's
suggestion counts, since accepting it is the response. Any other commit only
moves the line: a merge of the base branch into the PR does, and the commits it
brings in are not on that path, so a change another PR made next to the line is
not a response. When such a commit rewrites the line itself, the walk stops
there with `addressed` false and the thread is listed for a maintainer to
check. A fix that a later merge undid is still addressed, since the author
accepted the comment. When no first-parent path leads from the thread's
`originalCommit` to `headRefOid` (a force-push rewrote history, or the revision
is reached only through a merge), the diff between the two is read instead,
and the thread is listed too.

**Before a run** a maintainer sets `kind`, and sets `addressed` to false where
`reply` declines the comment ("it's intended") but a commit changed the lines
nearby for another reason. A task directory that has a `task.json` is kept as
it is on the next run; `--force` rewrites it.

**Commits.** For a remote source the commits the clone lacks are fetched from
`origin` by SHA: the reviewed revision of a squash-merged PR is reachable only
from `refs/pull/<number>/head`, which GitHub serves. A local repository is read
as it is, so fetch those refs first, for example
`git fetch origin '+refs/pull/*/head:refs/remotes/origin/pull/*'`. A thread
whose revision is still missing is listed and left out.

The command exits 2, before it reads the threads file, on a malformed source,
an unpinned remote, a local source that is not a directory or a directory that cannot be read, a pinned local path inside a repository
that is not its root (`<repo>/sub@<sha>`: give the root), or a `--cache-dir` that is not a usable directory. It also exits 2 on an input file it cannot use: a threads file that cannot be read or parsed (`Error: cannot read the threads file <path>: ...`), a `--prompt-file` that is missing, unreadable, empty or not UTF-8, and a manifest (from the tree or `--manifest-file`) that is missing, unreadable or malformed or whose path leaves the source tree. It exits 1 when the threads file holds no pull
request, when no pull request gave a task (written, or kept from before), and
on an error that is not one pull request's own: a malformed pull request, a
source it cannot open (a clone, a fetch, a revision, or a git read of the manifest that fails), or a task it cannot write. Each exit 1 prints
`✗` and the reason. A git failure while one pull request is built skips that
pull request with the reason.
`eval check` then runs the tasks, and two arms measure the guidance
(§9):

```bash
python cli.py repo compare repo-runs/replay --baseline guidance:none --metric recall_addressed
```


### 4.7 Graph tasks from a code index

`eval tasks generate --from graph` writes `dokimi:graph_enum` tasks (§4.5)
whose gold is read from a SCIP index of the source (§1.2). No LLM, no docker:
a task is as right as the index it came from.

```bash
# the index must be built at the revision the source names; that SHA is each task's base
python cli.py eval tasks generate ~/repo@<sha> --from graph --index index.scip \
    --out-dir ~/repo/.agent-eval/tasks [--references 9] [--derives 3] [--seed 7] [--dry-run]
```

Two questions:

- **references**: every file that references one function, outside the files
  that define it. On an index with enclosing ranges (scip-python) the answer is
  functions when every function the index defines has an enclosing range
  (otherwise files), `path::name` with the name as it reads inside its file
  (`Impl.run` for a method), the innermost function whose definition (signature
  or body) holds each reference; module-level code and class bodies are not a
  function. Test files count. SCIP
  does not tell a call from another use, so the question is references, not
  calls. On scip-clang a declaration (a header prototype) has no role that
  tells it from a use, so its file is gold and the prompt counts a declaration
  as a reference. C++ overloads share one qualified name the prompt cannot tell apart,
  so they are one target and the prompt says how many overloads count; on
  scip-python, which has no overloads, each symbol is its own target.
- **derives**: every class whose bases (as the reader gives them, §1.2) include
  one class, answered as `path::Class`. On scip-clang the bases are the
  reader's minimal set, and the index cannot tell a class that names the
  target next to an intermediate base from one that derives through it: every
  class that lists the target but is not in that set goes to `accepted`, so
  naming it is neither a hit nor a false positive.

**Targets.** A function or class defined in a tree file that is neither a
test nor generated; dunder methods and C++ operators are never targets. A
target with a reference (or, for derives, a subclass) outside the tree's files
or defined only in a test is dropped, since the gold would be incomplete. The
gold size must be between 5 and 40 (derives: 2 to 40 subclasses). The index
paths are mapped onto the tree as `repo inspect --index` does (§8.1). A tree
file under the index's root, of an extension the indexed files have, that the
index lacks (a test file too) holds references no gold has: a target whose
name is a word in one is dropped, and the command prints a warning with their
count, the first one and how many targets were dropped.

**Choice.** Seeded (`--seed`): about half the tasks of each kind have a name
other targets share (the prompt says how many and which one counts), since
telling one `run` from another is what a text search gets wrong. Names and
task ids are distinct. An id is `graph_<kind>_<name>_<hash>`, the hash over
the target's SCIP symbols, so another seed or revision that picks another
`run` writes another directory (as does the same function after the package
version in its symbol changes).

**Files.** `<out>/<id>/task.json` (`family: navigate`, `base`, `grader`,
`score {metric: f1, max: 1.0}`, `max_turns`, and the provenance fields
`question`, `answer_key`, `symbols`, `ambiguous_name`, `code_index {tool,
sha256}`) and `gold.json` (`answer_key`, `gold`, `exclude`: the defining files
for references, `accepted`: right answers not required, such as a class's
second defining file (a `.pyi` next to its `.py`); a person may add more;
`distinct`: the other functions (for function answers) or classes (for class
answers) of a gold file whose last name is a gold item's, so a bare name that
fits one of them names no gold item). The
manifest needs no `entry_points` when every task uses a built-in grader other
than `dokimi:hidden_tests`, which requires `entry_points.test`. A
task directory that has a `task.json` is kept and printed as `kept <id>`;
`--force` rewrites it.

**Grading.** The agent's last parseable ```` ```json ```` fence is the answer (a later fence that does not parse is skipped, as `dokimi:graph_enum` reads it); one
without the answer key as a list gives `pass: false`, `parse_error: true` and
every metric 0, a failed run. A path is cut after the agent's workspace and
loses a leading `./`; in a name `::` reads as `.` and a trailing `()` is
dropped. A name that matches no item exactly names the one gold or accepted
item of its file whose name ends with it, or that it ends with, in whole parts (`go` for
`Impl.go`, `ns.Impl` for `Impl`), when there is one and no `distinct` item
of the file fits it too; a name that agrees with several names the one sharing
the most trailing parts with it (`cli.Impl.go` names `Impl.go`, not `go`); `B.go` never names `Impl.go`. An item in an
`exclude` file is dropped, an item in `accepted` counts neither way. The score
is F1 against `gold`. A gold file with an unknown `answer_key`, an empty
`gold`, a blank `gold` entry, a `gold` entry in an `exclude` file, or an
`exclude`, `accepted` or `distinct` that is not a list of strings is a grader
error.

The command exits 2 without `--index`, with `--references 0 --derives 0`, on
an unpinned source, a `--cache-dir` that is not a usable directory, an index that does not read, or one that maps to no file
of the tree; 1 when no target gave a task, a task cannot be written, or the source cannot be resolved at the revision.

### 4.8 Authoring tasks from merged pull requests

Review replay (§4.6) measures guidance for reviewing; most guidance is read while writing code.
`eval tasks generate --from prs` writes `dokimi:hidden_tests` tasks (§4.5) from merged pull requests: the
agent gets the PR's title and description, the PR's own tests are held out of the workspace
and run at grade time, and the rest of the PR's diff is the oracle. Like replay it makes no
GitHub call and reads the history with git.

```bash
gh api graphql --paginate --slurp -F query=@authoring-prs.graphql \
    -F q='repo:intel/dokimi is:pr is:merged merged:2026-10-01..2026-10-27' > prs.json
python cli.py eval tasks generate ~/dokimi --from prs --prs prs.json --out-dir ~/dokimi/.agent-eval/tasks
```

```graphql
query($q: String!, $endCursor: String) {
  search(query: $q, type: ISSUE, first: 50, after: $endCursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        number title body url createdAt author { login __typename }
        headRefOid mergeCommit { oid }
      }
    }
  }
}
```

The file is read as replay reads its threads file (one response, the pages `--slurp` writes, or
a list), taking every object with `number` and `mergeCommit`; `body` and `createdAt` are the
fields replay's query lacks, so adding them to the §4.6 query makes one file serve both
commands. An object without `body` is skipped with that reason, since its prompt would be the
title alone; an empty `body` is a PR with no description. The files a PR changes come from git, not from the file.

**One task per pull request**, in `<out>/authoring_pr<number>/`:

- `base` is the merge base of `headRefOid` with `mergeCommit^1`, as replay takes it (§4.6),
  and the change is the diff from `base` to `headRefOid`. A PR merged by fast-forward is
  skipped. A file the guidance globs match, an overlay or a file under `eval_dir` is left out
  and listed in `left_out_files`, as in replay.
- Of the rest, a **test path** is a file whose name a test runner collects (`test_*`,
  `*_test.*`, `*_tests.*`, `*.test.*`, `*.spec.*`), a `conftest.py`, or any file under a
  directory named `test`, `tests` or `__tests__`. The test paths the PR adds or changes are
  `hidden_files`, written to `hidden/` at their repository paths; those whose name a runner
  collects are `hidden_tests`, the files `entry_points.test` runs. A test path the PR deletes is
  not hidden: the base's copy stays in the workspace.
- Every other path is the oracle: `reference/` holds each file the PR adds or changes, with its
  content and mode at `headRefOid`, and `reference_deleted` lists the ones it deletes.
  `oracle_lines` is the lines it adds and removes there (a binary file counts none).
- `task.json` has `family` (`fix` when the title starts with `fix`, `bugfix` or `hotfix`,
  else `feature`), `base`, `prompt`, `grader: dokimi:hidden_tests`, `hidden_tests`,
  `hidden_files`, and for the reader `source_pr`, `source_url`, `merge_commit`, `head_commit`,
  `patch_files` (every path the change makes outside `left_out_files`, tests included, the
  rename of a file as both its paths), `oracle_lines`, `prompt_dropped`, and when they apply
  `reference_deleted`, `left_out_files` and `public_at`. No `gate`: the default `["pass"]`
  is that every hidden test ran and passed, and `pass_share` is in `grade.json` beside it.
- `public_at` is the PR's `createdAt` as the file gives it, absent (with a note) when it is
  missing, not ISO 8601 or has no offset. `repo compare` flags these tasks by the rule it
  applies to replay tasks (§4.6, §9): a guidance file that applies to a path of `patch_files`,
  committed after `public_at`.

**The prompt** is the PR's title, its description, and a fixed instruction (implement the
change; its tests are hidden and run after the agent finishes); `--prompt-file` replaces the
instruction, not the PR's text. From the description the command removes, counting each kind
in `prompt_dropped`:

- `code_blocks`: a fenced block, as CommonMark reads it (in a block quote, a list item, an HTML block such as `<details>`, or an
  admonition or content tab body too),
  whose info string is `diff` or `patch`, that holds a diff line
  (`diff --git`, `@@ -`, `+++ `, `--- a/`), or half or more of whose lines of 4 or more
  characters are lines the PR's diff adds or removes;
- `links`: a link or URL to `/commit/`, `/commits/`, `/compare/`, a `.diff` or `.patch`, or
  `/pull/<number>` of the PR itself, and a word of 7 to 40 hex digits that starts one of the
  PR's commits (`base..headRefOid`);
- `test_lines`: a line naming a hidden test: its path, its file name without the extension
  (not a bare `test` or `tests`), or a function or class whose name starts with `test` or
  `Test` that a line the PR adds to a hidden test file defines (`def`, `async def`,
  `class`). A PR with more than 5 such lines is skipped: its description is its tests.

**Which pull requests give a task.** The build's filter is cheap: the PR adds or changes a
hidden test, changes something outside its tests, and its `oracle_lines` is at most
`--max-lines` (default 400). `eval check` (§4.3) decides the rest: the untouched base must
fail the hidden tests, the oracle must pass them, each twice, or the task is broken or flaky.
A pull request that gives no task is listed with the reason:

| Reason | When |
|---|---|
| `not merged: no mergeCommit in the input` | `mergeCommit` is null or not a full SHA |
| `no headRefOid in the input` | the same for `headRefOid` |
| `its mergeCommit <sha> is not in the source (fetch the base branch)`, `its headRefOid <sha> is not in the source (fetch refs/pull/<n>/head)` | the commit is missing |
| `merged by fast-forward: ...` | `mergeCommit` is `headRefOid` |
| `its headRefOid <sha> shares no history with the base branch` | no merge base |
| `<sha> changes nothing against its base <sha>` | an empty diff |
| `it changes only guidance files or files under eval_dir` | nothing is left after `left_out_files` |
| `it adds or changes no test file` | no `hidden_tests` |
| `it changes only test files, so there is nothing to implement` | no oracle |
| `its diff outside the tests changes <n> lines, more than --max-lines <m>` | `oracle_lines` over the limit |
| `it makes <path> a symbolic link or a submodule, which a task copies no file for` | the PR's version of a hidden or oracle file is not a regular file |
| `its description names the hidden tests on <n> lines, more than 5: the description is its tests` | `test_lines` over 5 |
| `git <command> failed: ...`, `git <command> timed out ...` | a git failure while that PR is built |

A task directory that has a `task.json` is kept as it is; `--force` rewrites it, and its
`hidden/` and `reference/` with it. For a remote source the clone fetches the `mergeCommit`
and `headRefOid` it lacks from `origin`; a local repository is read as it is, so fetch
`refs/pull/*/head` first (§4.6).

The command prints one line per pull request (`written`, `kept` or `skipped`, with the
reason or the counts) and a summary. It exits 2, before it reads the pull request file, on a
malformed source, an unpinned remote, a local source that is not a directory or a directory that cannot be read, a pinned local path inside
a repository that is not its root (`<repo>/sub@<sha>`: give the root), or a `--cache-dir` that is not a usable directory. It also exits 2 on an input file it cannot use: a pull request file that cannot be read or parsed (`Error: cannot read the pull request file <path>: ...`), a `--prompt-file` that is missing, unreadable, empty or not UTF-8, and a manifest (from the tree or `--manifest-file`) that is missing, unreadable or malformed or whose path leaves the source tree. It exits 1 when the pull request file
holds no pull request, when no pull request gave a task (written, or kept from before), and on
an error that is not one pull request's own: a malformed pull request (a `number` that is not
an integer), a source it cannot open (a clone, a fetch, a revision, or a git read of the manifest that fails), an `--out-dir` that cannot be listed (its tasks cannot be told from none, so a pull request
would be authored again), or a task it
cannot write. Each exit 1 prints `✗` and the reason. Grading a task needs the manifest's
`entry_points.test` (§2).

#### From commits: `eval tasks generate --from history`

The same tasks, from the source's own history, need no pull request file:

```bash
python cli.py eval tasks generate ~/repo@main --from history --out-dir ~/repo/.agent-eval/tasks \
    [--commits 300] [--subject REGEX] [--max-lines 400] [--prompt-file FILE] [--dry-run]
```

- The commits are the non-merge ones among the newest `--commits` (default 300) first-parent
  commits of the pinned revision (a branch, tag or SHA, resolved once), and of those, the ones
  whose subject `--subject` matches, case-insensitively. A merge, and so the commits of a branch
  merged with `--no-ff`, gives no task; the output counts the merges left out. A revert (a
  subject that starts with `revert` or `back out`), `fixup!`, `squash!` or `amend!` commit is never
  one, whatever the pattern. Leading bracketed tags such as `[backport]` and a conventional
  commit prefix are ignored when recognizing these subjects. The default pattern holds the words a fix's subject uses
  (`fix`, `bug`, `regress`, `crash`, `wrong`, `incorrect`, `broken`, `no longer`, `never`,
  `hang`, `leak`, `off-by`, `mismatch`, `silently`); `.` takes every commit.
- Each commit is a change from its first parent to itself. A root commit is skipped. The task
  is `<out>/authoring_<first 12 hex of the SHA>/`, written by the same writer, filter and
  prompt rules as above. The commit's subject is the title and the rest of its message, less
  the trailer lines that name people (`Signed-off-by:`, `Co-authored-by:`, `Reviewed-by:`, ...),
  `Change-Id:` and `(cherry picked from commit ...)`, is the description. A subject that ends with `(#<n>)` (a squash merge) loses that suffix, and `n`
  becomes `source_pr`, so a link to `/pull/<n>` is dropped. A commit with no such suffix
  drops no pull request link. One change is one task: a commit whose `(#<n>)` already has a
  task in `--out-dir` (`authoring_pr<n>` from `--from prs`) is `kept` as that task, and
  `--from prs` keeps PR `n` as the `authoring_<sha12>` whose `source_pr` is `n`; `--force` rewrites
  neither. Two commits with one `(#<n>)` give one task, the newest's, and `--dry-run` says so.
- `task.json` has `source_commit` in place of `source_url`, `merge_commit` and `head_commit`.
  `family` is also `fix` when the title matches the default `--subject` pattern, whatever `--subject`
  is (`Crash on neg` is a `fix`).
  `public_at` is the commit’s author date (`%aI`) for commits without a PR suffix. It is omitted for
  squash merges because Git does not record the PR’s opening date.
  A pull request was public from when it was opened, which git does not know.
- `--from history` reads `--commits`, `--subject`, `--max-lines`, `--manifest`, `--manifest-file`,
  `--prompt-file` and `--dry-run`. Any other source flag given here (`--index`, `--prs`, `--threads`, ...),
  even at its default value, is a usage error (2), `<flag> is for --from <sources>`, and so are
  `--commits` and `--subject` with another source. So is a `--subject` that is empty or does not compile, an
  unpinned source, and the source, prompt file and manifest errors `--from prs` exits 2 on.
- It prints how many of the non-merge commits it read the pattern matched, one line per commit
  (`written`, `would write` with `--dry-run`, `kept` or `skipped` with the reason), and a
  summary. It exits 1 when no commit gave a task (written, or kept from before), on a git
  failure, on a shallow clone (`history generation needs a full clone; run git fetch --unshallow`), and on the errors `--from prs` exits 1 on (a source it cannot open, a task it cannot write),
  each with `✗` and the reason.

On dokimi's own history (the newest 60 first-parent commits), 22 subjects match and 15 tasks are
written. 7 are skipped: 6 over `--max-lines`, 1 with no test file. The two PRs that both sources
cover (#393, #405) give the same hidden tests and `oracle_lines`; into one `--out-dir`, whichever
runs second keeps the first one's task.

### 4.9 `run_context.v1` (written by `repo run` to `{run_dir}/run_context.json`)

Beside `events.jsonl`, one record per cell: what the agent CLI printed about the run it made.
Every field comes from the CLI's own start-up record (`system/init`, or Copilot's `session.start`),
its closing record (`result`, `turn.completed`, `turn.failed`), or the command line dokimi started
it with. A field the CLI did not print is `null`; nothing is taken from a default, so a sparse
trace gives nulls. The schema is `dokimi/schemas/run_context.v1.json`.

```json
{"schema_version": "run_context.v1", "harness": "claude-code", "harness_version": "2.1.400",
 "model_requested": "m-1", "model_served": {"init": "claude-sonnet-x", "usage": ["claude-sonnet-x"]},
 "effort": "high", "thinking": null, "credential_kind": "ANTHROPIC_API_KEY",
 "permission_mode": {"mode": "bypassPermissions", "sandbox": null, "approval": null},
 "tools": {"allowed": ["Read", "Bash"], "disallowed": ["WebFetch", "WebSearch"]},
 "extensions": {"plugins": [], "skills": null, "mcp_servers": ["docs"], "agents": null, "output_style": "default"},
 "outcome": {"stop_reason": "end_turn", "terminal_reason": "completed", "num_turns": 3,
             "permission_denials": 0, "safety_stops": 0},
 "config_sha256": {"settings.json": "<64 hex>"}}
```

- `harness` is the profile's name (`claude-code`, `codex`, `copilot`), which dokimi started; the CLI does not print it.
  `harness_version` is the CLI's own version (`claude_code_version`), else the version dokimi probed (`version_cmd`).
- `model_requested` is the model the evaluator asked for (`repo run --model`), whether or not the profile passes it to the CLI. `model_served.init` is the model the start-up record names;
  `model_served.usage` lists the keys of the closing record's `modelUsage`, which include helper models.
  Codex prints no model, so both are null there.
- `effort` is the start-up record's `per_turn_effort_active`, else `--effort`, else Codex's `-c model_reasoning_effort=`.
  `thinking` is the `--thinking` value.
- `permission_mode` and `tools` are what the CLI printed, else the flags dokimi passed. For Codex the sandbox
  and approval values stand in for tool lists, which are null there.
- `extensions` lists names only (plugins, skills, MCP servers, agents) and the output style.
- `outcome.permission_denials` is the number of refused tool calls. `outcome.safety_stops` is the number of
  main-thread replies whose `stop_reason` was `refusal`; it is null when no reply carried a stop reason. A reply split over several records (one `message.id`) counts once, by its last `stop_reason`.
- `config_sha256` holds the SHA-256 of each config file dokimi wrote for the run, and of each workspace file the
  profile's `args_if_present` named, taken before the agent starts. Keys are file names, never paths, with any character
  outside `A-Za-z0-9._-` written as `_`: a nested
  workspace file is keyed by its base name, or by `workspace.` and its dotted path when that name is already a key.
  Contents are never recorded. A link, or a file under a linked directory, is not read, and a file that cannot be read is left out.

A record that cannot be written is a note in the cell's `trace_errors`, not a failed cell.

## 5. Aligning oneDAL `dev/agent_evals` (uxlfoundation/oneDAL#3818)

oneDAL drops its standalone mode: the generic parts of its harness move into
dokimi (#41), and `dev/agent_evals` keeps only its tasks, its image and the
graders that know oneDAL. These changes make that content runnable by the
framework.

| Today | Change |
|---|---|
| guidance globs in `config.py` | move to `repo-eval.yaml` `guidance.globs` |
| `task.json` keys | already match the core keys. Add `gate: ["strict_pass"]` to fix tasks, so a hidden-test pass that breaks a regression suite is not counted as success. Add `score: {metric: recall, max: 1.0}` to review tasks with seeds or threads, not to clean-diff controls (§4.5) |
| `base` is a 8–12 character SHA | expand to the full 40-character SHA (keep a trailing `^`) |
| entry points call `dev/agent_evals/run.py` | call `{eval_dir}/run.py`; the graders must not assume they sit inside the workspace (§1.1) |
| `prep()` in `common.py` | goes: the framework prepares every workspace (§3) |
| arms `none` / `main-raw` | become `guidance:none` / `guidance:raw`. `guidance:bridge` is framework-only (§3); oneDAL keeps no bridge arm |
| graders read history from `ONEDAL_EVAL_SRC` | read `{source_dir}`, the only full-history source; the variable goes |
| `contract.py` derives the base when `meta.json` has none | diff from `meta.json` `start_sha`, and read `base_sha` / `base_rev` for the upstream commit (§4); nothing derives it |
| `build_make_gnu` pip-installs MKL and TBB | install them in the image, or give the task `egress: [pypi.org, files.pythonhosted.org]` |
| Bazel install base in the container's `HOME` | put it on a declared cache (`bin/bazel --output_user_root`) |
| `static_check.py --out` writes `files` / `counts` / `claims` | add `"schema": "repo_static.v1"`; the claim fields already fit §4.4 |
| `run.py grade <run_dir>` writes a flat dict | `run.py grade --contract` reads the §4 inputs and writes `repo_grade.v1` (scalar fields under `metrics`, lists and objects under `details`); it stays for the graders that are not built in: `build.py` and `make.py`, which know oneDAL, and the fix and mutation graders until `dokimi:hidden_tests` and `dokimi:mutation` exist (#41) |
| `graders/review.py` and `replay.py` (task `grader` `review`, `review_replay`) | review tasks name `dokimi:review_seeds` or `dokimi:review_replay` (§4.5) and keep `manifest.json`, `oracle.json` or `gold.json`; both files go. The built-in graders give the same metrics for the same answers |
| graders read Claude stream-json via `traces.py` | read `events.jsonl` instead; `traces.py` becomes the Claude Code → events converter, which moves to the framework's harness profile |
| oracle logic spread across `run.py check` | expose it as the `oracle` entry point; review tasks need none (§4.5) |
| `bin/bazel` wrapper, shared caches, `MKLROOT` removal | expressed in the Dockerfile and `image.caches` / `image.env` |
| clean-ancestor guard, no-background hook, per-run config dir | done by the framework for every harness |
| fix and feature tasks have no review-level grading | add `rubric.json` per task ([mergeability](repo-evaluation-mergeability.md) §2), starting from the tasks mined from reviewed PRs; maintainers approve each rubric |
| `static_check.py` | exposed as the `static` entry point. Its generic parts (links, paths, identifiers, fences) are framework L0 checks (§8); oneDAL rules such as the `//...` policy stay in oneDAL, and `repo scan --static` merges them |

## 6. Harness profiles

A harness is described by a `harness_profile.v1` file. Built-in profiles live
in `dokimi/repos/profiles/`; `--harness` also takes a path. The model
is passed through as an opaque string.

```yaml
schema: harness_profile.v1
name: claude-code
bin: claude                          # --bin overrides it, for example to pin a CLI version
version_cmd: ["{bin}", "--version"]
invoke: ["{bin}", "-p", "{prompt}", "--model", "{model}", "--output-format", "stream-json",
         "--verbose", "--max-turns", "{max_turns}", "--max-budget-usd", "{budget}",
         "--no-session-persistence", "--strict-mcp-config",
         "--permission-mode", "bypassPermissions", "{tools}"]
tools:                               # what the "{tools}" element expands to
  none: ["--tools", ""]
  read: ["--tools", "Read"]
  bash: ["--tools", "Bash"]          # optional: repo reach --scenarios bash (§7)
  all:  ["--disallowedTools", "WebFetch", "WebSearch"]
delegation:                          # --delegation none: these replace the tool mode's arguments
  none:
    none: ["--tools", ""]            # list every tool mode a run may use, even if unchanged
    read: ["--tools", "Read"]
    all: ["--disallowedTools", "WebFetch", "WebSearch", "Agent", "Task", "Workflow"]
config_dir_env: CLAUDE_CONFIG_DIR    # a fresh directory per run
env_allow: [PATH, HOME, AWS_REGION, AWS_BEARER_TOKEN_BEDROCK, ANTHROPIC_API_KEY,
            CLAUDE_CODE_USE_BEDROCK, https_proxy, no_proxy, ...]
env_set: {CLAUDE_CODE_DISABLE_BACKGROUND_TASKS: "1", DISABLE_AUTOUPDATER: "1"}
egress: ["bedrock-runtime.*.amazonaws.com", "api.anthropic.com"]   # bundled provider entries resolved to exact hosts
endpoint_env: ANTHROPIC_BASE_URL     # used by payload capture, if set
trace: claude-stream-json            # converter to events.jsonl; or: codex-json, copilot-json, text
guidance:                            # DECLARED; verified by the reach probe, never trusted
  names: [CLAUDE.md, CLAUDE.local.md, AGENTS.md]
  resolution: ancestors-of-cwd + lazy-on-subtree-access
  imports: "@path"
  shadow_file: CLAUDE.local.md       # written by `repo reach --scenarios shadow` (§7)
  claude_displaces_agents: true      # repo budget: a root CLAUDE* turns off every AGENTS.md, a nested one its own directory's
bridge: {for: AGENTS.md, write: CLAUDE.md, content: "@AGENTS.md"}
overlay: claude                      # the AGENTS.claude.md the guidance:overlay arm keeps (agentsmd/agents.md#185)
args_if_present:                     # argv added after the "{tools}" element when the workspace file exists and the tool mode is `all`
  .mcp.json: ["--mcp-config", ".mcp.json"]
```

- `invoke` and `version_cmd` are argv lists. Each element becomes exactly one
  argument after substitution, and nothing passes through a shell.
- The placeholders are `{bin}`, `{prompt}`, `{model}`, `{max_turns}` and
  `{budget}`; `version_cmd` takes only `{bin}`. A substituted value is never
  substituted again. `invoke` holds the element `"{tools}"` exactly once.
- The child gets only the `env_allow` names, then `env_set`, then
  `config_dir_env`. User settings, memory and unrelated credentials stay out.
  In a container the host's `PATH`, `HOME` and loader path (`LD_LIBRARY_PATH`,
  `DYLD_LIBRARY_PATH`) are dropped: the image's `PATH` and the per-run `HOME` apply.
- Optional `prompt_suffix` is appended to every task prompt, and optional
  `config_files` (name → content) are written into the per-run config
  directory, with `{config_dir}` and `{support_dir}` (the framework's helper
  scripts) as the agent's container sees them. The built-in `claude-code`
  profile uses them for a hook that refuses backgrounded shell commands.
  The profile is refused when it loads (exit 2 in `repo reach` and `repo budget`;
  `repo run` ends it with `✗` and exit 1)
  if a `config_files` name is `.` or `..`, a value uses another placeholder, or
  a value holds a lone surrogate (a `"\ud800"` escape), which no file can hold.
  A value that uses `{config_dir}` is refused when the run writes it: if the
  `--work-dir` of `repo reach` or `repo skill-reach` has a name that is not
  UTF-8, the file would hold a lone surrogate, so the command exits 2 naming the
  config file, the placeholder and the directory, after the version command and
  before the sign-in call and any scenario. `--dry-run` of either command
  refuses the same work dir with the same message and exit 2, before any
  harness call. Pass a `--work-dir` whose name is valid UTF-8; a profile with
  no placeholder in `config_files` (every built-in one) takes any name.
- Optional `delegation.none` maps a tool mode to the arguments `repo run
  --delegation none` uses instead, so the agent cannot start a subagent. It
  is an allow-list: list every tool mode the run may use (for `none` and
  `read` the arguments are the native ones); a tool mode it leaves out is
  refused. A profile without `delegation.none` refuses `--delegation none`
  before anything runs. The default, `--delegation native`, runs the tool mode
  as written: under `all`, Claude Code may start subagents.
  `--delegation none` limits the tools the agent is given, not the skills it
  loads: a skill whose frontmatter says `context: fork` can still start a
  subagent under `none`. Do not read a `none` cell as subagent-free when the
  run's skills include one (tracked in intel/dokimi, "repo run: block
  fork-context skills under --delegation none").
- `args_if_present` checks that the file exists, not that the harness accepts
  it. The built-in `claude-code` profile passes `.mcp.json` as `--mcp-config`
  in the `all` tool mode, and the CLI exits 1 before its first turn on a file
  that is not valid MCP configuration (`{` for one). So a `.mcp.json` that is
  not a JSON object, or whose `mcpServers` is not an object, is caught up
  front: `eval check --schema-only` warns about the one at each task base (at
  the eval tree when the source has no git history) and still succeeds, `repo run --tools all`
  exits 2 before any cell (a config the CLI rejects is a usage error; the cell is not run, so it is not rerun), and a cell whose arm wrote
  such a file (a `patch:` arm) is a cell error, not a graded run. The check
  reads the task base, so a `patch:` arm that repairs the file does not help.
  Fix or remove the file in the task base; `--tools read` or `none` do not
  pass it, so `repo run` does not check it there.

- `trace` names the converter of the harness's stdout to `events.jsonl`:
  `claude-stream-json`, `codex-json` (`codex exec --json`), `copilot-json`
  (`copilot -p --output-format json`) or `text` (stdout is the answer, no
  events). Codex has no read tool, so its `read` events come from shell
  commands that only print files (`cat`, `head`, `tail`, `sed -n`, `nl`);
  Copilot's shell commands and Claude Code's Bash calls give them too.
  Neither Codex nor Copilot reports a cost: `cost_usd` is `null` and a batch
  budget counts each cell's cap. A `total_cost_usd` that Claude Code reports as
  anything but a finite number of 0 or more (`NaN`, an infinity, a negative
  number, a string) is unknown too: `cost_usd` is `null`, `trace_errors` names
  the value, and the batch budget counts the cell's cap.
- `bin_companions` names files the executable starts from its own directory.
  `repo run` mounts the executable alone at `/eval/harness/<name>`, so each
  companion is mounted read-only beside it, from the directory of the file
  `--bin` resolves to (a symlink is followed); a missing one
  stops the run before any agent starts. Codex 0.160 needs
  `codex-code-mode-host`: every tool call goes through it.
- `repo reach` writes `config_files` into each scenario's config directory as
  `repo run` does, with `{config_dir}` and `{support_dir}` as host paths.
- Optional `guidance.shadow_file` names a file the harness loads by convention
  that, put in a directory, should turn the other guidance there off: a file
  name or a path relative to the directory. `repo reach --scenarios shadow`
  writes it to measure that (§7); a profile without it refuses that kind
  (exit 2). Only the built-in `claude-code` profile sets it, to
  `CLAUDE.local.md`.
- `native_prompt: true` marks a harness that runs its own built-in prompt, such
  as a native review mode. `invoke` then passes no `{prompt}` (and there is no
  `prompt_suffix`), the agent never sees the task prompt, and `repo reach`
  refuses the profile. Use such a profile only on tasks whose grader reads what
  it answers, which `answer_format` provides.
- `answer_format` converts the final answer before grading. `codex-review`
  keeps Codex's review text and appends a ```` ```json ```` block of findings
  `{file, line, end_line, severity, priority, rule, message}` parsed from its
  `- [P1] title — path:12-14` lines (a failed run, an empty answer, an answer
  with no finding and no clean-verdict sentence, or a `[Pn]`
  header that does not parse gets no block, so no block means no review, not a clean one; a priority outside P0–P3 gets `severity` null): `file` relative to the workspace,
  `severity` `blocker` (P0), `major` (P1) or `minor` (P2, P3), `rule` the title
  and `message` the body. The final message decides when it holds a finding or
  a clean-verdict sentence (`No issues found.`): an earlier draft it revises or
  takes back is not graded. A final message with neither (`Review finished.`)
  points back at the review, so the findings of every message are read, each
  once as its last version.

Built-in profiles besides `claude-code`:

| profile | runs | trace | notes |
|---|---|---|---|
| `codex` | `codex exec --json … -- {prompt}` | `codex-json` | `CODEX_HOME` is the per-run config dir; no turn or spend flag, the timeout bounds a run; `none`/`read` get Codex's read-only sandbox, which needs unprivileged user namespaces |
| `codex-review` | `codex exec review --commit HEAD --json` | `codex-json` | `native_prompt`, `answer_format: codex-review`; review tasks only (the change under review is HEAD) |
| `copilot` | `copilot --prompt={prompt} --output-format json --allow-all-tools …` | `copilot-json` | `COPILOT_HOME` per run; a GitHub token as `COPILOT_GITHUB_TOKEN` (`GH_TOKEN` and `GITHUB_TOKEN` are not forwarded: Copilot leaves them readable by the agent's commands), or BYOK through the `COPILOT_PROVIDER_*` variables; `none` names a tool that does not exist, because an empty `--available-tools` leaves every tool on |
| `copilot-review` | as `copilot`, with the prompt `/review {prompt}` | `copilot-json` | a prompt variant of `copilot`, not Copilot's review agent: under `-p`, `/review` reaches the model as plain text, with the same system prompt and tools; the task prompt still asks for its answer format |

npm installs `codex` and `copilot` as Node launchers. A run mounts one file as
the harness, so `--bin` names the native binary the launcher starts
(`@openai/codex-<platform>/vendor/<triple>/bin/codex`,
`@github/copilot-<platform>/copilot`). To route a CLI to another endpoint,
copy its profile: for Copilot, set the `COPILOT_PROVIDER_*` variables (and
`COPILOT_OFFLINE=true` to skip GitHub sign-in); for Codex, add a `config.toml`
under `config_files` that defines a `model_providers` entry with the endpoint's
`base_url`, `wire_api = "responses"` and `env_key = "CODEX_API_KEY"` (the variable that
holds its key; without it Codex sends no `Authorization` header) and selects it with `model_provider`.
Add the endpoint's host to `egress` in both cases. The hosted pull-request
reviewers (Copilot code review, `@codex review`, CodeRabbit) are not CLIs and
have no profile.

Profiles for other harnesses (Gemini CLI, Cursor agent, Aider, OpenCode,
in-house agents) follow the same shape. Their `guidance`
blocks start as the vendor's documented behaviour and are corrected by the
reach probe. Loading changes between versions of one harness, so
reach results are keyed by version.

## 7. Reach probe (`guidance_reach.v1`)

Protocol:

1. Build a skeleton workspace in a temporary directory: the guidance files at
   their repository paths, one probe file per guidance directory, and a
   one-commit git repository.
    - Guidance files are those matching `guidance.globs`, plus every file named
      like the profile's `guidance.names`, outside `eval_dir`.
    - Loading depends on paths and names, not on the rest of the tree. A
      skeleton also keeps a blob-less clone from fetching every blob.
    - The probe refuses to run if any ancestor of the workspace holds a
      guidance file: a name some harness loads by convention, one of the
      profile's `guidance.names`, or, when a shadow scenario is planned, its
      `guidance.shadow_file`, the path as given (`.claude/CLAUDE.local.md`
      looks for that path in each ancestor, not for `CLAUDE.local.md`).
    - It also refuses a tree path with a `\`, a `:`, or a `.`, `..` or `.git`
      component, which would be written outside the workspace or into its git
      directory.
    - A symlink is one file, as in a checkout. With `CLAUDE.md -> AGENTS.md`,
      `AGENTS.md` is seeded once and `CLAUDE.md` is recreated as a link to it,
      so a harness that loads `CLAUDE.md` loads `AGENTS.md`'s tokens. Where the
      OS refuses a symlink (Windows without Developer Mode), the link is written
      as a copy of the seeded file, and `alias_kind: copy` says so: a harness
      that skips symlinks would then still show the file loaded.
    - A link that escapes the tree, dangles, loops or names a directory is not
      seeded. It is listed in `unresolved` with the reason. When every guidance
      file is such a link, nothing is left to probe: `repo reach` stops with
      exit 1 before any scenario, and `--dry-run` stops the same way.
2. Seed the workspace. Each guidance file gets a head token, placed after any
   YAML front matter, and a tail token. A token is `RC` plus the first 6 hex
   digits of sha256(salt, path, position).
3. Run each scenario once per (harness, version, model), with a cheap model.
   Each run gets a fresh config directory. The harness runs on the host, not
   in the agent container (§2), so the profile's `egress` list is not enforced.
   `--carry-login` (also on `repo skill-reach` and `repo run`, whose cells drop
   the copied file once the agent exits) lets that fresh directory use
   the operator's sign-in and nothing else of theirs: for Codex it copies only
   `auth.json` (from `$CODEX_HOME`, else `~/.codex`) into the run's CODEX_HOME;
   for Claude Code it forwards `CLAUDE_CODE_OAUTH_TOKEN`. A missing login is a
   usage error. `harness.isolation` records `login: isolated` (the default) or
   `login: carried` with the note "login carried, settings not".
    - `cwd=.`: started at the repository root, tools off.
    - `cwd=<dir>`: started in each guidance directory, tools off.
    - `read=<dir>`: started at the root, read tool on. The agent is told to
      read `<dir>/REACH_PROBE.txt`, then list tokens.
    - `bash=<dir>`: started at the root, the profile's `bash` tool mode (Claude
      Code: the Bash tool alone). The agent is told to run
      `cat <dir>/REACH_PROBE.txt` (the path shell-quoted, `./` before a leading
      `-`), then list tokens: it shows whether a shell
      read of a file in `<dir>` loads that directory's guidance. Only with `--scenarios bash`
      (the default is `root,cwd,read`); a profile without a `bash` tool mode
      (Codex and Copilot, whose shell commands are already their reads) is a
      usage error (exit 2) naming the profile. The shell runs on the host with
      the harness's credentials, so the mode must refuse every other command:
      Claude Code's gets the one `cat` in `DOKIMI_REACH_COMMAND`, and a
      PreToolUse hook blocks any other call (and every call if the hook fails).
    - `shadow=.` and `shadow=<dir>`, only with `--scenarios shadow` (the
      default is `root,cwd,read`): the profile's `guidance.shadow_file` (§6)
      is written into the workspace for that one scenario, seeded with its own
      head and tail tokens, so a tree that holds none still shows what it
      turns off. `shadow=.` writes it at the root and runs as `cwd=.`;
      `shadow=<dir>` writes it in each guidance directory that holds a file
      not named `CLAUDE*` (an `AGENTS.md`-class file) and runs as
      `read=<dir>`. A directory where the tree already has a file or a
      directory (an empty one included) at that path, or a file where the
      path needs a directory, gets no shadow scenario. The tree's files are
      compared ignoring case, as they would collide in the workspace on a
      case-insensitive disk; an empty directory is found by the disk's own
      lookup. A shadow path that would replace or go under a file of the
      probe's own (a `REACH_PROBE.txt`, a seeded file or a link) stops the
      run with an error once the workspace is built, before any scenario
      runs and before anything is written. The file is not
      committed, and it is removed when its scenario ends, after an error or
      a timeout too, with the directories it needed that the workspace
      lacked, so no other scenario sees it.
    - A scenario that runs past `--timeout` is an `error`; its raw stdout up
      to the kill is kept in the trace. Its harness is killed with its process
      group (POSIX) or job object (Windows), and so is anything left in that
      group when the harness exits on its own. The group is also killed when
      the `dokimi` CLI gets SIGTERM or SIGHUP (from `timeout(1)`, a CI
      cancel or a closed terminal); the CLI then exits with that signal. Not
      contained: the group of a CLI killed with SIGKILL, of a library caller
      that did not call `process.install_signal_handlers()`, and a process
      that leaves the group, such as one that calls `setsid()` or daemonizes.
      These can outlive the run with the harness's environment, credentials
      included.
4. Ask for every token in the instructions or context, including context
   attached to a tool result. Parse the reported tokens from the answer, and
   the reads from `events.jsonl`.

`--dry-run` prints the probed files and the argv of every planned scenario,
and calls no harness. It makes each check a run makes before its first
harness call (the harness's version command), so it refuses what a run would
refuse, with the same message and exit code: a selection that leaves no
scenario, a receipt that would replace the probe, and the checks of steps 1
and 2. For those it builds the workspace, in `--work-dir` when given, and
removes it, `--keep` or not. It also refuses a `--work-dir` whose name the
profile's `config_files` cannot hold (see the `config_files` item of the
harness profile's field list, which says a value using `{config_dir}` is
refused when the run writes it), which a run refuses after its version
command. A `--work-dir` that is missing, not a directory or not writable, and
a write the workspace refuses (a full disk), stop a dry run and a run alike
with a `✗` line naming the directory and exit 1.

Output: `<out>/reach.json` and `<out>/traces/` (raw stdout and `events.jsonl`
per scenario). A `traces/` that cannot be listed stops the run before the first
scenario with a `✗ cannot list <out>/traces: ...` line and exit 1.

- `findings` in `reach.json`, printed under the matrix as `Findings`: each
  probed file set against the profile's declared loading rules (the start-up
  rules of `repo budget`: displacement, ancestors, lazy loading, imports).
  `as_declared` is loaded where the rules expect it, or not loaded where they
  turn it off; `missing` is expected and not loaded; `unexpected` is loaded
  where the rules turn it off or do not expect it (a nested file loaded outside
  its subtree). Each names the scenarios and budget's `when`. A known pattern
  carries a `hint`: an `AGENTS.md` turned off by a `CLAUDE.md` that mentions it
  without importing it gets "add `@AGENTS.md`", for a profile that declares an
  import syntax only. Cells with no expected state (a profile without Claude
  Code's rules, a link, an import), classes other than `loaded` and
  `not_loaded`, and `not_loaded` cells of a scenario that answered in prose are
  no finding.

- One record is written per (file, scenario):

    ```json
    {"file": "sub/AGENTS.md", "scenario": "cwd=.", "harness": "claude-code",
     "harness_version": "2.1.286", "model": "claude-haiku-4-5",
     "head": false, "tail": false, "read_by_tool": false, "class": "not_loaded"}
    ```

- `file` is the link target. Links to it are listed once, as `aliases` of
  its entry in `files`; they share its tokens and its records.
- `class` is one of:
    - `loaded`: both tokens reported;
    - `truncated`: one token reported;
    - `fetched`: reported only after the agent read the file with a tool (a
      read that was denied or failed is none; a `..` after a link in the read
      path is followed as in `guidance_read`, by the links of the probe
      workspace, a `CLAUDE.md` link among them). For the
      Claude Code (its Bash tool), Codex and Copilot profiles a shell read counts
      only as a bare `cat`, `head`, `tail`, `nl` or `sed -n`, after the `time`
      keyword too (`time -p cat AGENTS.md`, `time -- cat AGENTS.md`; the
      keyword takes one `-p`, then `--`, so `time -x cat AGENTS.md` runs `-x`
      and is none), or /usr/bin/time with no option
      (`X=1 time cat AGENTS.md`, `\time cat AGENTS.md`: it passes the command's
      stdout through), or `command` (`command cat AGENTS.md`; not past `env`,
      which runs a program: `env command cat AGENTS.md` runs no `cat`, and
      `env command cd sub` moves nothing); a call of a
      shell function the agent defined with a printer's name (`cat() { echo
      hi; }; cat AGENTS.md`, `\cat` too, or a body in parentheses: `cat() (
      echo hi )`, `function cat ( echo hi )`; bash runs the function) is no read,
      unlike `command cat`, `env cat` or `/bin/cat`, and so is a printer after
      a function named `command`, `env`, `builtin` or `time` (not the keyword:
      `command() { echo hi; }; command cat AGENTS.md`); a command that is one
      such read naming one file, alone, in a brace group (`{ cat AGENTS.md; }`)
      or after `cd` commands (`cd sub && cat AGENTS.md`; `time cd`, `command cd`, `builtin cd`, `X=1 cd`, `"cd"` too, not
      `env cd`) or a virtualenv's activate, and exits non-zero is not a read (the exit code of
      `cat a missing` does not say which file failed, so both stay reads, as
      the known one does when the other is at a directory not known). A read
      piped only into `head` or `tail` stages that a search may be piped into,
      or into a bare `cat` (`cat AGENTS.md | head -80`), counts as `guidance_read`
      says; a read through any other pipe, `grep` or `rg`, a glob operand
      (`cat */AGENTS.md`), or one negated (`! cat AGENTS.md`, whose exit
      says nothing of the file), is not seen, nor, under Claude Code, a relative
      read after an earlier Bash call of any agent (the parent's or a
      subagent's, which may share its shell) ran a `cd`, `pushd`, `popd`,
      `eval`, `source` or `.`, or called a shell function the same call
      defined whose body
      names one of these, or that has the name of one
      (`cd() { ...; }`), in its own shell (not in a
      subshell, pipeline or background job, and not refused), so such a file
      can be classed `loaded`. `source` or `.` of a virtualenv's activate script
      alone (`source .venv/bin/activate`, `. "/opt/venv/bin/activate"`: one
      operand ending in `bin/activate`, no more arguments, a redirection
      such as `> /dev/null` aside) is assumed to move
      no shell: the scripts venv, virtualenv and uv write set variables and
      `PATH` and run no `cd`. Any other `source` (`source env.sh`, a computed
      `source $V/bin/activate`, `bin/activate.fish`) may;
    - `held`: not reported, and an `@` import from outside the scenario's
      working directory that the harness holds until a one-time per-project
      approval (Claude Code's external imports). Only for a profile that
      declares `external_import_approval`, and only when the run did not give
      the approval: a `not_loaded` cell becomes `held` when a file that loaded
      in that scenario (or a held file) imports it and the file lies outside
      the cwd (a held file's own imports are held wherever they lie, but only
      along the route that crossed the gate). Imports are followed as `repo
      budget` follows them: only for a profile with an import syntax
      (`guidance.imports`), each `@path` relative to the path the importing
      file was read at (a link's own folder for a link), no more than
      `guidance.import_max_depth` hops from a guidance file loaded in the cwd,
      its ancestors or the read path, and only through `loaded` or `truncated`
      files: a `fetched` file was read with a tool, which follows no import.
      Held is decided per rep, before the `--reps` vote.
      A profile with the gate needs `config_dir_env` (the approval is written
      into the per-run config dir), and the approval file may not lie under a
      `config_files` name nor be the login file `--carry-login` copies (in any
      letter case); a `config_files` entry at the approval file must be a JSON
      object. A probed file that imports a path outside the repository
      (absolute, `~` or escaping) refuses the flag, dry run included: approved,
      the harness would read that host file.
      `--approve-external-imports` writes the profile's per-project flags into
      each scenario's config directory for the workspace and the cwd (merged
      into that file when a profile config file has the same name), so both
      states can be measured; `external_imports_approved` records which. A
      receipt reads a held cell `unknown`, with an `unknowns` line naming it;
    - `not_loaded`;
    - `error`: the scenario produced no usable answer: no answer, a non-zero
      exit, or an error result.
- With `--reps N` (N > 1) each scenario runs N times, each with its own
  config directory and traces (`NN-<id>-rK.*`). A record's `class` is the
  majority of its reps; `reps` lists each rep's class and `agreement` the share
  of usable reps that gave the voted class. An errored rep does not vote (all
  errored: `error`); a tie goes to the class seen first. The scenario row sums
  the cost, keeps every rep's row under `reps`, and errs only when every rep
  did; its `prose` and shadow vote come from the `--reps` runs only, not from
  `--confirm-surprises` runs. `--from` refuses a scenario `reps` that is not a
  list of rows. The payload carries `reps`, and the matrix prints a `split:` line for
  each cell whose reps disagreed and an `error in <id> rep K/N` line for each
  errored rep of a scenario that still had a usable one. `--dry-run` prints
  `reps` and `calls` (planned runs times reps), and with `--confirm-surprises`
  `max_calls`.
- With `--confirm-surprises` (profiles whose `guidance.resolution` starts from
  the cwd's ancestors: claude-code, codex) a cell that contradicts the
  declared rules is a surprise: a `truncated` cell (unless the files loaded or
  truncated in that scenario, tool reads aside, together exceed the profile's
  `guidance.max_bytes`, Codex's 32 KiB for the joined chain), or a `loaded`
  file with a path named like the harness's guidance (the file or one of its
  links; a file with no such path is not judged) none of which lies in the cwd, an
  ancestor of it or on the path to the file the scenario read (a `CLAUDE.md`
  in a `.claude` folder counts as its parent folder's), and that the harness
  did not reach as an import in that scenario, by the walk `held` uses from
  a guidance file loaded there, in a rep where the file itself loaded (no
  import counts for a profile without an import syntax).
  Each scenario holding one runs 2 more times; only its surprising cells are
  voted again over every rep and marked `confirmed`, the others keep their
  first vote. The payload carries `confirm_surprises: 2`. `--max-usd-per-cell`
  caps each harness call for a profile that passes `{budget}` (claude-code;
  codex and copilot take no cap, and the run's first line says so), so a
  confirmed scenario may cost `--reps` + 2 times it; the first line counts
  those calls. A confirmed `not_loaded` cell of a scenario whose confirmation
  run answered in prose is no finding, and the matrix warns of it. `run_reach` makes the option
  checks the CLI makes, before it builds the workspace.

- A model can miscopy a token (`RC FD1CA3`, `RC3E71A` for `RCB3E71A`, leading
  characters dropped). A miscopy that is one edit from exactly one unreported
  token of the run (a space, a dropped, a wrong or two swapped characters), or
  is its last four or more characters, counts as that token; one that fits two
  tokens, or none, does not. The record gets `misread` (what the answer said)
  and the scenario `recovered`. Measured on Haiku 5.5: every `truncated` cell on
  seven repositories (21) was a miscopy.
- Each scenario also records:
    - `unknown`: tokens the model reported that were never seeded, not counting
      one that was recovered as a miscopy of a seeded token;
    - `prose`: words besides tokens. A lead-in line of at most 12 words ending
      in `:` before the tokens (the first non-empty line, when a later line holds
      a token) is not counted. A high count usually means an explanation or a
      refusal, so read that trace before trusting its `not_loaded` cells.
    - `shadow`, on a shadow scenario only: the shadow file's `path`, its two
      `tokens`, and `head`, `tail`, `read_by_tool` and `class` as in a record.
      It is not a tree file, so it has no `files` entry, no records and no
      matrix row; the matrix prints one line per shadow scenario with its
      class.
- Overlays (`overlays` in `guidance_reach.v1`, the design note of §3): every
  `AGENTS.<name>.md` is probed, even where the globs miss it, so a foreign overlay
  is tested rather than assumed absent. The expectation is that foreign overlays are
  `not_loaded`. `cross_loaded` lists each foreign overlay some scenario reported
  as `loaded`, `truncated` or `fetched`; the text report prints it as a `finding:`
  line. `own_loaded` lists the harness's own overlays that loaded in some scenario;
  when none did, the text report says so, but only if some own-overlay scenario
  read as `not_loaded` and every own-overlay scenario gave a usable answer (none
  errored, none was a refusal); otherwise it says loading could not be
  determined. `own` is the profile's `overlay`.
  `ambiguous` lists the names of a load that could have been read under another
  name: a file with aliases when any harness-native guidance file is present in
  the probe (it could import the target), or when the alias group holds two
  overlay names. Those loads are neither own nor cross loads. The rule does not
  depend on the profile's `guidance.imports`: codex and copilot (`imports: null`)
  have it too, so with their `AGENTS.md` in the probe every overlay link is
  ambiguous and never a `finding:`. The text
  report prints no own-overlay note for them, and a foreign target with an own
  alias is listed there too, not reported as a cross load.
- If payload capture is available, a `payload` field records whether each
  token was in the request bytes. This settles cells where the model
  under-reports, which is how a small model produces false `truncated` cells.

### 7.1 Effective-instructions receipt (`effective_instructions.v1`)

`repo reach --format receipt` prints, and writes to `effective_instructions.json`
in `--out-dir`, a receipt in the shape of `effective-instructions/v0`
(agentsmd/agents.md#213). It is built from the reach payload and from the
start-up chain of `repo budget` (`repos/budget.py`). It makes no
LLM call. `repo reach --from <reach.json> --format receipt` builds the same
receipt from a saved probe without running the harness. The source is read
again: the file must be for the same repository, harness and commit (a
different one is a usage error, exit 2). With `--from`, a receipt also needs a
pinned source (`<path>@<rev>`) and a saved probe made at a commit: a working
tree, or a probe of one (`repo.sha` null), is a usage error (exit 2), because
`sha256` and the expectations are computed from the source as it is at
conversion time and a working tree can change after the probe. A live
`repo reach --format receipt` run is not held to this: it builds the receipt
from the source it probes, but it reads `sha256` and the expectations after
the harness exits. An edit to a guidance file made while the run is in flight
therefore appears in the receipt next to the observations of the old text;
the receipt's `unknowns` says so for a working tree, and a pinned source
(`<path>@<rev>`) has no such window. The matrix (without `--format receipt`)
still accepts an unpinned source. `expected` comes from the harness profile as
it is at conversion time, so a receipt with `--from` also needs the profile's
`guidance` to be the one the probe saved (`harness.declared`), its free-text
`notes` aside: a different one is a usage error (exit 2). A probe saved without `harness.declared` is not
compared, and its receipt is the same only for an unchanged profile. The receipt is written
beside the saved file; a name that resolves to the saved probe is a usage error
(exit 2), and a write that fails is a runtime failure (exit 1). The probe-only flags (`--model`,
`--max-usd-per-cell`, `--scenarios`, `--only` and the rest) cannot be combined with
`--from`. The schema is `schemas/effective_instructions.v1.json`; the code is
`repos/receipt.py`.

The `repo` object of the `guidance_reach.v1` probe names the source as `repo scan`'s does (§8): `tree`, `sha` and, for a working tree, `head` and `dirty` (#1952), read when the probe opens the tree, with the rules of §8 (null for a pinned source and for a directory that is no git top level; a report written before them has neither key). They say which commit a probe of a working tree was run at; they pin nothing. `sha` stays null for a working tree, and the receipt and `--from` checks read `sha`, not `head`, so a probe of a working tree is still refused there.

One artifact is written to `effective_instructions.json`, with one entry in its
`receipts` array per reach scenario and `run_id` `<salt>:<scenario id>`.
The shadow scenarios (§7) get no entry: they run with a file the tree does not
hold, and the receipt describes the tree as committed. Their results stay in
`reach.json` and the matrix. Each source carries:

| Receipt field | From | Meaning |
|---|---|---|
| `path`, `alias_of` | reach `files`, `aliases` | a link is `adapter` scope and takes its target's tokens |
| `sha256` | the text dokimi reads (LF-normalised UTF-8) | null when the file is not readable as text |
| `scope` | path | `repo` for a root-level file and for `.claude/CLAUDE.md` and `.claude/AGENTS.md` only; `subtree` for a nested AGENTS.md, CLAUDE.md or CLAUDE.local.md (`.claude/CLAUDE.local.md` included); else `unknown` (a skill, for one) |
| `expected` | budget `when` | see the table below |
| `observed` | reach class | `loaded` → loaded, `fetched` → fetched, `not_loaded` → not_loaded, `truncated`, `held` and `error` → unknown |
| `observation_method` | | `unknown` for every source: the thread vocabulary's method, since no runtime event, prompt capture or hook backs the probe |
| `dokimi_method` | | `marker_self_report` for a source the probe recorded; null for a start-up file budget found and reach did not probe |
| `states.accessed` | the harness's read events | `true` if the trace has a read event of the file, neither denied nor failed (a read tool, or a shell read §7 lists, under all three harnesses); for a probed source `false` with tools off, else `unknown`; always `unknown` for a start-up file budget found and reach did not probe |
| `states.selected` | the class | `true` for loaded or fetched (the source entered the request, by the harness or a read), else `unknown` |
| `states.loaded` | the class | `true` for loaded, `false` for not_loaded, `unknown` for fetched, truncated and error: a tool read is not proof that start-up loading did not happen |
| `states.followed` | | always `unknown` (the schema's `const`) |

`runtime` is the harness's name and version, as reach records them. `model` is
the string passed with `--model`, not the harness's name or a resolved model
version. `observation.method` is `unknown` and `observation.dokimi_method` is
`marker_self_report`: the model reports the tokens it can see, and the request
sent to the provider is not captured. A reported token is evidence of loading,
not a copy of the bytes received. The name is not `prompt_capture`, because
dokimi does not capture the prompt.

**Expected state.** budget's start-up rules are Claude Code's. They apply when
the probe's harness profile sets `guidance.claude_displaces_agents: true`, the
key `repo budget` reads, whatever the harness is named; the receipt reads it
from the guidance the probe saved (`harness.declared` in `reach.json`). A probe
saved without `harness.declared` goes by the harness name: only a
`claude-code` run gets the rules. Otherwise every `expected` is `unknown` and
the receipt's `unknowns` says so.

| budget `when` | `expected` | Reason |
|---|---|---|
| `start` | `true` | loaded at start-up in every run |
| `off` | `false` | a root CLAUDE\*.md, or one in the AGENTS.md file's own directory, turns AGENTS.md off |
| `lazy`, run directory is the file's directory or inside it | `true` | loaded when the work reaches that directory |
| `lazy`, run directory outside it | `false` | not reached by this run |
| `lazy` on a link, an import, a root file, or a file another guidance file `@`-imports | `unknown` | budget's flattened `when` does not say which directory activates the file, so only a nested AGENTS/CLAUDE file that budget lists under its own path, and that no guidance file imports, gets a verdict |
| `on demand` or absent | `unknown` | budget does not say |

**Precedence.** `precedence_observed` lists a displacement only: a root
CLAUDE\*.md (`CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md`) observed
loaded in a run, with an `off` AGENTS.md observed not_loaded in that run. It
does not give an order of entry. The displacement follows budget's rule as
written (`repos/budget.py`): an AGENTS.md is `off` while a root CLAUDE\*.md
exists, nested ones included, unless a root CLAUDE\* file aliases it or
`@`-imports it (`start`), or a nested CLAUDE\* file `@`-imports it (`lazy`). So
nested AGENTS.md files can appear, and an AGENTS.md at the root is not always
`off`. Without a root CLAUDE\*.md, a nested AGENTS.md that resolves is `off` when its own
directory holds a CLAUDE\*.md that does not alias or `@`-import it; no root
file wins there, so `precedence_observed` lists none of those. If budget's
rule changes, the receipt follows it.

**What the marker method can and cannot show.** It shows which tokens were
reported in a run, so it can support `loaded`, `fetched` and `not_loaded` as
observations of that run. It cannot show:

- that an instruction was followed (`followed` is always `unknown`);
- a shell read that the converter does not turn into a read event: under
  Claude Code, Codex and Copilot alike, only the shell commands §7 lists are
  read events, so `rg`, `grep` or a pipe stays unseen (the guidance files a
  search showed lines of are `guidance_searched`, §4.1, not a read event);
- which directory a Claude Code subagent's Bash shell is in: the converter
  assumes it shares the parent's, so a `cd` in either drops the later
  relative reads of both (this only drops reads; no real trace was checked);
- where a `cd` inside a shell function the agent defined and then called
  went: a call of a function whose body names a directory builtin anywhere
  (`source` and `.` only as a command's word, and not of an activate
  script: `find .` and `source .venv/bin/activate` name none), or calls
  another such function, defined in the same Bash call (a
  Claude Code call starts in a new shell, which keeps none of an earlier
  call's functions), is taken as moving the shell to a directory
  not known, as an `eval`, `source` or `.` is, so the later relative reads
  are dropped, and so is a call of a function named like a directory
  builtin (`cd() { ...; }; cd sub`; `command cd sub` and `builtin cd sub`
  run the builtin, and are followed). A definition's body is skipped, as
  defining a function runs nothing, also with its `{` on a later line
  (`f()`, a newline or a comment line, `{`). A body in parentheses (`f() (
  cd sub )`, `function f ( cd sub )`) runs in a subshell, so a call of it moves nothing. A call of
  any function the agent defined is no read (`cat() { echo hi; }; cat
  AGENTS.md`), and a function named like a wrapper runs in its place
  (`command() { ...; }; command cat AGENTS.md` reads nothing). A body whose
  closing `}` is not seen (`f() { cd sub; }>log`) is taken to run to the
  end of the script. A name
  defined again keeps what each definition named, and a definition in a
  subshell, one that never ran or one later in the script counts too: all
  of these only drop reads. A
  command the parser does not fully follow counts as moving the shell when
  its command word, after `builtin`, `command` or `time` and their options
  (and, after `time`, assignments: `time X=1 cd sub` runs the `cd` here),
  names a directory builtin (`X="a b" cd "$D"`, `time -p cd sub`; not
  `time git add .`), and so does one in a `case` arm (a `case` opens only
  as a command word: `echo case` and the pattern `a|case)` open none).
  `time` is that keyword only as the first word, unquoted (`X=1 time cd sub`
  and `\time cd sub` run /usr/bin/time). Where only the directory is at
  stake, any dash word after `time` counts as its option: `time -x cd sub`
  loses the directory, though bash runs `-x`;
- that a virtualenv's activate script runs no `cd`: `source` or `.` of one
  alone (`source .venv/bin/activate`) is assumed to leave the shell where it
  was, as the scripts venv, virtualenv and uv write do; one that moved it
  would leave the later relative reads at the wrong directory;
- when a source entered the request, or in what order (no timestamps);
- start-up imports, start-up rules and skill listings from budget, which reach does not probe:
  they appear with `observed: unknown`. A skill body is loaded on demand, so it
  is not listed; the receipt-level unknown says both;
- anything a model under-reports; a prose-heavy answer is flagged.

Each run lists its own `unknowns` (no usable answer, a source with one token
reported, prose above the limit, unseeded tokens). The receipt-level `unknowns`
repeat the limits above and carry the notice that start-up imports, start-up rules and
skill listings are not probed.

The same receipt, run over the fixtures in `data/reach-conformance/` for several
harnesses and versions, is the reach conformance matrix; see
[reach-matrix.md](reach-matrix.md).

## 8. L0 scan (`repo_readiness.v1`)

`repo scan <source>` checks every mechanically checkable claim in the guidance
files and the `also_scan` docs against the same snapshot. It makes
no LLM call and needs no checkout: a blob-less clone fetches the blobs it reads
in one request.

The report's `repo` object names the source: `tree` (the label), `sha` and, for a
working tree, `head` and `dirty` (#1877). `sha` is the commit of a pinned source
(`<dir>@<rev>` or a URL) and stays `null` for a working tree, because the tree can
change after the scan. `head` is the commit `HEAD` pointed at when the scan opened a
git working tree whose top level is the scanned directory, and `dirty` is whether a
tracked file differs from it or an untracked file that is not ignored exists. Both are
`null` for a pinned source and for a directory that is no git top level (a plain
directory, a subdirectory of a repository, a repository with no commit), for a checkout
where a `filter` attribute of a tracked path names a configured git content filter
(`filter.<name>.clean`, `.smudge` or `.process`; a filter of the user's or the system's
config that no attribute names, as `git lfs install` writes, does not count) or that
tracks a submodule, since `git status` would run the filter's command or read the
submodule's own configuration, for a SHA-256 repository (`git init --object-format=sha256`),
whose commit is not 40 hex, and when git is missing or fails: a git failure is never a refusal or a warning.
The probe runs git with no optional lock and with `GIT_ALLOW_PROTOCOL` empty, which outranks every `protocol.<name>.allow` of the checkout and so denies each transport and remote helper,
so it does not rewrite `.git/index` and fetches no promised object. A report written
before them has neither key. The receipt check reads `sha`, not `head`, so a probe of
a working tree is still refused there.

The report's `files` lists every file the guidance globs and `also_scan` match, including a match the scan could not read (a link to a directory, say), which a `guidance file not scanned` warning names. `also_scan_files` lists those that only `also_scan` names (no guidance glob matches them); the other files of `files` are the guidance files, the number `eval check` prints as `guidance files`. A report written before the field has no `also_scan_files`: read it as empty. The first line of the text output gives the two counts, `count-repro: 1 guidance file and 2 also_scan docs in <tree>; adapters: none (detected)`, and leaves out `also_scan docs` when there are none (`toy: 2 guidance files in <tree>; ...`). The `summary` of the `repo scan` output keeps `files` as the number of entries in the report's `files` and adds `also_scan_files` when it is above 0.

| Check | Claims |
|---|---|
| generic | Markdown links (inline and reference definitions, `<angle-bracket>` targets; full and collapsed references against the labels the file defines; relative, and blob/tree links to `source.url`), paths and globs in code spans and a path in bold at the head of a list item (see below), identifiers (a word in some tracked file that is not prose; a missing ALL_CAPS name is `unresolved`, since a tool outside the tree may read it), `python <script>` paths (after interpreter flags such as `-u` and `-X dev`) and the files that command is given (each word after the script that does not start with `-`, does not directly follow an option word, is a relative path and has the shape of a path claim is a `path` claim, resolved as the script is, at the directory of a `cd` too; a file the tree lacks is `unresolved`, not `fail`, since the command may write it, and `--baseline` fails one that resolved there and is gone; an option value such as `--event pr`, an absolute path, a URL, `$VAR` and a `<placeholder>` give none; a word after any `-` word is taken for its value, so `in.txt` of `python gen.py --verbose in.txt` is not read), the source directory of `sphinx-build` (the first word that is no option or option value, `-M html`, `-b html`, `--builder html`; a `path` claim whose miss is `fail`, as for a code span, since the command only reads it, also for a bare name such as `docs`, which stays `unresolved` only when a `.gitignore` rule, a build rule or a declared dependency explains the miss, but not `.`; its output directory gives none), a `script_path` claim whose file the tree holds only as a directory (`python tools/gen.py` with `tools/gen.py/` a directory, the script of `python`, `bash` or `sh`, or one run by its path) is `fail`, since a directory is not a file the command runs (also for a name with no extension such as `./build/app`, which is `unresolved` only when the tree lacks it; but `python DIR` runs the `__main__.py` of a directory, so a directory of that script that holds one is `ok`, matched to that file), a script run by its path (a first word that holds a `/`, is no directory, glob, absolute path or virtualenv executable (`.venv/bin/python`) and has the shape of a path claim, such as `ci/build.py --system wheel` or `./ci/check.sh`, in a shell fence or a code span of more than one word, is a `script_path` claim, `fail` when its directory exists and it does not, `unresolved` when its name has no extension (`./build/app`, a program a build makes); the first word after the options of `bash` and `sh` (`-e`, `-o pipefail`, and `-euo pipefail`, whose last flag takes the value), in a fence or a code span, is the script, none for `-c`, `-s` and `-`, which read a command or stdin; a first word with no `/` is not checked, and a code span of one word is a `path` claim), the module of `python -m MODULE` or `python -mMODULE` after interpreter options (`-u`, `-B`, `-X dev`, `-W error`; not `pytest`, which the pytest adapter reads; none after `-c`, also as `-cCODE`, or `-` for stdin, whose later words are arguments) when its first part is a package or module the tree holds at an import root (the root or `src/` of the directory a literal `cd` moved to, else of the tree or of a directory from the file up, the root only for a Copilot instruction file, whose paths are read from the root; none after a `cd` the scan cannot follow), a `script_path` claim named by the module that resolves to `a/b.py` or the package's `a/b/__main__.py` (a regular file: a directory named `__main__.py` or `b.py` is not the file Python runs; a package with an `__init__.py` comes before a module of its name, as in Python, and the first root that holds the first part decides) and is `fail` when the package holds no such file, whether or not an adapter is on (`unresolved` when the only match is a directory with no `__init__.py`, as `python -m alembic` beside `alembic/env.py`, since an installed package of the name runs before it), and none for a module the tree does not hold (`pip`, `venv`, `http.server`), the files an install command reads (`pip install`, `python -m pip install`, `uv pip install`: `-r`/`--requirement`, `-c`/`--constraint` and a local `-e`/`--editable` path other than `.`, also `-rFILE` and `--requirement=FILE`; the files of `uv pip sync` and `pip-sync`, after any flag, but not the value of an option such as `--python` or `-f`; `conda`, `mamba` and `micromamba`: `-f`/`--file` of `env create` and `env update`, `--file` of `install` and `create`, and `-f` of `mamba` and `micromamba` `install` and `create`; each a `path` claim, resolved at the directory a `cd` moved to, `fail` when its directory exists and it does not; a URL, `$VAR`, `<placeholder>` and an absolute path give none), a path of any of these commands that resolves outside the tree (`pip install -e ../dpctl`, `bash ../other/setup.sh`: a sibling checkout the tree cannot show) is `unresolved`, not `fail`; in a shell fence, the lines after its first `$ ` prompt are commands only when they have a prompt (the others are pasted output: `tests/test_old.py .... [100%]`; a line that starts with `> ` before any `$ ` prompt is no mark of output, as `> app@1.0 build` is output of `npm run build`, and the commands after it are read), a script run by its path in a fence with no language, without a leading `./` (`src/api      HTTP handlers`, a list of files), is `unresolved` when the tree lacks it or holds a directory, and a code span with an arrow (`src/old.py -> src/new.py`) is no command, a command wrapped in backticks inside a shell fence, Python versions on a line that names a workflow, against what its jobs run (see below), a TOML table such as `[tool.ruff]`, against the TOML file its line names (`toml_table`, see below), a dependency such as `cmake` or `cython>=3.1.0`, against the root `pyproject.toml` (`dependency`, see below) |
| `bazel` | `--config` values against `.bazelrc` and its imports, flag aliases, labels against the target and output names (`name`, `outs`, and the files of a top-level `exports_files([...])`) that the package's `BUILD.bazel`, else `BUILD`, spells out in either quote style (a package that calls a macro or computes a name, `"t_" + s`, a comprehension or `exports_files(glob(...))`, gives `unresolved`, not `fail`), macros and keyword arguments in Starlark fences against tracked `.bzl` files, `load()` symbols against the public top-level names (a `def` or an assignment) of the in-tree `.bzl` an absolute label names, labels of an external repository against its BUILD file when the tree holds one (see below), and `@<module>//` alone as this repository |
| `make` | targets against the rules of every makefile (a `%:` catch-all or a rule named by a variable gives `unresolved`), `VAR=value` against the makefiles |
| `cmake` | `-D` variables against the CMake sources (CMake built-ins and `<Pkg>_DIR`/`_ROOT` pass), `--preset` against `CMake(User)Presets.json`, `-S <dir>` against a `CMakeLists.txt` in that directory (`ok` when any ancestor directory of the guidance file holds it; `fail` only after a literal `cd`, and there a miss inside a declared submodule is `unresolved`; without a `cd` the directory the command runs in is not known, so a miss is `unresolved`; a glob such as `examples/*` is not a literal directory and gets no claim; a `%VAR%`, a drive path such as `C:/x`, and a `-S` word holding a backslash get no claim) |
| `pytest` | path arguments and `::test` nodes (a `<placeholder>` in a path, as in `tests/<file>.py::<test>`, is read as `*`, so the path is a glob that is `unresolved` when it matches nothing, which `--baseline` fails as `fail_regressed` after a rename; a path of placeholders alone, a `$VAR`, a `${DIR}` and a literal `$_` give no claim, and a placeholder node is not checked; a node after a path with no brace is read in each file the path matches (a bare name, a wildcard or a placeholder), and one that defines it is enough, as the path stands for one of them, while each alternative of a brace must define it); with `--pyargs`, a dotted name that is no path in the tree is a module: `pkg.tests` is `pkg/tests.py` or `pkg/tests/__init__.py` below any directory (a directory with no `__init__.py` is no module, as in pytest by default). `ok` means that file is in the tree, not that it imports without an install (a `src/` layout needs one); `fail` when the tree holds a package the name lies in but not the module (`pkg.tests.test_a` with `pkg/__init__.py` and no `pkg/tests/`), and that package is where an import would find it: at the root or in `src/`, of the tree or of a directory from the guidance file up; `unresolved` when the tree holds no such package (an installed one), or holds it only deeper (`docs/examples/pkg/`, a vendored copy), where it may not be the one imported |
| `pre-commit` | `pre-commit run <hook>` against hook ids and aliases, and a hook named in prose next to the word `hook` (see below) |

`build_systems` picks the adapters. Without it they are detected from the
files at the root (any `conftest.py`, any tracked file pytest collects by
default (`test_*.py` or `*_test.py`, a directory of that name does not count) or
a pytest section also selects `pytest`), and the report says so. The `pytest`
adapter only claims what the guidance's `pytest` commands name, so a repository
whose guidance names none sees no change.

A command of an adapter that is off gives no claim, so the path or target in it goes unchecked; the report says so once per
adapter (#1750, #2227). When a scanned file names a `pytest` (`py.test`, `python -m pytest`), `make` (`gmake`), `cmake`, `bazel`
(`bazelisk`) or `pre-commit` command with a word that is not an option (`make -j4` alone names nothing; `pre-commit` needs a hook id, as in `pre-commit run <hook>`, so `pre-commit run --all-files`, `pre-commit install` and `pre-commit run "$HOOK"`, whose hook id is computed, name nothing), a Bazel label, or a fence of BUILD code
(a Starlark fence, or a `python` fence that reads as BUILD code, at the fence's line), and that adapter is off, the report's `adapters_off` holds `{"adapter": "pytest", "places": ["AGENTS.md:36", "CONTRIBUTING.md:39"], "count": 2,
"reason": "no pytest.ini, tox.ini, conftest.py, test file, [tool.pytest] or [tool:pytest]"}` (the places sorted by file and
line; with `build_systems` set, the reason is `the manifest's build_systems does not list it`), the text output prints after
its first line `pytest commands at AGENTS.md:36 and CONTRIBUTING.md:39 are not checked: the pytest adapter is off (<reason>);
list it in build_systems` (the first two places, then `and N more`; `bazel commands and labels` for Bazel), and `--json` adds
an `info` finding `adapter-off` with that text at the first place. A doc the scan does not read (one of
`referenced_unscanned`) adds no place. The field is absent when there is no such command, and it
changes no count, status, `incomplete` or exit code.

Starlark is a Python dialect, so guidance often fences a BUILD snippet as
`python`. With the `bazel` adapter on, such a fence is checked as Starlark when
it reads as BUILD code: it loads a label, or a line starts a call to a native
rule only Bazel has (`cc_library`, `http_archive`). A call to a macro of a
tracked `.bzl` file does not count (`run(` and `build(` are as often plain
Python), nor does `test_suite(`. Any other `python` fence is not checked.
Every string of a checked fence that is a label is looked up, in either quote
style; a string such as `//cdn.example.com/x.tar` (a host name) is not a label. An
external repository's BUILD file is in the tree when a tracked file is named
for the repository (`zlib.BUILD`, `BUILD.zlib`, `mkl.tpl.BUILD`,
`mkl_win.tpl.BUILD`, with an optional `.bazel`) and a `.bzl` file,
`MODULE.bazel` or `WORKSPACE` names that file, as a `build_file` or a
template, and `MODULE.bazel` does not take the repository from a registry
with `bazel_dep` (its `repo_name`, else its `name`). A label in the root package of such a repository is `ok` when one of
those files spells the name out (or lists it in `exports_files([...])`), or
the target is `all`, `*` or `all-targets`. It is `unresolved` when one of those
files computes names (a macro, `exports_files(glob(...))`, or a template's
`%{...}` substitution), when the target contains a `.`, or when the name
appears as any string in the file (a source in `srcs`); otherwise it is
`fail`. Labels of any other
external repository stay `unresolved`. A `BUILD`, `.bzl`, `WORKSPACE` or `MODULE.bazel` file that was not read
(binary, over the size limit, a dangling or escaping link) makes its `bazel_label` and `starlark_load` claims
`unresolved`, with the reason (`X was not read (...)`). Such a file also adds the warning
`build file not scanned: <path>: <why>` and makes the scan `incomplete`. Only these exact names count: `BUILD`,
`BUILD.*` (`BUILD.bazel`, an external `BUILD.zlib`), `WORKSPACE`, `WORKSPACE.bazel`, `MODULE.bazel`, `*.bzl`, `*.bazelrc`, `*.BUILD` (and an unread
`.bazelrc` import of any name); a file such as `BUILD_status.png` does not, and none counts unless `bazel` is a build system of the scan.

L0 checks only what holds for any repository. The rules of oneDAL's own
checker that are repository policy were not ported, and oneDAL dropped them
along with that checker: `bazel test` and `bazel run` without `--config`, the
refusal of `//...` and of bare `cc_library`/`cc_test`, a Starlark call to
anything not defined in its three `.bzl` files, `PLAT=`/`COMPILER=` values
from its `dev/make` tree, and a label or make target that the build files do
not spell out literally (L0 reports that one `unresolved`, because a macro or a
computed rule name may make it). A repository that wants rules like these adds
them through its own `static` entry point (§4.4), merged as described below.

`--static <file>` merges the output of the repository's `static` entry point
(§4.4). A repository claim replaces the framework claim on the same file, line
and claim text, because the repository knows its own rules; `by_source` keeps
both sides' counts before the merge. Running the entry point itself belongs to
the task runner (S5), which runs entry points in the image.

Shell lines are split at `&&`, `|`, `;` and the like, and redirections are
dropped, so each simple command is checked on its own. A command continued
with a trailing backslash is one line, reported at its first line; a comment
line ends a continuation, and the body of a heredoc is not a command. A word
that holds an expansion (`$VAR`, `${VAR}`, `$(cmd)`, a backtick substitution)
is never looked up: not as a make target, a `-D` variable, a preset, a
`--config` value, a hook id, a path or a label. The literal key of
`VAR=$(cmd)` is still checked. A `<placeholder>` inside a word
(`//pkg/<algo>:tests`, `make <target>`) is one too, not a pair of
redirections.
A literal `cd dir` moves the relative paths of the later commands in the same
fence or span, and a subshell ends at its closing parenthesis. After a `cd` to a
directory the tree lacks or to a non-literal one, after `pushd`/`popd`, and
after a `cd` that follows `||` or `|`, relative paths are `unresolved`.

An example of adding a prefix, such as “For example, `src/a.py` would be referenced as `kit/src/a.py`”,
contributes no path claims for that pair. The prefix is a directory path: a URL (`https://host/src/a.py`) is not one.
Other path references on the same line are checked, and a workflow the pair names still anchors the line's
Python-version claim.
A bold name at the head of a list item (`- **build.sh** - the build script`; the marker is `-`, `*`, `+`, `1.` or `1)`, at any nesting depth) is a path claim too, read as a code span of the same text would be, so deleting the file fails the scan, `--baseline` included, and its `match` is recorded. It must come right after the marker or after the checkbox of a task-list item (`- [ ] **build.sh**`, `[x]` and `[X]` too, with a space after it), be one word (no space but the blanks of a brace, `**build.{sh, bat}**`, no `*`, no backtick) and have the shape of a path that ends in a trailing `/` or in a file with a suffix (`recipe/build.sh`, `meta.yaml`, `actions/conda-python-matrix/`) or be a root file name such as `Makefile`; a bold label (`**Linux:**`, `**Thread safety:**`, `**README**`, `**e.g.**`, `**v1.2**`, `**ASP.NET**`), a name that ends in `?` (`**src/setup.py?**`, a question), a slash pair without a suffix (`**CI/CD**`, `**I/O**`, `**3.11/3.12**`), a bold span later in the item or in a paragraph or a sentence, bold with `__`, and bold in a code fence (also one opened on a list item's own line, `- ```text`, which ends at its closing run, at most three columns past the item's content, or at the first line that leaves the item) or a code span give no claim, also a line that continues a paragraph (an ordered marker other than `1.` does not end a paragraph, unless it continues the list of an item above it, so such a line is text of the paragraph, no item; nor does a marker indented four columns or more past the content of every open item; a blank line, a heading, a thematic break and a setext underline (one character repeated, so `-=` is text; below a paragraph only; outside a list, or indented in one to the content column of the innermost open item, read relative to the content of the open item the line reaches; short of that column it is text of the paragraph) do end it, and an ordered marker right after a heading, a break or an underline starts a list, as it does after an HTML block or a reference definition that starts on a line of its own, not on an item's; a line outside a block quote that continues the quote's paragraph is text, so `=` there is no underline; the items of a block quote end with the quote, and an item opened on the line of an outer item (`- 1. Files`) is open for the lines after it); a marker indented that way opens no item, so its bold name gives no claim. Nor does a name in a setext heading (`- **build.sh**` with `---` below it in the item), which is no paragraph. It is only ever a path, never a command or an identifier, and it is not a workflow name for the Python-version claim of its line. The rules of a code span below apply to it: the directory a parent list item names, the nearest base first, the bare-name lookup; the first code span of the item gets the parent's directory too. When a code span of the same line holds the same text, the line gives one claim, the bold name, which gets the parent's directory. An item in a block quote counts too (`> - **build.sh**`, and `- > - **build.sh**` with the quote on an outer item's line), and a nested one is read in the directory its parent item names, as outside a quote; a name right after a quote marker (`> **build.sh**`, `- > **build.sh**`) is at the head of no item and gives no claim. A bold name that is no file (`**Node.js**`) and that the tree does not hold as a bare name is `unresolved`, not `fail`.
A path in a code span is tried at the file's directory, then at each directory
above it, then at the root, and the nearest base that
holds it decides (`sub/AGENTS.md` naming `README.md` means `sub/README.md` when
both exist). A path in `.github/copilot-instructions.md`,
`.github/instructions/**/*.instructions.md`, `.claude/CLAUDE.md`,
`.claude/rules/**/*.md`, the root `.cursor/rules/**/*.mdc`,
`.clinerules/**/*.{md,txt}`, `.roo/rules/**/*.{md,txt}`,
`.roo/rules-<mode>/**/*.{md,txt}` or `.windsurf/rules/**/*.md` is tried at the
root only: each of these files applies to the whole repository (or to the paths
of its frontmatter, whose globs are read from the root) from a harness's own
directory, which is not a part of the tree the file describes, and an agent reads
a path named in prose from its working directory, the root. So `AGENTS.md` there
means the root file, not one in the file's directory (its `match`, which
`--baseline` follows when the root file goes); a name only the file's directory
holds is then `ok_suffix` (`workflows/ci.yml` in a Copilot instruction file) or
`ok_basename` (`dependabot.yml` there), and in a file under `.github/` a bare
`.yml` is still read in `.github/workflows/`. Wherever this section says that the
paths of a Copilot instruction file are read from the root, the same holds for
each of these files. If none has it, the path is `fail` when its parent directory exists
at one of those bases (a rename or a deleted file), `ok_suffix` when it ends a
longer path in the tree (a root file naming paths inside a subproject), and
`unresolved` otherwise (a build output, a path inside a submodule). A code span equal to the `owner/name` of a GitHub `source.url` (letter case ignored) is `ok`, as this repository, unless the tree holds a path of that name; an operand of a command is always a path. A missing
path that a tracked `.gitignore` ignores is `unresolved` rather than `fail`,
with the `.gitignore` line in the reason (also for a path that was `unresolved`
already): guidance that warns about generated files names paths no snapshot
holds. A directory counts as ignored when git ignores it, or, when no `!` line
names the directory itself (`!*/` names every directory, so it does not count),
would ignore every file probed directly inside it: a plain name and each name a
`!` line re-includes. So `include/*` ignores `include/`, and so does `out/*` with
`!*/`, while a whitelist of `*`, `!*/`, `!*.py` does not ignore a missing
`olddir/`, nor `!/setup.py` a missing `setup.py`. A path without a trailing slash counts when it
would be as a file or as a directory: under that whitelist `*` ignores a missing
`olddir` read as a file, so a directory needs its trailing slash to be checked
as a rename. A glob counts when one of the files it is
probed with would be: its wildcards filled in, and each name an ignoring line
matches that the glob matches too (`gen.h` for `pkg/g*.h`), when a literal
starts or ends the glob's last segment: `maintenance/*` or `pkg/*_*` would match
the name of any rule (`_skbuild`), which says nothing about the glob. The probe
tries a few names, not every name the glob matches. `.git/info/exclude` and
`core.excludesFile` belong to a clone, not the tree,
and are not read. `gitignored = "ignore"` in `scan.toml` (`.github/dokimi/` or `.dokimi/`) counts such a claim as ignored (see the
`scan.toml` entry below); the default keeps it `unresolved`. A build file also settles a missing path (a Meson build writes into the build directory, so its `.gitignore` names no generated file): the scan reads the outputs the tracked build files declare with a literal name, Meson `custom_target(output: ...)` and `configure_file(output: ...)` (a string or a list of strings) in any `meson.build`, CMake `add_custom_command(OUTPUT ...)` (the signature that starts with `OUTPUT`) and `configure_file(<input> <output>)` in `CMakeLists.txt` and `*.cmake`, and the `out` and `outs` names of a Bazel `BUILD` file, relative to its package (a target `name`, an `exports_files` source and an `out` inside a `dict(...)` or another builtin call are no output), the executable of CMake `add_executable(<name> ...)` (not an `IMPORTED` or `ALIAS` target, and a name with `${...}` is skipped) and of Meson `executable('<name>', ...)` (a first argument that is one literal string; a call on an object, `x.executable(...)`, is not the function; a Meson call with a `name_prefix` or `name_suffix` keyword, and a CMake target that a `set_target_properties` or `set_property(TARGET ...)` of the same file gives an `OUTPUT_NAME`, `RUNTIME_OUTPUT_NAME`, `RUNTIME_OUTPUT_DIRECTORY`, `PREFIX`, `SUFFIX`, `<CONFIG>_POSTFIX`, `OUTPUT_NAME_<CONFIG>` or `RUNTIME_OUTPUT_DIRECTORY_<CONFIG>`, declare nothing, since the file is then named or placed otherwise, and so does every CMake target of the tree when any `CMakeLists.txt` or `*.cmake` file calls `set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ...)` or `set(CMAKE_EXECUTABLE_SUFFIX ...)` with a non-empty value (wherever the call is: in the target's own file before or after it, in a directory above or below it, or in a sibling; the scan does not follow `add_subdirectory`, so it takes the variable as reaching every target; #2174), or the `_<CONFIG>` or `_<LANG>` form of either; an unquoted `a;b` in those commands is the two targets `a` and `b`, a quoted one is one, and a `;` between a balanced `[` and `]` stays in its argument, in any command read: `configure_file(input[;out/stale.h;]template real.h)` declares `real.h` only), declared as `<name>` and `<name>.exe` in the build directory of its file (`CMakeLists.txt:3 (`add_executable` `toy_tests`)`; a library, `add_library`, `library()`, `shared_library()` and `static_library()`, is left out since its file name depends on the platform; #2113), the output of a Meson `gen = generator(prog, output: '@BASENAME@', ...)` for each literal argument of `gen.process('src/loops.c.src')` (a string, or a list of strings, among its arguments; `@BASENAME@`, the input's file name without its last suffix, and `@PLAINNAME@`, its file name, are expanded in each literal `output:` string, so `loops.c` here; the rule is `meson.build:1 (`generator` `gen`)`; a `.process()` argument that is a variable, a call or a list built elsewhere, a generator not assigned to a name, and an `output:` with any other `@...@` or `$` are skipped; a `.process()` call belongs to the generator the variable was assigned last before it, so a variable assigned again takes only the later calls, and the value of that assignment, `g = g.process('a.in')`, is read with the generator it held before; a line that ends in a backslash continues on the next, so `g = \` before `generator(...)` still assigns it; with `preserve_path_from: meson.current_source_dir()` the source's directory is kept, so `src/loops.c.src` gives `src/loops.c`, and a call with any other `preserve_path_from` is skipped; #1734), and the files the root `pyproject.toml` declares as generated (#2105): each `path` of `[[tool.scikit-build.generate]]`, `version_file` and `write_to` of `[tool.setuptools_scm]` and `version-file` of `[tool.hatch.build.hooks.vcs]`, relative to the repository root, whatever `[build-system] build-backend` names (a table of another backend only settles a missing path, never fails one); the rule names the line, found by a text search for the table and the value (the first line that spells the value in quotes, else the table's header, else line 1, when no key of that table holds it), as `pyproject.toml:6 (`[[tool.scikit-build.generate]]` path)`. A `pyproject.toml` that is not TOML, nested too deep or holds an integer of thousands of digits, a table of the wrong shape (`[[tool.scikit-build.generate]]` must be an array of tables, and one element that is no table, as in `[{path = 'pkg/_version.py'}, 3]`, declares the whole array nothing, `[tool.setuptools_scm]` and `[tool.hatch.build.hooks.vcs]` a table) and a value that is not a string declare nothing; only the root file is read. In a CMake output a leading `${CMAKE_CURRENT_SOURCE_DIR}/`, `${CMAKE_CURRENT_BINARY_DIR}/` (the directory of that file) or `${CMAKE_SOURCE_DIR}/`, `${CMAKE_BINARY_DIR}/` (the highest directory above that file that holds a `CMakeLists.txt`, the top-level project's directory: `cpp/` for a repository whose only top-level `CMakeLists.txt` is `cpp/CMakeLists.txt`) is resolved to the path relative to the build directory. A `configure_file` output that ends in `/` is a directory, and the output is the input's file name in it. A `*.cmake` file belongs to the directory of the file that includes it, which it does not say, so its outputs are settled by name, except one that starts with `${CMAKE_SOURCE_DIR}/` or `${CMAKE_BINARY_DIR}/` when a `CMakeLists.txt` sits in a directory above the module. A quoted argument that continues over a line end with a backslash is one argument. A bracket argument (`[=[...]=]`) is one argument, so a command written inside it declares nothing, a `${CMAKE_CURRENT_BINARY_DIR}` or another variable in an output written as one is no directory (CMake expands none there) and the output is skipped, and neither does a command written inside the parentheses of another command (`message(STATUS add_custom_command(OUTPUT src/gen.h))`). An escaped character in an unquoted argument (`\(`, `\)`, `\"`, `\#`) is part of that argument, not a parenthesis, a quote or a comment, so `message(STATUS \()` does not hide the commands after it. A Meson `extension_module('<name>', ...)` (or `py.extension_module(...)`) declares `<file name>.c` for each literal `.pyx` string among its sources, the name Meson's Cython step gives its output (`src/_impl.pyx` gives `_impl.pyx.c`, not `_impl.c`), or `<file name>.cpp` instead when its `override_options` holds the literal string `cython_language=cpp`, with the rule `meson.build:2 (`extension_module` `_impl`)` (#1735); a source that is a variable, a call or a concatenation (`['a.pyx'] + x`), a source of another suffix and a `sources:` keyword declare nothing. A `BUILD` file in a directory that also holds a `BUILD.bazel` is not read, since Bazel reads `BUILD.bazel` only. Any other name with `@`, `$`, `<`, `>`, `%`, `;` or a backslash (a variable, `@BASENAME@`, `${...}`), a list element that is not one string alone (`'a' + x`), a name outside the build directory (an absolute path, a drive such as `C:/x`, `..`) and a comment are skipped, and so is a build file the scan cannot read. A missing path that is a bare name equal to a declared output's name, or equal to the output's path relative to the build directory (the build file's directory and the name; the build directory right below a base the path is tried from is taken off first, and what is left stays below that base, so `build/tests/toy_tests` is the output `tests/toy_tests`, and `build/gen.h` in `sub/AGENTS.md` is the output `sub/gen.h`: the first segment when a tracked `.gitignore` ignores it and no directory of the tree starts it (an ignore rule that matches a directory deeper down, as `gen/` does `build/gen`, does not make that the build directory), else a first segment `build`, `_build`, `builddir` or `out` that the tree does not hold (a link to a directory is held), and a path that is only that directory is not shortened; #2121), is `unresolved` rather than `fail`, with the rule in the reason (`meson.build:146 (`custom_target` `gen_c`) generates it when the project is built`) and as `generated` in the report, as `gitignore` carries a `.gitignore` rule; when a `.gitignore` rule applies too the reason names both and `gitignore` is unchanged. A path in the source tree that the build does not write keeps its own status, and so does a path under a directory the tree holds unless it is equal to a declared output's path (`src/gen.h` for an output `gen.h` of `src/meson.build`, or `include/cfg/config.h` for a root `configure_file(include/cfg/config.h.in include/cfg/config.h)`, is `unresolved` even though `src/` or `include/cfg/` exists; `src/other.h` stays `fail`, a rename reads as a rename; the declared path is looked up at every base the guidance file's directory and its ancestors give, whichever of them holds the directory). A missing path whose `<path>.in` the tree tracks (`include/cfg/config.h` with a tracked `include/cfg/config.h.in`, whether or not a build file spells the output in a way this scan reads) is `unresolved` too (#1733), with a rule of kind `template` that names the file (`include/cfg/config.h.in (`template`) generates it when the project is built`) as `generated`; a rule a build file declares for the path wins, so the two are not joined. A path under a directory a build writes into with no tracked template keeps `fail`: a rename or a deleted file reads as one. A directory claim (a trailing `/`) is not settled. A brace of alternatives is settled only when each alternative that is `unresolved` is declared by a build rule; a path both rules cover counts for both, so a brace is explained by the rules every alternative has in common (`src/{a,b}.h` with `a.h` gitignored and declared and `b.h` only declared is `generated`); a brace that mixes an alternative a build rule declares with one a `.gitignore` rule explains and no alternative has both (`src/{gen,out}.h`) keeps `unresolved` with no `generated` and no `gitignore`, and its reason ends with `its alternatives are explained by different rules, so no one policy settles it`. `generated = "ignore"` in `scan.toml` counts such a claim as ignored; the default keeps it `unresolved`. A path no `.gitignore` rule ignores whose
first part names no file or directory of the tree (at any base it is tried from) and is a project that
`pyproject.toml` at the root of the tree declares stays `unresolved`, and its reason ends with `numpy is a dependency declared in
pyproject.toml ([project].dependencies), so this is likely a path in that package`; the claim carries
`dependency` (`name` as the file writes it, `source`, `table`) in the report, only when set (an identifier claim, a dotted name, gets the note with `a name` for `a path`). The tables read are
`[project].dependencies`, each list of `[project.optional-dependencies]` (`[project.optional-dependencies].<extra>`)
and `[build-system].requires`, in that order, and the first that lists the name is the one named; the project's own
`[project].name` is not a dependency (an extra such as `all = ["mypkg[cli]"]` names it). The name of a
requirement is read as PEP 508 words it, before extras, a version, a marker or a url, and both names are compared as
PEP 503 normalizes a project name (lower case, each run of `-`, `_` and `.` as one `-`). A `pyproject.toml` that is
missing, unreadable, not TOML or of the wrong shape, and a requirement that is no name, are skipped, and the path keeps the
reason of any other unresolved path. The note is added to the final reason, after any other note (a file the scan did not
read), and a rule that turns an `unresolved` path into `fail` (a literal configuration file such as `numpy/config.toml`)
runs first. A directory claim (`numpy/`) is a path of that kind, and so is a glob that matches nothing whose first part, read whole, is a declared dependency (`numpy/random/*.py`, with `glob numpy/random/*.py matches nothing in the tree; a build may create it` before the note); a first part with a wildcard (`*/random/*.py`, `numpy*/x/*.py`) is no name. A brace claim carries `dependency` only when every
alternative that is not `ok` starts with a declared dependency; `{numpy,scipy}/random/tests` with only NumPy declared
keeps the reason of the `scipy` alternative and no `dependency`. A brace that mixes a declared dependency with a path a
`.gitignore` rule explains (`{numpy,cache}/tests`) is no more settled by `dependencies = "ignore"` or `gitignored = "ignore"`
than by neither: it keeps `unresolved`, with no `dependency`, no `gitignore` and no dependency note, and its reason ends with
`its alternatives are explained by different rules, so no one policy settles it`, for that claim only, since each policy
explains only its own alternative; a gitignored alternative beside one no rule explains (`{cache,other}/tests`) names the latter. An import name that differs from its distribution name (`sklearn` for `scikit-learn`,
`yaml` for `PyYAML`) does not match, and its paths keep that reason; nothing maps the names. A path whose first part is a
directory or file of the tree is judged as any other path. A dotted name whose first segment is a declared project and no file or directory of the tree
(`` `numpy.random.default_rng` ``, after a trailing argument list is dropped) is an `identifier` claim `unresolved`, with the same note, `dependency` and `dependencies = "ignore"`; its reason starts with
`` `numpy` is not a package or module of this tree ``. A first segment the tree holds as a package or module is judged by the dotted-name rule of the identifier claims instead, and any other first segment gives no claim. A path a `.gitignore` rule made `unresolved` keeps that
reason and has no `dependency`. `dependencies = "ignore"` in `scan.toml` counts such a claim as ignored. `ok_suffix`
and `ok_basename` resolve a path but cannot see it renamed, which then reads as
`unresolved`, which `--fail-on fail` alone does not count; with `--baseline`, a claim that resolved at the baseline and is `unresolved`
now is `fail_regressed`, so a bare name whose file was renamed or deleted fails, and so does one whose file was deleted while another file still has the name (see `--baseline` below).
A bare name an install command reads (`pip install -r requirementsz`, `pip install -e pkg`, `uv pip sync reqs.txt`, `conda env create -f environment.yml`, also written `./reqs.txt` or `pkg/`) that no file or directory has is `fail`, with or without a baseline, as the source of `sphinx-build` is. It stays `unresolved` when a `.gitignore` rule, a build rule or a declared dependency explains the miss, and after a `cd` the scan cannot follow; so does a wildcard or a brace of bare names there.
Guidance the gate must protect without a baseline names its paths from the repository
root, with two exceptions for a bare name outside a command. A bare name in a list item nested under
one whose code span names a directory of the tree (``- **Workflows:** `.github/workflows/` ``
then ``  - `lint.yml` ``) is read in that directory: `ok` there, else `fail` with
`.github/workflows/ exists but .github/workflows/lint.yml does not`, and a file of that name
elsewhere does not help. A bare glob with a `*` or a `?` there (``  - `kern_*.hpp` ``) is read as the glob `<directory>/<glob>`, below the directory itself, which a link to one resolves and a wildcard in its name does not widen: `ok` with `glob mkl/kern_*.hpp -> e.g. mkl/kern_a.hpp` when something there matches it, else `fail` with `mkl/ exists but nothing in it matches kern_*.hpp`, whatever matches elsewhere; a name with a `[`, `<placeholder>` or `{brace}` is read as elsewhere, and a glob's claim has no `match` but lists what it matched in `matches` (see `--baseline FILE` below). Only the first code span of the nested item (the name it lists) is read there; a later
span of the same item, on its first line or a continuation line, is read as outside a list, so a root file its
description names (``- `ci.yml` — builds the `pyproject.toml` project``) resolves from the guidance file's directory and its ancestors. Only the nearest item above with a code span counts, and none when it
names no directory or two; an item is nested in the one above when its marker starts at or after that
item's content (two columns after `- `, three after `1. `), a line indented under an item belongs to it, so its
code spans count as the item's, and an unindented fence ends the list. A line that opens more than one item (``- - `x` ``, ``- > - `x` ``) opens each on its own: the code spans of the line are the innermost one's, so a sibling of that item is not read in a directory they name, and a code span on a later line that belongs to an outer one is read as outside a list for its directory, while a `dependency` claim on that line still reads the line the two open on, as the outer item's opening line, and the items the outer one is nested in. In a block quote the columns are counted from the
quote's content: an item of a quote has the parents it has there (``> - `recipe/` `` then ``>   - `build.sh` ``), a quote
inside an item keeps that item as the parent of its own items, a quote marker short of an item's content ends the item,
and the items of a quote end with the quote. A list marker on a line that CommonMark reads as more text of a paragraph
(``2. `recipe/` `` right under a line of text, or a marker indented four columns or more past it) opens no item: the line
is a parent of nothing, and its code spans count as those of the item that holds it, if one does. A name in a submodule or
that a `.gitignore` of the directory (or of the directory a link leads to) ignores is `unresolved`, as when
written in full. In guidance under `.github/`, a bare `.yml` or `.yaml` name (one written without a `/`, not
`./lint.yml`) is also
tried as `.github/workflows/<name>` (`ok`); when no file of that name is anywhere and that
directory exists it is `fail`, and a name another file has (a local action's `action.yml`) stays `ok_basename`. Both
`why` texts name the rule. Under both rules, a name starting with `.` that ends a longer file name of the tree
(the suffix `.lock.yml` beside `triage.lock.yml`) is read as before. A bare name elsewhere that names some file or directory is `ok_basename`,
which a move out of `.github/workflows/` does not change. When several files have the name, its `why` (`bare name; N match(es), e.g. <match>`) and the claim's `match` field name the one nearest the claim: a match under a directory another code span of the same list item names (`` `ISSUE_TEMPLATE/` ... `config.yml` ``), else the one that shares the most leading directories with the guidance file (one under the file's own directory shares all of them), then path order. A glob is tried the same
way: `ok` when something matches at the file's directory or an ancestor, `fail`
when its literal parent directory exists there and nothing in it matches
(`src/*.zzz`), `ok_suffix` when it ends a longer path in the tree (its `why`, `below a directory the text does not name; N match(es), e.g. <match>`, counts every match of the tree and names the one nearest the claim as for a bare name; so does that of an `ok_suffix` path, whose `match` it is),
`ok_basename` when it has no `/` and matches the name of some file or
directory (`type_dispatch*.hpp`; its `why`, `bare glob; N match(es) in D directories, e.g. <match>`, names the match nearest the claim as for a bare name, with no `match` field but `matches`), and `unresolved` otherwise (`build/*.o`, `out/<run>/grade.json`). A `<placeholder>`
or a wildcard in the directory part is never `fail`. The directory a glob is read in is taken as written, so a `?` or `*` in its own name matches no other directory. A `*` may span
directories, `**/` matches zero or more and a `?` is one character other than `/`. A span with a `?` is a path claim when it has the shape of one otherwise, a slash or a file extension (`ci/lint?.yml`, `lint?.yml`; `colou?r` and `a?` are none), except one with `.*?`, the lazy quantifier of a regular expression; a command's word with a `?` (`pytest tests/test_?.py`) is a glob too. A `[` is no wildcard here and a span with one is no path claim (`lint[1].yml`): in a code span it is an index (`x[i]`) far more often than a set of characters. A trailing slash on a file
(`src/mod.py/`) is `fail`, and a glob ending in `/` (`src/m*/`) matches only a directory. A brace with a comma, in the name
or in any segment (`src/a.{h,cpp}`, `{lib,include}/a.h`), is read as its alternatives, each judged on its own: all `ok*` gives
the first one's verdict, else the first `fail` (or, with none, the first alternative that is not `ok*`) gives its
verdict, naming that alternative in the reason. Blanks (spaces and tabs) after the `{` or a `,` and before a `,` or the `}` of such a brace are dropped, so `src/{a, b}.h` is read as `src/{a,b}.h`, and the claim keeps the text as written, which an `[[ignore]]` pattern matches; a blank elsewhere (`src/a, b.h`, `src {a, b}.h`, `src/{a b}.h`, `src/{a,{b,c} d}.h`) or in a brace with no closing `}` still makes the span no path. A brace in a brace is expanded by its own alternatives, and an alternative that
starts with `-` is a path like the others. A pytest node (`tests/{a,b}.py::test_x`) must be defined in every file found, a wildcard alternative (`tests/{test_a*,test_b}.py`) counting every file it matches, as does a placeholder alternative (`{name}`) or a span past the cap (each brace read as `*`), and so does a bare file name (`{test_a,tests/test_b}.py` counts every `test_a.py` of the tree, not the one a path resolves to). The node is read from the file's syntax tree (a leading byte order mark is ignored): a file the running Python cannot parse, such as one with a newer syntax, gives `unresolved` for its node, where a file that parses and lacks the name gives `fail`.
The exception to "the first `fail`": when every alternative that fails is a wildcard that matches nothing in a directory that exists (`.github/workflows/*.{yml,yaml}` in a tree with no `.yaml` workflow), and another alternative is `ok*`, the claim is `unresolved`, its reason naming every alternative with its own reason. An alternative that is `unresolved` does not stop that (`src/*.{c,h,o}` with `*.o` ignored is `unresolved`). A missing literal alternative (`src/{a,gone}.c`) and a brace whose wildcards all match nothing stay `fail`; a wildcard in a directory the tree lacks (`src/{*.c,missing/*.h}`) is `unresolved` as before.
A span of a name that ends in digits, a slash and digits (`NPY_INT32/64`) names two identifiers, `NPY_INT32` and `NPY_INT64`, each judged as if written alone (`viRngUniformBits32/64` makes no claim, as `viRngUniformBits32` makes none), unless the part before the slash is a directory at the file's directory or an ancestor (`lib32/64` beside `lib32/`), when the span stays a path.
More than 16 alternatives in all read each brace as `*`, and a brace without a comma
(`{run_dir}`) is a placeholder. A GitHub Action reference (`actions/checkout@v6`) is not a
path claim. An Action named without its ref (`actions/checkout`, `owner/repo/path`)
that the tree does not hold at the file's directory or an ancestor is `ok` when a
job or step uses it as `uses: <name>@<ref>` (or, for a local reference, `uses: ./<name>`
with no ref, which a claim `./<name>` finds, as does `<name>`, while a `./<name>` claim finds no remote use: `./source/.github/actions/setup`
used by a step is `ok`, a typo of it stays `unresolved`), in a `.yml` or `.yaml` workflow
directly in `.github/workflows/` (not a nested one, which GitHub does not run) or
a local composite action under `.github/` (`action.yml`, `action.yaml`); the
reason names the first such file, workflows first (`used by
.github/workflows/ci.yml`). Only a workflow's `jobs` count (a job's own `uses:` and
its steps'), and only an action's `runs.steps` when its `runs.using` is
`composite`; a file that is both, `.github/workflows/action.yml`, is a workflow. A name into a submodule stays `unresolved` (below)
even when a step uses it, as the snapshot does not hold what is there; after that
check, and before the parent-directory `fail`, the used Action is `ok`, so a
`.github/actions/` beside it does not fail it. A name whose directory the tree
holds at the repository root (`tools/gone` beside `tools/`, or beside a root
link `tools` to a directory, or `tools/sub/gone` where `tools/sub` is a directory
through such a link) is judged as a path even when a step uses it, so a
stale path still fails, below such a link as below a real directory (`tools/ exists but tools/gone does not`); a directory found only
beside the guidance file does not count. A name only in a `run:` script
does not count, and an Action no step uses is judged as any other path, except a
two-part `actions/<name>` (GitHub's own Action) no candidate holds, outside a root
`actions/`: it is `unresolved` (`may name GitHub's own Action actions/<name>, which
no workflow here uses`, plus the notes below), `ok` when it is a configured branch
(below), and never a `fail` under a `.github/actions/` beside it. When
one of those workflows or local actions was not read (too big, binary, a dangling
link), an `owner/name` the tree does not hold, outside a root directory (or a link to one), that no
read file uses keeps its `unresolved` (`tried ...`) or `fail` (`<dir>/ exists but
...`) verdict, and its reason also names each such file, as `<file> was not read
(<why>)`, joined with `; `. A path or glob the rules above leave `unresolved`
or `ok_suffix`, whose first directory is not one at the repository root (nor a
link to a directory there), is `ok` when the
repository configures it as a branch: the branch reading comes before a suffix
match on a directory of that name below the root (`release/*` beside
`docs/release/notes.md`), and a `fail` or other verdict stays. An `ok_suffix`
no branch rule names stays `ok_suffix`, with no note of a file not read. The
sources are: a `--branch` name or a `--pattern` regex, in each form the hook's
argparse reads (`-b X`, `-bX`, `-b=X`, `--branch=X`, a prefix such as `--bra X`;
the same of `-p`), in the `args` of a `no-commit-to-branch` hook of the
root `.pre-commit-config.yaml`, or a `branches` or `branches-ignore` filter of
`on.push`, `on.pull_request`, `on.pull_request_target`, `on.merge_group` or
`on.workflow_run` in the same workflows. The claim matches when it
equals the name or pattern, or when the pattern starts (after a leading `^` or
`!`) with the claim's first directory and a slash, and matches the claim with each
wildcard filled in: a hook pattern as the hook reads it (`re.match`, so
`maintenance/*` matches `maintenance/.*`), a filter as GitHub does (`*` stops at
`/`, `**` does not, `?` and `+` make the character or `[...]` before them
optional or repeated, stacked ones fold into one (`a++` is `a+`, `a?+` is `a*`,
and after `*` or `**` they add nothing), `[...]` is one of its letters, digits or ranges such as
`0-9`, `\` escapes the next character; a leading `!` is dropped), so
`release/*` matches `release/**`, `release/v1` matches `release/v[12]`, and
`**` alone names no path. A filter that excludes branches, a `branches-ignore`
entry or one with a leading `!`, names them as one that includes them does: the
workflow skips `release/x` under `branches: ['**', '!release/**']`, but `release/x`
is still a branch, so it is `ok`, and `release/1.x` equals the entry `!release/1.x`
as it does `release/1.x`. A range that runs backwards or mixes lowercase,
uppercase and digits (`9-0`, `a-Z`) makes its `[...]` literal text. A
`--branch` name matches only when equal, and so does any source for a claim whose
last segment ends in an extension some file of the tree has (`release/CHANGELOG.md`
in a tree with a `.md` file), which reads as a file. The reason names the first match, hooks before workflows, with the line of
its value: `branch pattern of no-commit-to-branch (.pre-commit-config.yaml:17)`,
`branch of no-commit-to-branch (.pre-commit-config.yaml:19)` or `branch filter of
on.push (.github/workflows/ci.yml:3)`. A file that is missing, not read or does not parse, an
`args` that is not a list, a value that is not a string, an invalid regex, a hook pattern that can backtrack exponentially, another hook's `args` and a name only in a `run:` script give no branch, and the
claim keeps its path verdict. Such a pattern is refused before any claim is
matched against it, read from the parse `re` makes of it: a repeat that can run
more than once (`*`, `+`, `{m,n}` with n over 1) around, at any depth and
lookarounds included, a varying item (a repeat with m under n, `?` too) that
can end at the same place two ways, or an alternation two of whose branches can
start with the same character, in either case (`İ` and `i` are one character to
a case-insensitive `re`), or can match nothing, lazy and possessive repeats
alike: `(a+)+b`, `(a*)*`, `(a{1,5})+`, `(a?a?)+`, `(a|aa)+`. A varying item ends
two ways when the first character of its body, or the characters that can
follow it (the rest of the repeat's body, then the start of the next pass), are
not known or share a character: `([0-9]+\.)+[0-9]+` and `(ab?)+` pass, each pass
ending at a character the item does not take. A branch or an item is read by its
first character, a `[...]` of characters and ranges of at most 256, or a group
or repeat that starts with one; one that starts with anything else (`.`, a class
such as `\w` or `[^a]`, an anchor, a group holding an alternation, something
that can match nothing as in `a?b`) overlaps any other. So `(ab|Ab)+`, which
matches fast, is refused too, as is a varying item followed by more than 64
items in a row that can match nothing, so the check stays linear in the
pattern. Other slow shapes pass and can still take long on
a long claim, such as `maintenance/.*a.*a.*a.*b`. When `.pre-commit-config.yaml` or one of those
workflows was not read, the reason of a claim that stays `unresolved` here also
names it, as `<file> was not read (<why>)` after the rest, in tree order and once
even when the Action note above names it too. A link or path into a submodule is `unresolved`, and so is a bare name that matches only a submodule (`mod/` for `third_party/mod`). A pinned snapshot's submodules are its `.gitmodules` paths and every gitlink it holds, declared or not. A
blob or tree link to `source.url` holds `<ref>/<path>` and the ref may contain
slashes. A default branch, a commit or a version tag is one segment; any other
ref is tried at each slash, shortest first, and the link is `ok` if some
remainder is in the tree. Failing that, a blob link is `fail`, and so is a tree
link on a one-segment ref; a tree link on any other ref is `unresolved` (it may
name a branch). `refs/heads/` and `refs/tags/` belong to the ref, and a link to
a ref alone is not checked. A
link to a directory inside the tree is followed, as in a checkout, so
`linkdir/core.py` with `linkdir -> src/pkg` is `ok`. The `linkdir/` it makes
is judged as that directory, also through a link higher up: `linkdir/gone` is
`fail` (`linkdir/ exists but linkdir/gone does not`), a glob is matched in
`src/pkg` and named below the link (`linkdir/*.py` -> `linkdir/core.py`) or
`fail`s when nothing there matches, and `linkdir/core.py/` is a file, `fail`. A
link that dangles or names a file makes no directory.

A code span that is a TOML table header (`[tool.toy-ci]` or `[[tool.x]]`, its keys bare or quoted, blanks around the dots allowed) is a `toml_table` claim (#2089). It is judged on the files that the `path` claims of its line resolved to and whose name ends in `.toml`, wherever on the line they are: `ok` when one of them defines the table, as a header, a dotted key or an inline table, or as the parent of one (`[tool]` of `[tool.x]`); a table inside an array of tables counts, and `[x]` and `[[x]]` both name a table or an array of tables. A key that holds a plain value is no table. The `ok` reason names the line of the header (`pyproject.toml:5`), and the file alone when the table has none; a line inside a multi-line string or array is no header. A table none of them defines is `fail` (`pyproject.toml has no table [tool.toy-ci]`), or `unresolved` where a negation stands before the span (below). When a TOML file of the line was only guessed (`ok_basename`, `ok_suffix`) or not found, a missing table is `unresolved`, and a line whose only TOML files are not found gives no claim. A line that names a TOML file of another directory by a path with `\`, which gives no `path` claim, and no TOML file a `path` claim reads, gives no claim. On a line that names no TOML file, a table whose first key is `project`, `build-system` or `tool` is read in the nearest `pyproject.toml` from the guidance file's directory up (the root only for a Copilot instruction file); with none, no claim, except that a span the `--baseline` report resolved, or holds as failed or ignored, is `unresolved`. It is `ok` when defined; a missing one is `unresolved`, which `--baseline` makes `fail_regressed` when it resolved there, since the line does not say which file it means ("packages with a `[project]` table need no `setup.py`"). A file that is not TOML, is nested too deep or holds an integer of over 4300 digits, or that was not read (binary, too big), leaves the claim `unresolved` with that reason. No claim: a span that is also a TOML array value (`["linux"]`, `[1]`, `[true]`, `[[1]]`), which on a line about a setting is the value; for a `pyproject.toml`, a first key that is none of the four the packaging specifications allow (`project`, `build-system`, `tool`, `dependency-groups`) and that the file does not have at its top level (the `[test]` extra), unless the `--baseline` report resolved the span, or holds it as failed or ignored (`fail`, `fail_regressed`, `unresolved_ignored`), so a removed `[mytool]` table is still judged, by the next report too; and any other bracketed span on a line that names no TOML file (an INI section, `[^1]`, `[gh-NNN]`). The claim has no `match`, so a line updated with a renamed TOML file does not fail under `--baseline`. An `[[ignore]]` pattern is an fnmatch, where `[` opens a set: write `[[]tool.toy-ci]` or `*tool.toy-ci*`.

A code span that is a requirement and nothing else, a project name with optional extras and an optional list of version clauses (`cmake`, `cython>=3.1.0`, `numpy>=1.26,<3`; the operators are `==`, `===`, `~=`, `!=`, `<=`, `>=`, `<` and `>`, and a marker or a URL is not read), can be a `dependency` claim against the root `pyproject.toml` (#2089). A span is one only where the text says it is a dependency, with or without a clause, since a version elsewhere is often about something else ("On `numpy>=2` the C ABI changed"): one of the words `dep`, `deps`, `dependency`, `dependencies`, `require`, `requires`, `required`, `requirement` and `requirements` (whole words or the last part of a hyphenated one, in any case, outside code, raw HTML, link destinations and titles (also a title on another line than its link), the labels of reference links, link reference definitions and the words that are paths or file names, such as requirements.txt), in the same sentence, labels the list the span is in, leads to it or is said of it. A list is code spans joined by commas, `and`, `or`, `&` or `+`. A word with `not`, `no`, `never`, `without` or a word ending in `n't` one or two words before it does not count ("no longer requires"). A label is one of these words before a colon (`Build deps (pyproject.toml):`, parentheses left out), a noun among them also with `for`, `of`, `at`, `in` or `to` and more words (`Requirements for the build:`). It leads to the list through words such as `on`, `at least`, `is` and `the` (`requires at least`, `a dependency on`), and through `including`, `include`, `includes`, `such as` and `namely`, also with a comma between one of the nouns and them (`build dependencies, including`). It is said of a list that starts its clause (`numpy is required`, `cmake is a build dependency`, `(required)`, not negated); that word is among the seven words and commas from `is` or `are` on, and between them stand only a comma or `a`, `an`, `the`, `one`, `of`, `both`, `also`, `only`, `still`, `now`, `always`, `currently`, `strictly`, `and`, `or`, `build`, `runtime`, `run-time`, `build-time`, `test`, `testing`, `dev`, `development`, `python`, `system`, `direct`, `core`, `hard`, `soft` or `optional`, so in "`cmake` is used to install dependencies" it is said to be none. `required` may also stand before one of the nouns, with only those words between them: `cmake is a required build dependency`, `numpy required dependency`. A list, or in the last form the word `required` or that noun, that is followed by another word than a preposition, a conjunction, `is`, `are`, `only` or `also` names something else: the `pytest` job, a `pytest` required status check, a `pytest` required dependency check. The opening line of the list item the line continues, or of an item it is nested in, may hold the label: one that ends with it, or with one of the nouns, `require` or `requires` and no colon; code spans listed after it on that line are passed over. The opening line of a continued item and the line are also read as one (`requires at least` with the span on the next line). The nearest of those lines and the line itself that names a file of requirements (a `.toml`, `.yaml`, `.yml`, `.txt`, `.cfg`, `.ini`, `.json` or `.lock` file, `setup.py`, `meson.build`, `Dockerfile` or `Makefile`; a path written with `\` is read as one written with `/`, and a declared name such as `ruamel.yaml` is none; for a span the `--baseline` report resolved, or holds as failed or ignored, neither is a name with no `/` that no file or directory of the tree has, other than `pyproject.toml`, so dropping `ruamel.yaml` from the file does not drop the claim) must name `pyproject.toml` among them, else the span is about the other file ("Runtime deps in `pixi.toml`"). The tables read are those of the dependency note on a path, in the same order (`[project].dependencies`, `[project.optional-dependencies]`, `[build-system].requires`), then each list of `[dependency-groups]` (PEP 735; an `include-group` table adds nothing by itself), named `[dependency-groups].<group>`; the note on a path or a dotted name does not read the groups. A declared name with no clause in the span is `ok`, naming the first table that declares it (`pyproject.toml declares cmake ([build-system].requires)`). With one it is `ok` when it equals that of any declaration of the name, naming that table, else `fail`, naming what is declared (`pyproject.toml requires Cython>=3.2 ([build-system].requires)`, or `numpy with no version`). They are compared as text, not as versions: blanks dropped, the clauses in any order, extras and markers left out, so `>=3.1` and `>=3.1.0` differ; names are compared as PEP 503 normalizes them, and a legacy `numpy (>=1.26)` reads as `numpy>=1.26`. An `ok` or `fail` claim carries the declaration as `dependency` (`name`, `source`, `table`). A name declared only by a URL, or by a requirement whose version is not of this shape, has no version to compare: `unresolved`, with no `dependency` field. A name no table declares: with a clause it is `unresolved` there (`pyproject.toml declares no foo`), and a bare one is no claim, since it may be a tool (`git`, `docker`). With `--baseline`, a name the baseline report resolved in the same file, or holds as failed or ignored, and that no table declares now is `unresolved` too where the text still says it is a dependency, so it is `fail_regressed`. No claim: `python` (the interpreter) and the project's own name; a span that already gave a claim (an identifier such as `mkl_devel` or `PyYAML`, a path such as `ruamel.yaml`); and, when `[project].dynamic` lists `dependencies` or `optional-dependencies`, a name the file does not declare, under `--baseline` too. A table or a list of the wrong shape declares nothing. A `pyproject.toml` that is not TOML, cannot be parsed or was not read declares nothing either, and the reason of an `unresolved` name is then that; a tree with no root `pyproject.toml` gives no claim but for a name the baseline resolved, or holds as failed or ignored.

A `toml_table` or `dependency` claim that would be `fail` is `unresolved` where one of those negation words (`not`, `no`, `never`, `without`, or a word ending in `n't`) stands anywhere before that occurrence of the span in its sentence on the same line (``Never add `[tool.black]` ``): the line may say the thing is not there. Each occurrence of a span on a line is judged so, but for a dependency the line denies at every occurrence a dependency word applies to, whose other mentions are `unresolved` too (``Never add a dependency on `numpy<2`. See `numpy<2` notes.``); a span in hidden text, such as a link title, is `unresolved` only when every occurrence in the prose is. It then carries no `dependency` field. `--baseline` makes it `fail_regressed` when it resolved there. A negation after the span or on another line is not read, and a `path` claim has no such rule.

A line that names a workflow of the tree (a code span or a link ending in
`.yml` or `.yaml` under `.github/workflows/`, a blob or tree link to
`source.url` too; a bare file name that several workflows end in is the one in
`.github/workflows/` itself, else none of them) is also checked for the Python
versions it gives. A run of versions that `py`, `Python` or `cp` starts is a
`python_versions` claim when it is a range written with a dash (`py3.12-3.14t`,
`Python 3.12–3.14`) or a list of two or more (`Python 3.12, 3.13 and 3.14`); a
single version gets no claim, `to` is no range ("moved from Python 3.11 to
3.13"), and a `cp` tag starts no range (`cp313-cp313` is the two tags of a
wheel's name). A version with no marker in front needs its dot (`30` in
"Python 3.12, 3.13, 30 min timeout" is no version), and the workflow's own
name, in a code span or a link text, is no version. What the workflow runs is
the values of every matrix key whose name holds `python` (`3.12`, `cp312` or
`py312`), the keys of `include` entries too, less a value that `exclude` takes
out of every combination of the matrix, and the `python-version` its steps set
up (`actions/setup-python`, or another action's input of that name;
`${{ matrix.<key> }}` there makes `<key>` a Python key), over its jobs and the
workflows of this tree its jobs call with `uses: ./…`. In a called workflow, a
step's `${{ inputs.<name> }}` is what the calling job passes as `<name>` in its
`with:`: a version it pins, or its own `${{ matrix.<key> }}`, which makes `<key>`
a Python key of the caller's matrix. A pre-release (`3.14.0-rc.1`, `3.14.0a1`,
`3.14-dev`) runs its minor version, and a `3.14t` value or a `cp314t` tag in
any matrix string is a free-threaded build, less a value that `exclude` takes
out. A range is `ok` when its ends are the lowest and highest version the
workflow runs (both ends written with `t`: of the free-threaded builds), a list
when each version runs, and a version written with `t` must run free-threaded;
anything else is `fail`. A range that holds for the matrices and not with the
versions setup steps pin, or with them and not for the matrices alone (a lint
or docs job on another Python), is `unresolved`, since the range may count that
job or leave it out on purpose; with no matrix version, the pins are what the
workflow runs. A matrix, an `include`, an `exclude` or a step version computed
from an expression (`${{ fromJSON(…) }}`), an `exclude` over more than 256
combinations or too large to read, a Python value that names no one version (`3.x`, `>=3.12`), a
`python-version-file` with no `python-version`, an input a called workflow
sets up Python from that its caller does not pass, a call to another
repository's workflow or to one the tree lacks, a workflow that is not valid
YAML, and a workflow with no Python version make the claim `unresolved`. Python that a job installs any other
way (a `run:` step, a container image) is not read.

A workflow job a line names is a `job` claim (#2089). A job's names are its id and its `name:` when that is plain text, matched exactly, in the `.yml` and `.yaml` files directly in `.github/workflows/`; a `name:` built from an expression (`${{ ... }}`) is not read. On a line that names one or more of those workflows (as for the Python versions above), a code span equal to a name of one of their jobs is `ok`, with the line of the id or of the `name:` (`job name in .github/workflows/ci.yml:5`). One that equals none is a claim only when it is next to the word `job` or `jobs` and has the shape of a job name (words of letters, digits, `_` and `-` joined by single blanks, so not `Test Linux Python 3.11`): `fail` (`.github/workflows/ci.yml has no job named Agent guidance`), or `unresolved` when a named workflow is not valid YAML, was not read or has a job whose `name:` is an expression, or when another workflow has a job of that name. Any other span there may be a branch, a group or a step name, and gives no claim. On a line that names no workflow, a span equal to the `name:` of a job of any workflow is `ok` when it has more than one word or is next to the word `job`, and one equal to a job's id when it is next to that word; a miss is no claim, since it may be a job of another CI system. When several workflows have the name, the reason names the first in tree order. Next to the word means right before or right after it, any case, with only blanks between, a line end inside one paragraph or list item included: ``the `X` job``, ``job `X` ``, ``job: `X` ``; a list of code spans joined by `,`, `and`, `or`, `&` or `/` counts as a whole (``the `X` and `Y` jobs``), and a table cell border, a heading, a new list item, a blank line and a fence end it. A bold name, which is a code span alone in bold as CommonMark reads it (``**`X`**``, ``__`X`__``, also with a `:` or `.` before the closing mark; an escaped `\*` or `\_` is text and opens or closes no bold), gives no `job` claim, on any line and with `--baseline` too; bold around a longer phrase (``**the `X` job**``) does not make one. With `--baseline`, a name that resolved at the baseline in the same file and matches no job now, on a line where it could have been such a claim, is `unresolved` and so `fail_regressed`: a renamed job fails on a line that names no workflow too, and in a table row without the word `job`. A name the baseline failed or ignored in the same file, on a line where it could have been such a claim but the rules above give none, is `unresolved` too, which is no new failure. A scan with no `--baseline` makes no such claim.

A pre-commit hook the guidance names in prose is a `precommit_hook` claim when the `pre-commit` adapter is on (#2086): a code span next to the word `hook` or `hooks` (next to as for `job` above: ``the `no-commit-to-branch` hook``, ``hooks `X` and `Y` ``) that has the shape of a hook id (lowercase words and digits joined by `-` or `_`). It is resolved as the hook of `pre-commit run <hook>` is: `ok` for an id or an alias of the root `.pre-commit-config.yaml`, with its line (`hook id in .pre-commit-config.yaml:5`), else `fail` (`no hook with this id or alias`, or `the repository has no .pre-commit-config.yaml` when the manifest turns the adapter on without the file; a config that is not valid YAML has no ids). When the config is in the tree and was not read (binary, over the read limit, a dangling link), both the command's claim and the prose claim are `unresolved` (`.pre-commit-config.yaml was not read (binary (a NUL byte))`). One word, with no `-` or `_`, that the config lacks (``the `install` hook``) is `unresolved`, since it may be a hook of another tool. No claim: `pre-commit`, `pre-commit-hooks` and `pre-commit-config`, which are the tool, its hooks repository and the config; a hook git itself runs (`commit-msg`, `pre-push`, the list of githooks(5)) that the config has no id for, or when the config was not read; a snake_case name (`pytest_configure`), which is an `identifier` claim already; and a span with another word between it and `hook` (`` `X` pre-commit hook``). With the adapter off there is no claim, and the place is not listed in `adapters_off`, which is for commands. `--baseline` needs no rule of its own here: a removed hook is `fail`, a new failure, and a hook that was `ok` at the baseline and is `unresolved` now (one word that was removed, or a config that is no longer read) is `fail_regressed`.

A reference link outside code is a `link` claim against the labels its own file defines (`[label]: target`, also in a block quote or a list item): a full reference `[text][label]` and a collapsed one `[label][]` are `ok` (`[label] is defined in <file>`) when the file defines the label, else `unresolved` (`no reference definition [label] in <file>`; one file does not show whether the author meant a reference, as in `[UI][console]` or `weights[i][j]`, and §4.4 gives `unresolved` to what needs a human look, so a mistyped label fails no `--fail-on fail` gate; under `--baseline` a reference that was `ok` at the baseline is `fail_regressed` once its definition is gone). Labels match case folded, with inner white space collapsed and the ends stripped; a label defined twice counts as defined, and the target of a definition written on one line (`[label]: target`) is its own claim; a definition whose destination is on the next line or whose label spans lines defines its label but gives no claim for its target. Definitions and uses are read as CommonMark reads them: a definition needs a valid destination on its line or the next (`[guide]:` followed by `# Heading` defines nothing), the text of a use may hold balanced brackets, and a label or a use may span lines. Parentheses right after a reference whose label the file defines (`[guide][ok](appendix)`) are text and give no link claim, but an inline link inside them (`[guide][ok]([details](missing.md))`) is checked. A shortcut reference (`[label]`, `[x]`, `[WIP]`), an image reference (`![alt][label]`) and a footnote (`[^1]`, also as the label of a reference, `[optional][^1]`) give no claim, nor does a definition (its destination and title included), a code span of any backtick length, indented code, a fence, an autolink or raw HTML. An inline link whose target is missing and is a label of the same file (`[guide](guide)` next to `[guide]: docs/guide.md`) is `fail` as before, and its reason ends `; [guide] is a reference definition of this file: [guide][guide]?`.

An inline link, a reference definition and a path in a code span are read outside code as CommonMark reads it, by markdown-it-py: indented code (four columns or a tab after a paragraph, also in a list item or a block quote) and a code span of any backtick length hold no `link` and no `path` claim. Only a code span of one backtick, on one line and with no backtick inside, is read as a path: `docs/x.md` is one, and the same text between two backticks, or in a span of two backticks that holds it between backticks, is none (#2245). Nor does an autolink (`<https://host/[x](docs/x.md)>` is one URI), raw HTML in a line (a tag with its attributes, `<a title="[x](docs/x.md)">`, and a comment, `<!-- [x](docs/x.md) -->`) or an HTML block, to its end as CommonMark reads it (#2246). These are found inside as many as 99 nested block quotes or 49 nested lists (markdown-it's default stops at 20 levels), the limit the skill checks read fences to; deeper than that they can be read as plain text. A bold name at the head of a list item on a line of an HTML block, or with a tag in it (`**docs/<name>/x.md**`), is no `path` claim either, and a list item's line inside an HTML block opens no code fence. A link target is read as CommonMark decodes it, its backslash escapes and character references decoded: `https\://x`, `https&#58;//x`, `https&#x3A;//x` and `https&colon;//x` are `https://x`, a link to another site with no claim (`mailto\:` is a `mailto:` link, skipped as one), and `docs/guide\.md` is `docs/guide.md`; the claim keeps the target as written. A numeric reference to NUL, to a control character other than tab, line feed, form feed and carriage return, to a surrogate, to a noncharacter or past U+10FFFF is U+FFFD, as markdown-it-py reads it in text, so `docs/a&#1;b.md` is not `docs/ab.md`. A percent escape is no Markdown escape, so `https%3A//x` is a relative path, which fails as `https:/x does not exist` when the tree lacks it (#2278).

Not checked by L0 (a follow-up): the `#fragment` of a link (`docs/x.md#setup`
is checked as `docs/x.md`; a bare `#anchor` is skipped), and HTML in Markdown
(`<a href>`, `<img src>`).

Guidance files are read with symlinks followed, the same way from a working
tree and from a commit. A guidance file that links to another guidance file is
scanned once, as the file it names.

The report lists `warnings` for guidance the manifest names but the tree lacks:
a glob with no match, an `also_scan` entry with none, an alternative of either that matches no file (§2), no guidance at all, and a
guidance file that cannot be read (a link that dangles or leaves the tree, a
binary file, a file over 2 MB), named with the reason, and for a settings file
`guidance.scan_config` names that the scan did not read. A `--static`
file that cannot be read or is not JSON exits 2; a document that fails the
`repo_static.v1` schema is not merged, and the command exits 1. `--fail-on fail` also exits 1
when any claim fails, an `also_scan` entry matches no file, a guidance file cannot be
read or listed (a directory above it cannot be searched), a Bazel build input (`BUILD`, `.bzl`, `.bazelrc`, ...)
cannot be read, no guidance file matched, the `scan.toml` read has an error, or the scan did not read the
settings file the manifest's `guidance.scan_config` names (§2) (`incomplete`). A glob that matches nothing
does not fail the gate, so a file the gate must see belongs in `also_scan`.
A tracked instruction file that `repo inspect` lists and no guidance glob or `also_scan` entry matches (local-private
`CLAUDE.local.md` excepted, and a link to a scanned file, `CLAUDE.md -> AGENTS.md`) is one more warning, `instruction file not scanned: <path> (<harnesses>)`, in tree order
after the coverage warnings. It changes no count and is no reason for `incomplete`, so `--fail-on fail` exits as before.
A file the repository leaves out on purpose (a vendored or generated rule file) takes an `[[unscanned]]` entry in `scan.toml` (see the `scan.toml` item below): its warning is dropped, and the file is kept in `scan_config.unscanned` with the entry's reason.
With `--json`, a scan that passes `--fail-on fail` carries `verdict: pass` on the
document and on every guidance-file subject, so `report summary` reads `pass`; a scan
without the flag has `verdict: null` and reads `report_only`, and a failed gate keeps
`status: failed` with `verdict: null`.
`incomplete_reasons` lists the warnings that make the scan `incomplete`, as
they appear in `warnings` and in its order (`[]` for a complete scan). The text
output prints them after the warnings, on one `incomplete: ...` line, and when
`--fail-on fail` exits 1 on an incomplete scan it prints them on stderr as
`✗ scan incomplete: ...`.
With `--json`, every warning is also a `warn` finding `scan-warning` of the subject named by the manifest `id`
(after the guidance files; there is none when the scan has no warning, no `referenced_unscanned` note, no unused or redundant
`[[ignore]]` entry and no unused or stale `[[unscanned]]` entry), located at the file it is about: the
`.dokimi/scan.toml` of a settings error, the manifest of a glob or `also_scan` entry, or an alternative of one, with no match or of a `guidance.scan_config` the scan did not read, the guidance or
build file that was not scanned, the `scan.toml`, `scan.yaml` or `scan.yml` that is not read. A manifest outside the tree, or the built-in default, is no file: those findings have none.

A doc the guidance sends the reader to is checked only when the manifest scans it. The report's
`referenced_unscanned` lists each tracked Markdown (`.md`) file that a resolved path claim or a resolved Markdown link
claim of a scanned file (`kind` `path` or `link`, status `ok`) names exactly and that the scan does not read (no file `guidance.globs` or `also_scan` matches is it or a link
to it), with the
claims that name it: `[{"file": "ci/README.md", "named_by": ["AGENTS.md:3"]}]`, sorted by file, then by file and
line. It is one hop (a listed file's own references are not followed). A link to an anchor of another doc
(`CONTRIBUTING.md#build`) names that doc; a link to a directory, to an anchor of its own file, or to a file that is
not Markdown names nothing. A claim that is ignored, unresolved or
failed, or a bare-name or suffix match (`ok_basename`, `ok_suffix`), names nothing to list. A changelog fragment of a
declared fragment directory (see `--baseline FILE` below), which a release deletes, is not listed; a doc kept in that
directory, such as its `README.md`, still is (#2112). The list is `[]` when
there is none, and it changes no count, status, warning, `incomplete` or exit code: `--fail-on fail` does not read
it. The text output prints one line after `claims:`, `named by the guidance, not scanned: ci/README.md
(AGENTS.md:3); list it under guidance.also_scan to check it` (at most three claims per file, then `, ...`), and
`report summary` shows the same text as an `info` finding `referenced-unscanned` of the subject named by the manifest
`id`, at the manifest (none outside the tree). To act on it, list the file
under `guidance.also_scan`; leave out one whose paths are old on purpose (a changelog).
Each entry also carries `counts`, the claims the doc gives when scanned as an `also_scan` doc with the same `scan.toml` settings
(`{"ok": 0, "unresolved": 0, "fail": 1, "total": 1}`, the shape of a `by_file` entry; absent for a doc that cannot be read).
They are in no total: `counts`, `by_file`, `by_kind`, `claims` and the exit code read only the files the scan reads. A doc whose
`counts.total` is 0 has nothing to check: it stays in the list and leaves the text line and the `referenced-unscanned` finding.
A doc an `[[unscanned]]` entry of `scan.toml` matches (#1753) carries `acknowledged`, the entry's reason, and leaves the text line
and the finding too; the text output prints `acknowledged in .github/dokimi/scan.toml, not scanned: CHANGELOG.md` instead, one
line for every file the entries matched. An entry that matched only docs of the list that now give no `fail` and no open
`unresolved` claim (an `unresolved_ignored` one is settled) is an `info` finding `stale_unscanned`, `[[unscanned]] entry
CHANGELOG.md: the doc now scans clean (12 ok, 0 unresolved, 0 fail); drop the entry or list it under guidance.also_scan`, and an
entry that matched no file is an `info` finding `unused_unscanned`, `[[unscanned]] entry docs/gone.md matched no file; remove
it or fix its path`; both are at `scan_config.source` and the line of the entry's header, on the subject named by the manifest
`id`. None of these changes a count, status, `incomplete` or exit code. Checking the listed docs reads each once more, one hop.

Statuses are those of §4.4. Only `fail` counts against the guidance;
`unresolved` needs a human look.
Dead links name the missing target. A literal YAML, TOML, CFG or INI configuration
path with a directory component also fails when the snapshot lacks its parent,
unless it has two or more directories and the first is absent too (a sibling
repository's file or a placeholder stays `unresolved`).
For one release, `--fail-on-fail` accepts the same gate and warns on stderr.

**A gate any repository can adopt (#851).** Three things keep `--fail-on fail` from failing on noise
the repository cannot fix:

- A bare identifier (`` `mkl_random` ``, `` `PyArray_Resize` ``) the tracked non-doc files lack is
  `unresolved_identifier`, not `fail`: it may be an external API, a sibling package or a builtin. A
  name that is the stem of a tracked file (`` `bench_fftnd` `` for `bench_fftnd.py`) is `ok_stem`. So is a name that is the last segment of a directory of the tree, one that holds a tracked file (a doc file too) or an ancestor of one (`` `onemkl_gemv` `` for `examples/pybind11/onemkl_gemv/`, `` `pybind11` `` too), with the reason `` `onemkl_gemv` names the directory examples/pybind11/onemkl_gemv `` naming the first such directory in sorted order (#2107); a file stem is read first, a `::` or dotted name is not settled this way, and, as for a bare file name, a rename of the directory is not seen without a baseline. A
  name that is a builtin of the running Python (`dir(builtins)`: `` `ImportError` ``, `` `TypeError` ``) is
  `ok_builtin`, with either `identifiers` setting, so an `[[ignore]]` entry for it matches nothing
  (`hits: 0`); a misspelt one, or a builtin newer than the running Python, keeps its verdict.
  Besides the shapes listed next, a code span is an identifier when it is a CamelCase name whose leading acronym holds digits after its first capital and ends at the capital that starts a word of two or more lowercase letters (`` `UTF8String` ``, `` `HTTP2Server` ``, `` `X509Name` ``; #2138), while `` `MP3s` ``, `` `UTF8s` `` and `` `X86` `` are plain text; or a lowercase-first word with a capital after one or more leading underscores (`` `_fooBar` ``, `` `__getItem` ``; #2139), while `` `fooBar` `` is plain text.
  A code span is an identifier when it has one of these shapes: `a::b` (`` `std::vector` ``); SCREAMING_CASE, a capital and three or more capitals, digits or underscores (`` `MKL_THREADS` ``); snake_case, which may hold digits and start with underscores (`` `fft_2d` ``, `` `_check_alignment` ``); CamelCase, a capital, then a lowercase letter before another capital (`` `McCabe` ``, `` `MKLRandomState` ``), or a run of three or more capitals whose last capital starts a word of two or more lowercase letters, then letters or digits (`` `MKLMemory` ``, `` `HTTPServer` ``, `` `IOError` ``), while a plural acronym (`` `CPUs` ``, `` `URLs` ``, `` `TODOs` ``) is plain text. After one or more leading underscores, a SCREAMING_CASE name (`` `_FFT_PRIVATE` ``, `` `__MKL_X__` ``) or a capital-first word with a lowercase letter (`` `_Fft` ``, `` `__Fft2D` ``) is one too; `` `_A` `` and `` `_ABC` `` are not. A missing ALL_CAPS name, with or without leading underscores, is `unresolved`.
  A name with `*` wildcards (`` `time_*` ``, `` `test_*` ``, `` `NPY_*` ``, `` `*_impl` ``), with a word character beside each `*`, no `**`, and an identifier shape once each `*` is `a` or each is `A`, is an identifier claim on the pattern: `ok` when a word of the tracked non-doc files matches it, each `*` standing for one or more characters (`time_` alone does not match `time_*`), and its reason names the first such word in sorted order (`` `time_*` matches `time_fft` in tracked non-doc files ``); else `unresolved` when the pattern is ALL_CAPS once each `*` is `A`, else `fail` (`` `time_*` not found in tracked non-doc files (no word matches it) ``), which the default `identifiers = "unresolved"` makes `unresolved_identifier`, as for a bare name. A span whose only `*` is its first character and is followed by a letter (`` `*app_name` ``, `` `*log_dir` ``) is a C pointer or a dereference, not a pattern, and gives no claim; a leading `*` before `_` (`` `*_impl` ``) stays a pattern. A `*` with a word character on both sides, the one before it not `_` (`` `batch_size*num_gpus` ``, `` `MAX_SIZE*2` ``, `` `get*Name` ``), is a product and gives no claim; `` `get_*_name` `` stays a pattern. A pattern with a lone trailing `*` after a letter or digit (`` `my_struct_t*` ``) is also read as a C pointer type: when no word matches it but the name without the `*` is a word of those files, it is `ok`. A pattern no word matches but that matches the name of a tracked non-doc file without its extension (`` `bench_*` `` for `bench/bench_fftnd.py`) is `ok_stem`, as the bare name is, naming the first such stem in sorted order. `*` alone, `* x` and a path-like span (`tests/test_*.py`) keep the other rules. A qualified pattern (`` `ns::Foo*` ``) is matched on its last segment, as a qualified bare name is, and the claim keeps the full text. The match is looked up in every tracked non-doc file, not first in a file the same line names.
  A call span (`` `is_patched()` ``, `` `get_version(x, y)` ``) is the identifier claim of its name (a parenthesis inside a quoted argument, `` `get_version(")", x)` ``, is not counted); a span with text after the closing parenthesis or unbalanced parentheses gives no claim.
  A name with a `{a,b}` brace (`` `run_{fast,slow}` ``, `` `run_{fast, slow}()` ``, `` `ns::{run_fast,run_slow}` ``, blanks inside the brace dropped as in a path) is one identifier claim whose text is the name as written: each alternative is judged as that name alone would be, a file stem, a directory and a builtin included, and it is `ok` when every alternative is, else it has the status of the first `fail`, or with none of the first that is not `ok`, with that alternative named in the reason (`` run_slow: `run_slow` not found in tracked non-doc files ``), so the default `identifiers = "unresolved"` makes it `unresolved_identifier`, as a bare name. It gives no claim when an alternative is no identifier or names a convention (`snake_case`), when the brace is the whole span (`` `{foo_bar, baz_qux}` ``, a set or a destructuring in code) and past 16 alternatives.
  A bare name of the CPython C API shape (`^_?(?:Py(?:_[A-Za-z]|[A-Z])|PY_[A-Za-z])\w*$`: `PyDict_GetItemRef`, `Py_INCREF`, `PY_SSIZE_T_CLEAN`) that a stem, a directory or a builtin does not settle and that is a word of a `.h` file under the running Python's include directory (`sysconfig.get_path("include")`) is `ok_builtin` too, with the same precedence and the header in its reason (`` `PyDict_GetItemRef` is declared by the CPython headers (dictobject.h) ``, the first such header in sorted order, relative to the include directory) (#1875). The headers are read once per scan, and only when such a claim needs them. The verdict depends on the running Python, as for a builtin: `PyDict_GetItemRef` is new in 3.13, so a scan on 3.12 keeps its verdict. A misspelt name (`PyDict_GetItemRaf`), a name no CPython header declares (NumPy's `PyArray_Resize`) and a dotted or `::` name keep their verdict. With no include directory, one with no `Python.h` (a distribution Python without its `-dev` package), or a header directory or file that cannot be read, every such claim keeps its verdict and `scan_config.warnings` and `warnings` say so once, naming the include directory (`CPython headers not read: <dir> has no Python.h, so a C API name keeps its verdict`); the warning does not make the scan `incomplete`.
  A doc file, whose words the identifier check does not read, is one whose name ends in `.md`, `.rst`, `.txt` or `.adoc`, except a build or dependency file with such a suffix, which is read as code (#2104): `CMakeLists.txt`, `meson_options.txt`, a name that starts with `requirements` (`requirements-dev.txt`), and a `.txt` file whose name ends with `requirements.txt`, in any case (`dev-requirements.txt`, `ci/test-requirements.txt`; a name alone cannot tell `docs/system-requirements.txt` from a pip file, so it is read as code), starts with `constraints` (`constraints.txt`) or that sits in a directory named `requirements` (`requirements/base.txt`). Any other `.txt` file (`LICENSE.txt`, `NOTES.txt`) and a `.md` file such as `docs/system-requirements.md` stay docs.
  A dotted name of Python names (`` `pkg.is_patched` ``, `` `pkg.sub.is_patched()` ``, with a call's argument list dropped as above) whose first segment is a package or module at the root of the tree (a tracked `<first>/__init__.py` or `<first>.py`), or else a subpackage or module (`<base>/<first>/__init__.py`, or `<base>/<first>` with `.py`, `.pyi` or `.pyx`) at the nearest base of the guidance file's directory and those above it that is itself inside a package (a tracked `<base>/__init__.py`), is an identifier claim whose text is the name without the argument list. A `{a,b}` brace in it (`` `pkg.interfaces.{numpy_fft, scipy_fft}` ``, blanks around a comma or inside the braces allowed) is read as alternatives, as a path brace is: one claim, `ok` when every alternative is, else the first failing alternative's status with that alternative named in the reason; when one alternative gives no claim, the span gives none. A nested guidance file names the modules of its own package relative to it, as its paths are: `sub.mod.Thing` in `pkg/AGENTS.md` is read at `pkg/`, and a reason that does not name a file of the tree ends with the module part's file (`; the module part is pkg/sub/mod.py`); a directory of loose scripts with no `__init__.py` is no base, and a module below the file's directory (`_utils.x` for `benchmarks/benchmarks/_utils.py` in `benchmarks/README.md`) is not looked for. A relative name that is not `ok` at its base is `unresolved` when another tracked package or module of its first segment, at another directory, holds it as the rules below read it (`testing.with_requires` in `pkg/tests/AGENTS.md`, with `with_requires` in `pkg/tests/third_party/cupy/testing/` and not in `pkg/tests/testing/`), and the reason names that one (`` `testing` may be pkg/tests/third_party/cupy/testing/, which has it ``). So is one whose first segment is a module of the standard library or a declared dependency, which a sibling may only shadow (`logging.getLogger` in `pkg/AGENTS.md` next to `pkg/logging.py`, which lacks `getLogger`); its reason ends `` `logging` may be the standard library module `` or `` `requests` may be the declared dependency requests ``. The module part is resolved segment by segment: while the current one is a package, the next is a subpackage (`pkg/sub/__init__.py`, or a tracked directory `pkg/sub/` with no `__init__.py`) or a module (`pkg/sub.py`, `pkg/sub.pyi` or `pkg/sub.pyx`), and the segments after a module are attributes. A name the tree holds whole as a module or package is `ok`. A segment after a package that is no module, and is not the last, is a module part the tree lacks unless one of these holds (#2132): the package's own files have it as a word (its `__init__.py` and the non-doc files under its directory, so a class, a re-exported name, a `.pyx` or a C source there), or any tracked non-doc file has it when the scope of the package is open or the package is reached through a link (both below); a build rule anywhere in the tree declares the module; or a `.gitignore` rule ignores its file (`pkg/_version.py`) or package directory, or a build file declares that file as an output, as for a path claim. A word that only comments have does not count (#2142). The build rules read are, for the whole name (`pkg._ext`), a call of `Extension` or of any name that ends in it (`Pybind11Extension`) and of cffi's `set_source` in a tracked `.py` file, by their first argument or `name=`, the `name` of a `[[tool.setuptools.ext-modules]]` table and the `module-name` of `[tool.maturin]` in the root `pyproject.toml`, and an `[extension=pkg._ext]` section of the root `setup.cfg`; and, for the last part alone (`_ext`, whichever package it is put in), numpy.distutils' `add_extension`, an `Extension` in a file that passes `ext_package`, or in any `.py` file when a `setup.py` passes it (the keyword, or the string `"ext_package"` as a key of a dict, a subscript or `setdefault`; a comment, a docstring, a message or a value that only mentions it does not count), Meson's `extension_module` (the escapes of its name decoded, as Meson reads them: `'\x5fext'` is `_ext`), and in `CMakeLists.txt` and `*.cmake` `pybind11_add_module`, `nanobind_add_module`, `Python_add_library` (also `Python2_`, `Python3_`), `python_add_module`, `add_cython_target`, `add_python_extension`, `python_extension_module`, `add_library(<name> MODULE ...)` and the `OUTPUT_NAME` of a target. When such a call's name is no literal string (an f-string, a variable, `${target}`), an `OUTPUT_NAME` is computed (`${name}`, `@name@`), or a Python build file cannot be parsed (a build file is a `setup.py`, or a `.py` file that names `setuptools` or a `setuptools_*` package, `distutils`, `Cython`, `cythonize`, `pythran`, `cpp_extension`, `setup_helpers`, `skbuild` or `cffi`), a segment that is a word of the code of that file, of a `setup.py` for a Python file, or of any Meson or CMake file for those, is `unresolved`, with the file in the reason. Any other module part is `fail`, with the two paths tried and up to three files that have the word, or the comment that does (`` pkg/gone.py or pkg/gone/__init__.py not in the tree; `gone` is in vendor/x.py ``): a source outside the package that spells the name (`PYBIND11_MODULE(_ext, m)` in `src/ext.c`) declares nothing, so a tree whose build uses a rule not listed here names its module in an `[[ignore]]` entry. Otherwise the last segment is checked as a bare name is, whatever its shape: `ok` when a tracked non-doc file has it, `unresolved` when it is ALL_CAPS and none has it, else `fail`. An `ok` is then scoped to the module part: the segment right after it, the module's or package's own attribute, must be a word of the module's files (`pkg/core.py`, `.pyi`, `.pyx` and `.pxd`), or of the package's `__init__.py`, else of any non-doc file under the package directory (a name `__init__.py` takes with `import *` or from a subpackage), and the reason names those files (`` `Widget` in pkg/core.py ``). A word only files outside the scope have is `fail`, with a reason that says `not found in tracked non-doc files` of the module or package and names up to three files that have it, so the `identifiers` policy treats it as a name no tracked file has. The scope does not apply to the last segment after a package and a segment accepted above (`pkg._ext.func`, where `_ext` is an extension the tree only builds), nor to the segments after the module's own attribute (`pkg.core.Widget.method`, a method perhaps inherited), nor to a package reached through a link to a directory: those keep the check of the last segment alone, as does a scope that may have attributes defined elsewhere: a file of it with a module `__getattr__` (defined in the module's own scope, at the top level or under an `if` or `try`; a class's method or a function's inner function is none), a module's file with `import *`, or a package's file with `import *` from a module that is no file under the package (`from ._core import *` with no `pkg/_core.py`, an extension the tree builds from `src/core.cpp`). A first segment that is a declared dependency is `unresolved` (see the declared-dependency paragraph of the path claims), and its note ends `so this is likely a name in that package`; one whose last segment is a common file extension (`gunicorn.conf`, `gunicorn.service`) gives no claim. Any other first segment (`github.head_ref`, `os.path.join`), a package under `src/`, and a segment that is not a Python name (`pkg-x.y`, `pkg..x`, `pkg.`) give no claim, except a typo: a first segment one edit (a character inserted, deleted or replaced, or two neighbours swapped) from a package or module at the root, from a subpackage or module at a base a relative name of the file is read at (`modle.Thing` in `pkg/sub/AGENTS.md`, next to `pkg/sub/model.py`; #2134) or from a declared dependency (`pgk.core.run`, `numpyy.fft`) is `fail` when a later segment bears the near name out (a module of the near package, a word of the files of the package or module, or, for a dependency, a non-doc file of the tree that spells `numpy.fft`, a scan report excepted; `api.example` next to `app.py` is prose and gives no claim), with a reason that says `not found in tracked non-doc files` and names the near name (``did you mean `pkg`?``, ``did you mean `model` in pkg/sub/?``, `did you mean the declared dependency numpy?`; the root is tried first, then the nearest base), so the default `identifiers = "unresolved"` makes it `unresolved_identifier`; a first segment of two characters or fewer (`np`), one of the standard library (`json`) and one that is a word of the tracked non-doc files (an alias) is no typo. Each segment is read with `str.isidentifier()`, so a non-ASCII name (`pkg.café_name`) is a claim. A dotted name that starts at a package, or at a base inside one, is not a bare name: the default `identifiers = "unresolved"` leaves its `fail` as `fail`; one that starts at a top-level module (`app.log` next to `app.py`) is demoted to `unresolved_identifier` as a bare name is. And a tracked file whose name without extension is the dotted text (`examples/pkg.gone.name.json`) does not make it `ok_stem`.
  Paths, links, scripts and labels still fail when the tree lacks them. The identifier check does not read dokimi's own files as code: everything under `.dokimi/`, `.github/dokimi/scan.toml` (that file alone: the other files of `.github/dokimi/` are read), the manifest (in a working tree or a pinned `<dir>@<rev>`: with `--manifest-file`, the path the tree lists for that file, which a pinned commit finds under `<dir>` and a link there is followed; a `--manifest-file` outside the tree or one the commit does not list leaves nothing out), and any `repo_readiness.v1` report in the tree (the `--out` file, the `--json` document, a baseline), so a name only they hold is not found.
- `.github/dokimi/scan.toml` or `.dokimi/scan.toml` in the tree is the repository's own setting; the scan reads the first of the two that the tree lists, in that order, and `scan_config.source` names it. Neither file is required, unless the manifest's `guidance.scan_config` names one (§2): a scan that did not read that one is `incomplete`. When the tree lists both, the scan reads `.github/dokimi/scan.toml`, ignores the other, and says so in `scan_config.warnings` and in `warnings`; this warning does not make the scan `incomplete`. A file with an error is not replaced by the other one. A `scan.toml`, `scan.yaml` or `scan.yml` that the tree lists in `dokimi/`, `.dokimi/`, `.github/dokimi/` or `.github/` (not the two read paths) is never read: it is named in `scan_config.warnings` and in `warnings` as not read, the check is on the path alone (so a fixture there warns: move or rename it), and the warning does not make the scan `incomplete`. `identifiers = "fail"` restores
  failing on a missing identifier. Each `[[ignore]]` entry (`pattern`, an fnmatch on the claim text;
  optional `kind`; a required `reason`) turns a matching claim that is not `ok`, or is `ok_comment`, into
  `unresolved_ignored`. That claim stays in the `unresolved` class; `counts`, `by_file`, `by_kind`,
  `by_source` and `summary.claims` of the `--json` document add `ignored`, how many of the `unresolved`
  claims are `unresolved_ignored` (absent when none is), the console line reads
  `unresolved 2 (1 ignored)` and `report summary` shows `claims.ignored 1`, so `unresolved` minus
  `ignored` is what is still open. The report's `scan_config` block lists each entry with its hit count, and a
  file with any error (bad TOML, an unknown key, also inside an `[[ignore]]`, an `[[ignore]]` without a
  `reason`, a non-list `ignore`) is a warning that discards every setting in it and keeps the defaults, and
  makes the scan `incomplete`, so `--fail-on fail` exits 1 until the file is fixed. An ignore applies to the claims of
  `--static` too, after they are merged; the identifier setting applies to the scan's own claims.
  Each `[[unscanned]]` entry (`path`, an fnmatch on the tree path, where `*` also matches `/`; a required `reason`) acknowledges
  a file the scan does not read on purpose (#1753): a doc of `referenced_unscanned` or an instruction file of the
  `instruction file not scanned` warning. A file counts for the first entry that matches it. An entry without a `reason`, a
  `path` that is not a non-empty string, an unknown key in an entry or a non-list `unscanned` is an error of the file, as for
  `[[ignore]]`. The `scan_config` block lists each entry as `unscanned[]`, with `path`, `reason`, `line` (of its header, null
  when the headers do not map one to one to the entries) and `matched` (the listed docs, then the instruction files, it
  acknowledges), and the `settings:` line counts them (`1 [[unscanned]] entry`). What the entry does to the list, the text
  output and the findings is in the `referenced_unscanned` paragraph above.
  `gitignored = "unresolved"` (the default) leaves a claim a tracked `.gitignore` ignores `unresolved`;
  `gitignored = "ignore"` makes each such claim `unresolved_ignored`, so one line settles every
  gitignored name. Its reason begins with `ignored by` and the path of the file that was read (`.dokimi/scan.toml` or `.github/dokimi/scan.toml`), names the rule by file, line and pattern (`.gitignore:1`, `.asv/`) and ends with `was:` and the earlier reason. A claim a `.gitignore` rule made `unresolved` carries the rule as `gitignore` in the report. An `[[ignore]]`
  entry that also matches a claim is applied first, and a claim counts for that rule only. The `scan_config`
  block lists `gitignored` and `gitignored_hits`. A `fail` claim and an `unresolved` claim no `.gitignore`
  rule matches (a build output the tree merely lacks) are not touched. Any other value is an error, as for
  `identifiers`. An `[[ignore]]` entry that matched no claim is an `info` finding `unused_ignore`, and with
  `gitignored = "ignore"`, `generated = "ignore"` or `dependencies = "ignore"` an entry whose matched claims those settings would all settle anyway is an `info` finding
  `redundant_ignore`, whose message names the setting and its rule (`only matches claims that generated = "ignore" settles (meson.build:2 (`custom_target` `gen`)); remove it`); both are at `scan_config.source` and the line of the entry's `[[ignore]]` header (no line when
  the file's headers do not map one to one to its entries), on the subject named by the manifest `id`. They change no
  count, verdict or exit code, and `scan_config.ignore[]` adds `line`, `redundant`, `gitignore` and `settled_by` to `hits`: `settled_by` is `null` for an entry that is needed or matched nothing, else `{"setting": "gitignored" | "generated" | "dependencies", "rule": ...}` for the setting that settles its first matched claim, by the order `gitignored`, `generated`, `dependencies` (`rule`: the `.gitignore` rule, the build rule, or `numpy (pyproject.toml)` for a dependency); an entry whose matches are settled by different settings is still redundant and names the first one's. An entry still applies first, so the claim stays its own and `*_hits` do not count it. A rule that is not anchored, such as `.asv/` or `*.cxx`, matches at every directory, so it
  explains a missing path only when the directory above the segment it matched is the root or a directory of the
  tree (`pkg/core/mod.cxx` with `pkg/core/` present, `build/`, `build/lib.linux-x86_64/`); a path under a directory the tree
  lacks (`pkg/legacy/old.cxx`, `docs/build/`) carries no rule and keeps the status and reason it has without one. A glob is
  judged at its literal directory prefix (`dpctl/**/*.cxx` at `dpctl/`), at the same base the rule is read from: a directory that exists only at another base does not count. Opting in accepts one loss: an unanchored rule also
  matches a wrong base directory that exists (`libsyclinterface/build/` for `build/`). An anchored rule such as
  `doc/reference/generated/` does not match a misspelled path, which keeps its own status, and still matches below a missing parent.
  `generated = "unresolved"` (the default) leaves a claim a tracked build file declares as an output `unresolved`; `generated = "ignore"` makes each such claim `unresolved_ignored`, so one line settles every generated name. Its reason begins with `ignored by` and the path of the `scan.toml` read, names the build rule by file, line and rule (`meson.build:146`, `custom_target`) and ends with `was:` and the earlier reason. A claim a build rule made `unresolved` carries the rule as `generated` in the report (see the `.gitignore` paragraph of the path claims for what is read). An `[[ignore]]` entry that also matches a claim is applied first, and a claim counts for that rule only; a claim that a `.gitignore` rule and a build rule both cover is counted by `gitignored = "ignore"` when it is set, else by `generated = "ignore"`. The `scan_config` block lists `generated` and `generated_hits`. Any other value is an error, as for `gitignored`.
  `dependencies = "unresolved"` (the default) leaves a path that starts with a declared dependency, or a dotted name whose first segment is one, `unresolved`, with the note;
  `dependencies = "ignore"` makes each such claim `unresolved_ignored`, with a reason that begins `ignored by` and the path of the `scan.toml` read,
  names the dependency and `pyproject.toml`, and ends with `was:` and the earlier reason. The `scan_config` block lists
  `dependencies` and `dependencies_hits`. An `[[ignore]]` entry that also matches a claim is applied first, and a claim counts for
  that rule only. A `fail` claim is not touched, and any other value is an error, as for `identifiers`.
  A setting that is off and would settle an `unresolved` claim is named (#1874): for each of `gitignored`, `generated` and `dependencies` that is `"unresolved"`, the `scan_config` block counts in `gitignored_open`, `generated_open` and `dependencies_open` the claims that carry its rule (`gitignore`, `generated`, `dependency`) and that it would make `unresolved_ignored`; the keys are 0 for a setting that is on, and `*_hits` keep counting only a setting that is on. A claim an `[[ignore]]` entry settles is counted in neither, and a claim two rules cover is counted once, under the setting that would settle it by the order `gitignored`, `generated`, `dependencies`. When any count is above 0 the text output prints one line after `claims:`, `unresolved and settled by a scan.toml setting that is off: 1 gitignored (gitignored = "ignore"), 1 in a declared dependency (dependencies = "ignore"), 1 generated by a build rule (generated = "ignore")` (only the settings with a count, in that order), and `report summary` shows the same text as an `info` finding `settings-hint` of the subject named by the manifest `id`, at the manifest (none outside the tree). No status, count, `incomplete` or exit code changes.
  The settings the scan applied are named (#1858), so a `scan.toml` at a path the scan does not read is visible: the text output prints `settings: .github/dokimi/scan.toml (identifiers fail, gitignored ignore, 2 [[ignore]] entries)` as its first line after `claims:` (`print_scan_text`), and `report summary` shows the same text as an `info` finding `settings` of the subject named by the manifest `id`, at `scan_config.source` (at the manifest when no file was read, and none outside the tree). The line lists the settings the file sets to a value other than the default, in the order `identifiers fail`, `gitignored ignore`, `generated ignore`, `dependencies ignore`, then `N [[ignore]] entries` (`1 [[ignore]] entry`); a file that sets only default values reads `(defaults)`, and a file with an error `(not applied: 1 error)`, since an error discards every setting. A scan that read no file says `settings: none (defaults)`. When both files exist the line names the one that is read and does not repeat the warning that says the other is not. The finding is made for every report whose `scan_config` is a dict and for none other (an older report). It changes no status, count, `incomplete` or exit code: a gate that passes without the file still passes, and the line is how a reader sees it. The `summary` of the `repo scan` output repeats both lines without their prefix as `settings` and `settings_off` (only when a count is above 0), so the check row of `report summary` names them when the findings table is cut off. It also holds `head`, the first 12 characters of `repo.head` with `+dirty` when `repo.dirty` is true (`09fa1499f60d+dirty`), so the row names the commit a working tree was at; the key is left out when `repo.head` is null.
- An `ok_basename` claim (a bare name that names some file) and an `ok_suffix` claim (a path found only below a
  directory the text does not name) stay in the `ok` class, but a gate without `--baseline` does not protect them: deleting or
  moving the file leaves the claim `ok` or turns it `unresolved`, never `fail`. With `--baseline` (below) it protects them in part:
  a claim whose file is renamed or deleted, so that it is `unresolved` now, is `fail_regressed`, and so is one that several files
  held at the baseline whose matched file is deleted while another file still has the name; a claim that had one match and whose
  file moves to another directory under the same name stays `ok_basename`, since a moved file is the same file. `counts`, `by_file`, `by_kind`,
  `by_source` and `summary.claims` of the `--json` document add `basename` and `suffix`, how many of the `ok`
  claims are `ok_basename` and `ok_suffix` (each absent when none is). The console line reads
  `ok 2 (1 by bare name)`, or `ok 5 (3 by bare name, 2 by suffix)` with both, and `report summary` shows
  `claims.basename 1`. The job summary of `repo-eval.yml` lists these claims (file, line, the claim, its status
  and the file it matched) in a collapsed `<details>` block, and shows none when there are none; its heading ends
  `(the gate cannot see them moved)` for a scan without a baseline and says what the gate fails for one with it; the same
  rows are the `by_name` list of the check in `report summary --format json`. A guidance file the gate must
  protect names its paths from the repository root. Verdicts, the other counts and exit codes do not change.
- An identifier the tracked non-doc files spell only in comments (#1863) is `ok_comment`, with the file and line of the
  first such comment in its `why` (`` `sibling_pkg` found only in a comment, .github/workflows/ci.yml:3 ``), so its
  verdict is seen to hang on a comment. A comment is read by the file's suffix, without a lexer: in a C-family file
  (`.c`, `.h`, `.cc`, `.cpp`, `.cxx`, `.hpp`, `.hh`, `.hxx`, `.cu`, `.cuh`, `.ipp`, `.tpp`, `.inl`, `.cl`, `.java`, `.js`, `.ts`, `.go`, `.rs`,
  `.kt`, `.swift`, `.css`) a line whose first non-blank characters are `//` and the text of a `/* */` block (an unclosed
  one runs to the end of the file; a block comment of a `.rs`, `.kt` or `.swift` file nests, so it ends at the `*/` that balances its first `/*`), and `#` starts no comment (`#define`, `#include` are code); in any other file a line
  whose first non-blank character is `#`. A comment after code on its line (`x = 1  # name`) counts as code, and so does a `//` after code in a C-family file, with a `/*` in it opening no block. A `/*` in a string, a character literal, a C++ raw string (`R"(...)"`, `R"x(...)x"`, also with a `u8`, `u`, `U` or `L` prefix) or, in a `.rs` file, a Rust raw string (`r#"..."#`, also with a `b` or `c` prefix; it ends at its quote and as many `#` as it opened with) opens no block, and in a `.rs` file a character literal holds one character or one escape, so the `'a` of a lifetime opens none; in a `.go` file a raw string (`` `...` ``, which has no escape and may run over lines) holds none either, nor does a text block or multi-line string (`"""..."""`) in a `.java`, `.kt` or `.swift` file, or a Swift string opened with `#"` or `#"""` (it ends at its quote and as many `#`); in a `.js` or `.ts` file a `'...'` string of any length and a template literal `` `...` `` (which may run over lines, and holds a template in a `${...}` to two levels) hold none either, so `'./dist/*.js'` hides nothing; a regex literal after an operator, an opening bracket, `return` or at a line's start (`/"/`) opens no string. The
  claim stays in the `ok` class: `counts`, `by_file`, `by_kind`, `by_source` and `summary.claims` add `comment`, how
  many of the `ok` claims are `ok_comment` (absent when none is), and the console line reads
  `ok 5 (1 only in a comment)`. An `[[ignore]]` entry that matches an `ok_comment` claim counts a hit, is needed (never
  `redundant`, never `unused_ignore`) and makes the claim `unresolved_ignored` with its reason, so an entry that
  declares a name external stays in use and the claim stays settled when the comment goes. Any other `ok_*` claim
  still skips the entries. No `fail` count or exit code changes.
- A C++ qualified name `a::b` (`` `sycl::handler::host_task` ``) is checked by its last segment, as a bare name is
  (#2106). When that check fails and its first segment is no namespace that the code of the tracked C and C++ files
  (`.c`, `.h`, `.cc`, `.cpp`, `.cxx`, `.hpp`, `.hh`, `.hxx`, `.cu`, `.cuh`, `.ipp`, `.tpp`, `.inl`, comments left out)
  declares, the claim is `unresolved`, its `why` ending ``; `sycl` is no namespace the tracked C/C++ files declare, so it
  is likely a name of another library``, under either `identifiers` setting. A declaration is `namespace a {`,
  `inline namespace a {`, `namespace a::b {` (its first segment `a`) or an alias `namespace a = ...;`, with an attribute
  before the name (`namespace [[deprecated]] a {`) or a word, with its parenthesised arguments, after it
  (`namespace std _GLIBCXX_VISIBILITY(default) {`, `namespace a __attribute__((...)) {`). A class, struct, union or enum
  (`class A {`, `struct A;`, `enum class A : int {`, also with an attribute or an upper-case export macro before the
  name) is a scope of the tree too, so `A::typo` keeps its check; in a Rust file so is a `mod`, `struct`, `enum` or
  `trait`, also as a raw identifier `mod r#config` (`config::typo` for `mod config`, but `mycrate::config::typo` is `unresolved` as long as `mycrate`, the crate's own
  name, is no scope it declares). `using namespace a;`
  declares nothing, and neither does a string, raw string (a Rust `r#"..."#` too) or character literal, or a `//` comment (also one after code), that spells one; the `'` of a digit separator (`1'000`) opens no character literal. A name whose last segment is found stays `ok`, and one whose first segment is a namespace of the tree
  keeps the check of a bare name (`toy::keep_alvie` fails with `identifiers = "fail"` when the tree declares
  `namespace toy`). So a typo in the first segment (`dptcl::utils::keep`) is `unresolved`, not `fail`, and in a tree with
  no C or C++ file every such name not found is `unresolved`. No setting settles it; an `[[ignore]]` entry does.
- `--baseline FILE` reads an earlier report (`--out`, or the `--json` document); `--baseline baseline:NAME` reads the
  `repo_readiness.v1` report of the run a [runs baseline](runs.md#reading-a-baseline-baselinename) points to. A `fail` claim that
  report also fails, matched by file, kind and text and not by line, is `baselined` (once per claim the baseline holds), and the gate
  counts only the rest. A key the baseline fails n times covers n claims; a repeat beyond that is new. A claim that resolved at the baseline (`ok`, `ok_basename`, `ok_suffix` or any other `ok_*`), matched the same way by file, kind and text, and is `unresolved` now (a path under a renamed or deleted directory, a bare name whose file was renamed or deleted) is `fail_regressed`: a new failure that `new` counts and the gate fails on, once per claim the baseline resolved, with the baseline's reason in its `why`. A claim still `unresolved` that the baseline holds as `fail_regressed` is `fail_regressed` and `baselined` (`known`), as for any other failure the baseline holds. A claim turned `fail_regressed` because it is `unresolved` now keeps the baseline's `match` of its occurrence, so deleting a bare name's other files and restoring only one of them still fails while the meant file is gone. A claim of the baseline that carries a `match` (the file or directory a path, `script_path`, `pytest_path`, `pytest_module` or `cmake_src` claim resolved to: the nearest match of a bare name, the path itself, the nearest match of an `ok_suffix`, the copy of a `pytest_module` nearest the guidance file of those at an import root, else of all), matched the same way (the n-th claim of a key in both reports, whatever the status of the claims before it), whose `match` the tree no longer holds (neither a tracked file, a directory of one or a submodule's directory, nor a path below a tracked symlink; a regular file above the path holds nothing below it; for a claim written with a trailing `/`, only a directory, a submodule's directory or a link to a directory holds it, below a link too) while the claim still resolves now through another file, is `fail_regressed` too: a bare name several files held whose meant file was deleted, or a path (`README.md` in `sub/AGENTS.md`, resolved to `sub/README.md`) that now reaches the root file of that name, with `resolved at the baseline to <match>, which the tree no longer holds; resolves now to <match>` in its `why`. The claim's `match` then stays the file the guidance meant, so a report with it, used as the next baseline, finds that file still gone and holds the claim `baselined` (`known`) until the file returns or the guidance changes. A claim that fails on its own (`fail`) now, in the place of a `fail_regressed` claim of the baseline, stays `fail_regressed` with that `match`, so the file meant is not lost when the fallback is deleted too. An `[[ignore]]` entry of `scan.toml` that matches a claim this rule would turn makes it `unresolved_ignored` instead, counted as a hit of the entry and no failure. When several claims of a key are `unresolved` now, the one whose own place resolved at the baseline turns before one that was `unresolved` there. A `script_path` claim of `python -m` and a `pytest_module` claim whose `match` is `pkg/tool.py` at the baseline and `pkg/tool/__main__.py` or `pkg/tool/__init__.py` now (or the reverse) is the same module in another form, and is not turned. A baseline name or suffix guess that had one match is not read this way, since a moved file is the same file, and a brace or an Action a claim resolved through has no `match`. A glob has none either, as any file it matches satisfies it: its claim lists in `matches` every file and directory it matched at the directory that decided (an `ok` glob, also one read in the directory of a parent list item), or, for an `ok_basename` or `ok_suffix` glob, those as near to the claim as the nearest one, by the order of a bare name. A glob with more than 20 of them means a set rather than files and records none, and so do a `<placeholder>`, a brace and a name read as a branch. A glob claim none of whose `matches` at the baseline is left in the tree (by the same test as `match`, so for a glob ending in `/` a file that replaced a matched directory does not count), while the glob still matches other files, is `fail_regressed` by the same rules, `known` in the next baseline and `[[ignore]]` included, and keeps the baseline's `matches`; its `why` names up to three files on each side, else the first and how many more (`resolved at the baseline to b/src/kern_2.hpp, which the tree no longer holds; resolves now to a/kern_1.hpp`). One of the files left is enough. A glob whose files were all changelog fragments (below) is not turned, and neither is an `ok_basename` or `ok_suffix` one that had one match in the whole tree, as its `why` counts them, when a file of that name (only a directory or a link to one, for a glob ending in `/`) is anywhere in the tree where the glob names it (below any directory, for a glob with a `/`), not only among the nearer ones its claim lists in `matches`. A baseline with no `matches` for a glob turns nothing. A baseline report written before `match` existed reads only the `ok` `path` and `pytest_path` claims of the scan itself, taking a `why` of one bare path (no space) as the file; every other reason, and the `e.g.` text of a name, which named the first match in path order, is not read. A claim `unresolved_*` now, one a `.gitignore` rule (`gitignore`), a build rule (`generated`) or a declared dependency (`dependency`) settles, a `python_fence` (its `unresolved` means not type-checked), one `unresolved` or `fail` at the baseline, and one the baseline does not hold keep their status. Without `--baseline` nothing reads the earlier state, and a rename stays `unresolved`. The `baseline` block gives `known`, `new` and `fixed`, then what else changed between the two reports (a pin bump or a manifest change adds, drops or reopens claims without failing one): the claims of the head with no counterpart in the baseline (`added`, `n_added`), the baseline's with none in the head (`gone`, `n_gone`) and those whose final status differs, after `scan.toml` and the baseline rules (`changed`, `n_changed`, with `changed_by` counting each `"<old> -> <new>"`). A claim is matched by file, kind and text and its order among the claims of that key, so an edit above it moves it without making it gone and added. Each entry has `file`, `line`, `kind` and `claim`, and `status` (added: the head's, gone: the baseline's) or `old` and `new` (changed); a claim this rule turned `fail_regressed` is changed from its status at the baseline. The text line prints the counts after the fail counts (`baseline base.json: 0 new fail, 0 known, 0 fixed; 2 added, 0 gone, 1 changed (unresolved_ignored -> unresolved: 1)`) and one line per changed claim, the first 20 and then `... and N more`, none for an added or gone one; `--json` carries the whole block. No exit code changes: `--fail-on fail` reads failed claims only. The head is scanned with its own `scan.toml`, so a change of the settings changes verdicts of claims it never touched (#2108): when both reports hold `scan_config` (a report written before it compares nothing and adds neither key), the block lists in `settings_changed` each setting that differs, the file read (`.github/dokimi/scan.toml removed`, `... added`, `settings file <old> -> <new>`), `identifiers`, `gitignored`, `generated` and `dependencies` (`identifiers fail -> unresolved`), and each `[[ignore]]` entry by pattern and kind (``[[ignore]] added: `gone_*` ``, ``[[ignore]] removed: `x` (kind identifier)``), and counts in `demoted` the baseline failures not failed now that still resolve nowhere: those the head holds as `unresolved_identifier`, or as `unresolved_ignored` by the first `[[ignore]]` entry that matches them when the baseline lacked it, else by a setting the baseline had off; of several claims of one key, a claim counts only in the place of a claim that failed at the baseline. `fixed` counts only the rest, the claims that resolve now or are gone; `known`, `new` and the gate do not change. A change that can only demote or settle a claim the baseline's settings fail (the file removed, `identifiers` to `unresolved`, `gitignored`, `generated` or `dependencies` to `ignore`, an `[[ignore]]` entry added) adds one warning, `scan settings weaker than at the baseline: .github/dokimi/scan.toml removed; identifiers fail -> unresolved; ...`, which does not make the scan `incomplete`; a stricter change is only listed. The text line adds `, 1 demoted` after `fixed` when `demoted` is above 0, as does the `baseline` of the check row of `report summary` and so the claims notice of `repo-eval.yml`. A changelog fragment is transient by design (#2112): a release renders the fragments into the changelog and deletes them (`towncrier build`, `scriv collect`), so a doc that names one as an example stops resolving in the release pull request. The fragment directory is read at the head from the root `pyproject.toml` (`[tool.towncrier]` `directory`, `[tool.scriv]` `fragment_directory`) and the root `towncrier.toml` (`[tool.towncrier]` `directory`); no tool's default is assumed, so a table with no such key declares none, and so does a value that is not a string, a directory that is the root or outside it, or a file that is not TOML or is nested too deep to parse. A fragment is a file directly in that directory (not in a subdirectory), other than a README (`README` or `README.*`, any case) and the template the config names (towncrier `template`, a path from the root; scriv `new_fragment_template` when it is a `file:` path, looked up in the directory and from the root); a `\` in either setting is read as `/`, and a template one of the two tools names is no fragment of a directory both declare. A claim the baseline resolved to a fragment (its `match`, or the `why` of an `ok` path claim of an older report), at its own place among the claims of its key and not written as a directory (a trailing `/`), that is `unresolved` now is not turned `fail_regressed`: it stays `unresolved`, with `resolved at the baseline (changelog.d/123.fixed.md), a changelog fragment of changelog.d/ (pyproject.toml [tool.towncrier] directory), which a release deletes` before its reason. A path that names a fragment from the root while its directory still exists fails on its own (`changelog.d/ exists but ... does not`), with or without a baseline, as any other such path. A repository commits
  one report as its baseline, so adoption needs no cleanup first and a PR fails only on drift it
  adds. Not implemented yet: the pre-commit↔CI
file-set parity check.

  A guidance file the baseline scanned (its `files` lists it, an entry being a path or an object with `path`), the head does not and the head's tree still holds (an `also_scan` entry removed, `instructions: all` replaced by `globs`, a glob narrowed, an `@` import dropped) takes its claims out of the report, though nothing in it was fixed (#2224). The `baseline` block counts the baseline failures of such a file that the head has no claim for in `no_longer_scanned`, not in the `fixed` described above, so `fixed`, `demoted` and `no_longer_scanned` add up to the baseline failures not failed now. One warning names every such file, also one with no failure: `the scan covers less than at the baseline: docs/dev.md; a baseline failure there counts as no longer scanned, not fixed`. It is no reason for `incomplete`, and `known`, `new` and the gate do not change. The failures of a guidance file deleted from the tree stay `fixed`, and a baseline with no list of `files` compares nothing and adds no key. The text line and the `baseline` of `report summary` add `, 1 no longer scanned` after `demoted` when the count is above 0.

  Some claims exist only while their file does (#2201): the module of `python -m NAME`, since an installed module needs no file of the tree; a path shaped like an Action reference (`data/set@v2`); a pair such as `lib32/64`, two names once no directory `lib32` is there; a path given to `pytest --pyargs`, a `pytest_module` claim once no path resolves; and the paths of a detected adapter whose last file is gone (`pytest tests/test_x.py` with no other test file, `cmake -S .`). Delete the file and the head has no claim for text the guidance still holds. With `--baseline`, the scan keeps such text aside, outside the report, and compares it with the baseline's claim of the same file, kind and text at the same place among the mentions of that key, the ones kept aside included. A text that does not come back keeps its place while the claims are compared, so each claim after it keeps its own, and the baseline's claim at that place is `gone`. A report lists no text kept aside, so when the head has a mention for each of the baseline's claims of a key on its line, or on lines all moved by the same number, a text kept aside on any other line takes no place. On a line that has such claims, only as many texts kept aside take a place as the head's claims on that line leave of them: first one that tried the file of one of those claims (its `match`), then one nothing explains, so a mention omitted in both scans takes no claim from another on its line. When that claim resolved (`ok*`) to a file or directory (`match`) the tree no longer holds, it comes back at the head's line as `fail_regressed`, a new failure in every count, with `resolved at the baseline to tool.py, which the tree no longer holds; no import root holds tool now` in its `why`. A report with it, used as the next baseline, holds it `known` until the file returns (`ok`, and one of the `fixed` described above) or the guidance drops the text (`gone`, and `fixed`). An `[[ignore]]` entry that matches makes it `unresolved_ignored`. It does not come back when a `.gitignore` rule, a build rule or a declared dependency explains the miss (after a literal `cd`, a rule for the file below that directory), when the standard library of the Python that runs the scan can run the whole name under `python -m` (a module, or a package with a `__main__`; `http.server`, not `http.repo_tool` or `http`), when the repository's own `--static` output has a claim at that line and text, or when the manifest's `build_systems` leaves the adapter out. A claim that records no `match` (a dotted name, a `make` target, a Bazel label, a pre-commit hook) is not read this way. Without `--baseline` none of them is a claim.

Measured on oneDAL and scikit-learn-intelex, claim by claim against their own
checkers: see the pull request that added the scan (#68).

### 8.1 Inspection (`repo_environment.v1`)

`repo inspect <source>` reads the tree and, with `--index`, a code index of
it, nothing else: no manifest, no LLM
call, no command of the repository run. Where L0 asks whether what the
guidance says is true, inspection asks what the guidance may have left out:
which instruction files exist and where they apply, how a change can be built
and checked, and what a session or a command it runs could do beyond editing
files. Its findings are hypotheses for `repo reach` and `repo run` to test,
not measured effects.

The report's `repo` object names the source as `repo scan`'s does (§8): `tree`, `sha` and, for a working tree, `head` and `dirty` (#1952), read when the inspection starts, with the rules of §8 (`sha` null for a working tree; `head` and `dirty` null for a pinned source and for a directory that is no git top level; a report written before them has neither key).

The report keeps observations apart from findings:

- `instructions`: one record per instruction file and per harness rule it
  matches (a root `AGENTS.md`, a nested `CLAUDE.md`, `.cursor/rules/*.mdc` at
  the root or in a subdirectory, `.github/instructions/*.instructions.md`, …),
  with its `scope` (`root`, `path-specific`, `mode-specific`, `local-private`,
  `legacy`, `capability`, `unknown`), `activation`, the `directory` it applies to
  (for a record whose scope is `unknown`, the one it would apply to) and its size
  (for a link, the size of the file it names). A `*.md` file of a skill other than its `SKILL.md` is a `capability`, `on-demand` record whose `directory` is the closest directory above it that holds a `SKILL.md` (`null` for a file below a skills directory outside any skill); the text summary counts it apart (`4 instruction files (1 root), plus 3 skill reference files`) and not among the instruction files, when it has a skill. A file the harness cannot load (a link that loops, dangles, escapes the tree or names a directory, a pipe or device, a file that cannot be opened, or an empty file) is left out, with an `instructions.unusable` warning and a `not_observed` line. A source directory that cannot be listed is refused with
  exit 2. This is what each
  harness documents; which files a given harness version loads is measured by
  the reach probe (§7).
- `checks`: ways to build, test, lint and type-check, per project root (the
  root and every directory below it with a `package.json`, `tsconfig.json`, makefile,
  `pyproject.toml`, `setup.py`, `setup.cfg`, `Pipfile`, `go.mod` or `Cargo.toml`; Bazel, CMake,
  Gradle, Maven, .NET and Autotools are read tree-wide). `basis: declared`
  means the repository names it: a script, a make target, a config section,
  a pre-commit hook. `basis: toolchain` means the tool offers the command
  whether or not there is anything for it to run (`go test` beside a
  `go.mod`): a place to start, not evidence of tests. A `tsconfig.json`
  identifies a TypeScript compiler project. Its toolchain record does not
  verify the configuration, compiler installation or outcome.
  For each project root with no test check of its own, inspection also checks
  literal GitHub Actions `run` steps for `node --test`, `python -m unittest`,
  `pytest` or `python -m pytest` (the word is exactly `pytest`: `pytest-cov`
  and `pip install pytest` declare nothing, nor does a step with `-h`, `--help`, `-V`, `--version`, `--co` or
  `--collect-only`, `--fixtures`, `--funcargs`, `--fixtures-per-test`, `--setup-plan` or `--setup-only`, which print, list or plan and run no test), or a Python script that calls
  `unittest.main()` in its main guard. A
  workflow can declare these directly or through `uv run`, with or without
  `uv run` options before the command (`uv run --frozen --with x python -m unittest`, `uv run pytest`;
  `--directory`, `--project` and `--script` leave it unread; `uv run -m x` is
  `python -m x`). Shell quotes are read; a step whose `working-directory` has a
  `..` segment is not. A step's check belongs to the project root that holds its
  working directory. If neither a manifest nor
  a workflow declares a test for that root, a standalone test file under it can identify its own runner
  through a `unittest.main()` entry point or a literal JavaScript import or
  require of `node:test` (also a side-effect `import 'node:test'`, and in a file
  `node --test` runs by default, such as `test.mjs`). A root still without a
  test check after that gets a `pytest` check from a file pytest collects by
  default (`test_*.py` or `*_test.py`, outside generated paths), the first in
  path order as its evidence: `repo scan` turns its pytest adapter on by the
  same rule. A test file no rule assigns (`tests/helpers.py`, a `.spec.ts` file
  with no node runner, a JVM test) leaves `checks.test.runner-unknown`. A test check in one root does not hide the runner of
  another. The evidence path identifies the source of each declaration.
- `capabilities`: what the harness gets from the repository: MCP configs,
  Claude Code hooks of any type (`command`, `http`, `prompt`, `agent`) and
  plugins, settings commands (`statusLine`, `apiKeyHelper`),
  `enableAllProjectMcpServers`, skills, editor settings, each with a risk tier
  (documentation under `.claude/hooks/` is low; a `.claude-plugin/` manifest is
  medium, and high when it declares `hooks` or `mcpServers` or cannot be read). `scripts`: root
  `package.json` scripts that are install hooks, delete the root, home, a glob
  or the whole tree (`rm -rf dist` is not flagged; `git clean -n` is a dry
  run), pipe a download into a shell, or publish and deploy.
  `hook_risks`: the concrete path, a hook the harness fires on its own
  (`SessionStart`, `SessionEnd`, `PreCompact`, `Notification`, `UserPromptSubmit`, `Stop`, `SubagentStop`) that installs
  packages with lifecycle scripts on, runs a `package.json` script (`npm run`, `npm test`, `yarn build`, …),
  `make`, or executes a path in the tree (also behind `VAR=value`, `sudo -u x`, `nice -n 10`, `timeout -s KILL 30`,
  `env -u X`, `/usr/bin/env`, `source`, `sh -c`, `eval`, `$(…)` in double quotes, or `echo '…' | sh`),
  so starting a session or running tools executes code from the checked-out branch. Hook
  commands are read word by word, with quotes (also across lines) and comments
  honoured, so a command named inside `echo '…'` or after `#` does not count. A heredoc or
  here-string body counts only when a shell reads it (`bash <<EOF`, `cat <<EOF | sh`,
  `bash <<< '…'`), not under `bash -c` or a non-shell command. `npm update`, `dedupe` and the like
  count as installs. `--ignore-scripts` (the last such flag wins), `npm_config_ignore_scripts=true`,
  a root `.npmrc` with `ignore-scripts=true` (npm, pnpm) and a global install (`-g`, `yarn global`)
  clear the install risk. A `.claude/settings.json` or `.claude/settings.local.json` that cannot be
  parsed is listed under `not_observed`, since its hooks were not read.
- `files`: counts and bytes, generated files (lockfiles, `vendor/`,
  `third_party/`, test fixtures, `*_pb2.py`, …), minified bundles, test files,
  and files over `--large-bytes` (default 100 000, about 30k tokens: large
  for an agent to read, far below what a disk-size lint flags). From a
  blob-less clone sizes are not read, since listing them would fetch every
  blob; the report says so under `not_observed`.

Each finding has a `rule`, a `severity` (`error`, `warning`, `info`) and,
separately, a `confidence`, the `stages` it affects (`orient`, `bootstrap`,
`navigate`, `edit`, `verify`, `deploy`), a `path` (null for
the whole repository) and `why`. Only stages that some warning or error can
reach are reported; how a change is reviewed and merged is not visible in the
tree and is listed under `not_observed`. A stage is `blocked` by an error,
`attention` on a warning, and at best `no_known_blocker`, never ready:
`not_observed` lists what the tree cannot show, such as whether the commands
pass, CI secrets and the agent's network. `risk` is the worst of the launch
observations. There is no overall score. `--fail-on fail` exits 1 when any
finding is an error, and `--fail-on warn` when any is an error or a warning.
Under `--json`, a run that passes either gate carries `verdict: "pass"` (`dokimi report summary` reads `pass`); without `--fail-on` the verdict is null (report only), and a failed gate has `status: "failed"` and a null verdict.

With `--index FILE`, a SCIP index of the tree (§1.2), the report adds a
`structure` section. The index's root prefix is found by matching its document
paths to the tree's files; documents that are not files of the tree are
counted and left out; an index none of whose documents is a file of the tree
exits 2. `tree_files_not_in_index` counts the tree's non-test files under the
root prefix, of an extension the indexed files have, that the index lacks (an
index cut at a document boundary still reads); `not_observed` names the count. A module is a directory; one holding more indexed non-test files
than `max(30, n // 20)`, `n` the indexed non-test files of the tree and `//` integer division, is split
into its subdirectories,
the files right in it staying its own. Test files are neither modules nor
callers. Per module:

- `reference_fanin`: the files outside the module that reference a function or
  method defined in it. The index records references, not calls: a reference to
  a function or method counts, a use of a type does not, and a declaration
  counts only when the indexer records it as a reference, not as a definition.
  This is not a caller count.
- `other_tree_modules`: the modules of another tree (the first two path
  components, `cpp/daal` against `cpp/oneapi`; a module shallower than that is
  of the tree of the modules under it, except the root `.`, which is a tree of
  its own, so every module it shares a reference with counts as another tree's)
  it shares a reference with, either way.
- `ambiguity`: the share of its function and method names that a different
  function of the same name is defined in another module. A function declared
  in one module and defined in another is one symbol and does not count.
  Dunder names (`__init__`, `__repr__`, …) and C++ operator overloads
  (`operator==`, `operator=`, …) are neither counted nor ambiguous.
  It is `null` when the module has no function names: no names is not a share
  of zero.
- `in_guidance`: whether an instruction file names the module's path as a token
  (no word, hyphen or extension continues it; a leading `./` may precede it),
  or its name between backticks.
  A module with an instruction file of its own is in guidance too, since no
  path names it: the root `.` with a root instruction file, `src/core` with a
  path-specific `src/core/AGENTS.md`. A local-private file does not count.

A module is `kept` with at least 3 files and a fan-in of 3. Of the ten kept
modules with most fan-in, one with an ambiguity of 0.5 or more gets a
`structure.name_ambiguity` finding, one sharing references with 5 or more
modules of another tree gets `structure.cross_tree_bridge`; `rules` records
these numbers; both are `info` with `low` confidence: on
oneDAL they tracked agent cost or error over 39 modules only, which cannot
separate structure from question design.
Whether the index is current is not checked: `not_observed` says so.

### 8.2 Python fences (`repo scan --typecheck`)

`--typecheck` type-checks every fence tagged
`python`, `py` or `python3` in the guidance files, with `--typecheck-tool mypy|basedpyright`
(default mypy). Each fence that parses is one
`python_fence` claim, so the report and `--fail-on fail` treat it like any other
claim:

- `ok`: the tool reports no error in the fence.
- `fail`: a stale-API candidate. The claim's line is the error's line in the
  guidance file, and its `why` names the first error (`mypy: line N: message`).
- `unresolved`: the fence is not valid Python (a placeholder such as `f(<arg>)`),
  is too deeply nested for the parser, or no `--python-env` was given, so nothing
  was checked. It is also unresolved when its only errors are missing context (any
  undefined name, as from an earlier fence or an omitted import, so a removed builtin such as
  `unicode` is unresolved too; `await`/`return`/`yield`/`yield from`, `break`/`continue` outside a loop,
  `async with`/`async for` outside a function, `nonlocal` at module level, a relative import above the fence's package), or a module the
  environment does not have (see below), or when the
  repository is older than the tool checks (mypy: Python 3.10). The reason says which.

`--python-env PYTHON` names the repository's interpreter, a virtualenv with its
pinned dependencies installed (and the repository itself, if its fences import
it). The fences are checked against that site-packages with imports followed
silently (`--follow-imports=silent`), so only errors in the fence count. A
module the environment does not have is `unresolved`, not `fail`: the fence's own
import fails, so nothing it says about that module can be checked, and a fence that
imports an uninstalled package is not a stale-API candidate. Two missing modules are `fail` all the same: a
standard-library one the repository's Python lacks (`import imp` on 3.13; the names are dokimi's Python's and
those the pinned mypy's typeshed lists), and with mypy a submodule of a package the repository interpreter finds as a regular package (`json.nosuch`, `yaml.nosuch`; not a relative import, nor a namespace package such as `google`). A module the environment has without types
(no `py.typed` or stubs) is `unresolved` too: mypy reads it as `Any`. A real error in the same fence still
fails it. `pip install
dokimi` does not install mypy: the tested pin is the one in
`requirements-test.txt`, and a missing mypy exits 2. basedpyright must be on `PATH` and
is recorded with the version it reports, not pinned by dokimi. The report's
`typecheck` block names the tool, its version, the interpreter (`null`: unknown) and the counts
(`fences`, `checked`, `fail`, `unknown`, `syntax`); it is `null` without the
flag. `--python-env` and `--typecheck-tool` need `--typecheck`. The fences are parsed with the
grammar of the repository interpreter's version, and mypy runs with that
`--python-version` and an explicit empty config, so the subject's and the host's
mypy settings do not apply. basedpyright gets the same version as `pythonVersion`
in its explicit project file, since `--pythonpath` alone sets the import paths. The tools run on the host through
`dokimi.process`; one run covers every fence of the repository. When mypy stops on a blocking error, it runs
again on the fences that error did not name, so one fence cannot leave the others unchecked.

```bash
python cli.py repo scan <source> --manifest <path> --typecheck --python-env <repo-venv>/bin/python
```

A guidance note under test can be scored the same way as any other content:
feed the note as a `patch:<file>` arm (see §3) and grade the arm's workspace with
the `dokimi:typecheck` grader above.

### 8.3 Links over the network (`repo scan --online`)

A scan makes no request, so an `http(s)` link to another site gives no claim and a dead documentation link passes.
`--online` is an opt-in that probes them, with the code of `catalog check --online` (`dokimi/external/online_checks.py`):

- The targets are the inline links and the reference definitions of the scanned files (the guidance files and the `guidance.also_scan` docs), outside code fences, indented code, code spans, autolinks and raw HTML, as `link` claims read them. A link into the repository itself keeps its claim and is not requested, and neither is any other page of the GitHub repository that `source.url` names (an issue, a pull request, the wiki), since a private one answers 404 to a request with no credentials; a page of another private repository gets the same answer and is reported, and a manifest without a GitHub `source.url` skips nothing. A link to a placeholder, a template (`https://x.org/{id}`), a name with no dot or a private, loopback or link-local address is not requested either, and neither is a redirect into one.
- A URL is requested once per run, however many files and lines name it, without its `#fragment`, with the destination's punctuation, escapes and `<...>` as the Markdown reader takes them. At most 100 distinct URLs are requested; the rest are counted as `over_cap`. Requests have a 5 second timeout and at most 8 are in flight.
- A 404 or 410 answer is a dead link. A host that does not resolve is one only when another probe of the run got an HTTP answer; with none, the resolver is not shown to work and the link is not checked. Any other answer (a 403, a 500, a redirect that ends well) or error (a timeout, a refused connection) is no finding.
- A dead link is a `warn` finding `link-dead` at the file and line of each place that names it, with the message `link <url> returned 404`; it is in the `--json` document's subjects, in the text report (`WARN link-dead <file>:<line> -- <message>`) and in `report summary --format annotations`. It is never a claim: no claim, count, status, baseline comparison, verdict or exit code changes, and `--fail-on fail` exits as it does without `--online`. The gate stays offline and deterministic: a site that is down for a minute fails no pull request.
- The report's `online` block records the run: `checked` and `unchecked` URLs, `not_checked` by reason (`network`, `dns`, `internal`, `over_cap`) and the `dead_links` with their `file`, `line`, `url` and `why`. The text report prints the summary line of `catalog check --online` (`# online: <n> checked, <n> not checked (...)`). A scan without `--online` has no `online` block, makes no request and is byte for byte the scan it was.

## 9. Running

`eval check` and `repo run` need docker. Both export `eval_dir` from the
eval tree to `<out>/_eval/content`, and build the image from the eval tree
without its tasks directory (tag `dokimi/<id>:<sha>`) unless
`--image` names one. `--container-prefix PREFIX` (default `dokimi`) is the first part of
each generated container name (`PREFIX-<cell>-<kind>-<hex>`), so callers can identify their
containers. `--cpus N` passes `docker --cpus N` to each container a run starts. A prefix Docker
would refuse and an invalid CPU limit are usage errors (exit 2) before
Dokimi opens the source. The limit must be finite and at least `0.01`. Docker checks the maximum against the daemon's available CPUs when a container starts.
Cells record the requested cap in `meta.json` (`container_cpus`) and `result.json` (`agent.cpus`).
A batch pins the cap and refuses a resume with a different limit. An older pin without a cap is uncapped.
The default `host.min_cpus` of 1 leaves CPU count unconstrained. A fractional `--cpus` limit bounds the
effective count for higher requirements, so `--cpus 3.5` falls short of a four-CPU requirement even when
the probed cgroup count rounds up.
Cache directories default to
`~/.cache/dokimi/caches/<id>/<name>`; `--cache-root` moves them all and
`--cache NAME=DIR` points one elsewhere. A `--cache-root` or `--cache NAME=DIR` that is a regular file or
below one (checked before a remote source is cloned), or a `--cache-root` that holds a regular file named after a
cache, is refused before the image build with exit 2, naming the flag and the path; so is one that cannot be resolved (a symbolic link loop), and a
`--cache-root` that is a regular file is refused also when every cache has its own `--cache` and when the
manifest declares no cache. Without `--cache-root`, the default root (`caches/<id>` next to `$DOKIMI_REPO_CACHE`
when it is set) is checked the same way for each cache with no `--cache`, and a `--cache` naming no cache of the
manifest is refused there too. An existing
read-only directory is accepted. `{source_dir}` is the source's own git directory, or
`--source-dir`.

Cloning and fetching a remote source (`url@rev`, in every `repo` command) is
non-interactive by design: git runs with `GIT_TERMINAL_PROMPT=0`, stdin
closed and no terminal, so neither git nor ssh prompts on a terminal for a
password, a token, a key passphrase or a new host key. An askpass program the
environment names (`GIT_ASKPASS`, `SSH_ASKPASS`, or `core.askPass`) still runs:
it is how some CI systems and editors hand git a token, and a graphical one
(VS Code sets `GIT_ASKPASS`) can still show a dialog. Set up access before
the run: a credential helper holding a token for an `https://` URL (for
GitHub, `gh auth setup-git`), or for an SSH URL a key loaded into
`ssh-agent` and the host in `~/.ssh/known_hosts`. When git would have prompted, the error names the line
git or ssh printed (`Host key verification failed.`,
`Permission denied (publickey)`, `could not read Username ...: terminal
prompts disabled`) and the fix; any other git failure shows its last `fatal:`
line, else its last `error:` line, else its last line.

```bash
# self-check: no LLM; exits 1 if any task is broken or unsupported, or none is ok
# (with --allow-unsupported, a task this host cannot run does not fail it on its own)
python cli.py eval check ~/oneDAL@<sha> --manifest dev/agent_evals/repo-eval.yaml \
    --task fix_finiteness_mut --build-network host --cache bazel-repo-cache=/cache/bazel-repo -j 3

# agents: one cell per (task, arm, model, rep) under repo-runs/<batch>/
python cli.py repo run ~/oneDAL@<sha> --manifest dev/agent_evals/repo-eval.yaml \
    --task fix_finiteness_mut --arm guidance:none,guidance:raw \
    --model us.anthropic.claude-haiku-4-5-20251001-v1:0 --reps 3 --name pilot \
    --bin /opt/claude-2.1.286/claude --agent-network host --max-usd-per-cell 1 --max-usd 20
python cli.py repo report repo-runs/pilot
python cli.py repo compare repo-runs/pilot --baseline guidance:none --metric root_cause_fixed
```

```bash
# enumeration tasks with gold from a SCIP index built at <sha> (§4.7): no LLM, no docker
python cli.py eval tasks generate ~/dpnp@<sha> --from graph --index index.scip --out-dir ~/dpnp/.agent-eval/tasks
```

```bash
# review tasks from the threads of merged PRs (§4.6): no LLM, no docker, no GitHub call
python cli.py eval tasks generate ~/dpnp --from replay --threads threads.json --out-dir ~/dpnp/.agent-eval/tasks
# a task starts from its PR's base: guidance:rev:<sha> runs the guidance under review there
# (replace <sha> with that revision; the quotes keep the shell from reading <sha> as a redirect)
python cli.py repo run ~/dpnp --task review_replay_pr3107 --arm 'guidance:none,guidance:rev:<sha>' \
    --model claude-sonnet-5-5 --name replay --agent-network host
# decide on the score row (recall, p_holm); metric:recall_addressed is descriptive
python cli.py repo compare repo-runs/replay --baseline guidance:none --metric recall_addressed
# judged recall (§4.5): a sample for a person to label (no LLM), then the judge (paid)
python cli.py repo hits sheet repo-runs/replay --out labels.json
python cli.py repo hits judge repo-runs/replay --judge openai/gpt-5.1 --labels labels.json --max-usd 5
```

```bash
# authoring tasks from merged PRs (§4.8): no LLM, no docker, no GitHub call; the manifest needs entry_points.test
python cli.py eval tasks generate ~/dokimi --from prs --prs prs.json --out-dir ~/dokimi/.agent-eval/tasks
python cli.py eval check ~/dokimi --task authoring_pr405   # base fails, oracle passes, twice each
python cli.py repo compare repo-runs/authoring --baseline guidance:none --metric pass_share
```

- Each cell holds the §4 inputs plus `agent.stdout` (the raw trace) and
  `result.json`, the framework's verdict. A cell with `result.json` is skipped
  on a rerun unless `--force`; a cell without one is reported as missing, not
  failed, and the next run of the batch fills it. A batch directory that cannot be listed is refused
  (`repo run`'s check of the batch against another execution: it cannot tell whether the cells of another
  execution are in it; `repo report`, `repo compare`: exit 2), not read as one with no cell, and the message names
  the cell directory that cannot be searched when that is the one. So is the `tasks` directory of an exported eval dir
  that cannot be listed (`no task under ...` would blame a missing task), or a task directory the run selects; a sibling
  it does not select is left out. `meta.json` and
  `result.json` record `execution`: the tool mode, the delegation mode (the one
  whose arguments ran; a skill with `context: fork` can still start a subagent
  under `none`) and an
  `id` hashing the profile's name, `invoke`, tool arguments, `env_set`,
  `env_allow`, `config_dir_env`, `config_files`, `prompt_suffix`, `egress`,
  `bridge`, `trace` (unless `claude-stream-json`), `answer_format`, the SHA-256 of the harness executable (`--bin`),
  the SHA-256 of each `bin_companions` file and harness version. A `repo run` with `--candidates` or `--probes` adds the
  digest of each parsed mapping. A task manifest’s `probes` mapping also contributes to the `id`.
  A rerun whose `id` differs (another `--tools`, another `--candidates` or `--probes` mapping, changed manifest probes, a `--delegation` that changes the tool arguments, profile,
  harness binary or harness version, or an edited `invoke`, `env_set`, `env_allow`, `config_dir_env`, `config_files`, `prompt_suffix`, `egress`, `bridge`, `trace` or `answer_format`) is refused before any agent starts, and
  `--force` or another `--name` runs it. `--force` replaces the cells of the
  run's plan only: if the batch dir holds finished cells outside that plan
  whose `id` differs from this run's (e.g. `--reps 2`, then `--reps 1
  --delegation none --force`), the run is refused before any agent starts, because
  the report would pool both executions in one row; use another `--name`. The
  same goes for the finished cells of a task this host cannot run, which
  `--force` keeps; that refusal comes after the host probe, before any agent starts. A result from before `execution` was
  recorded is refused as `unrecorded`, not counted as native; `--force` or
  another `--name` runs it. A `result.json` that is not UTF-8, not JSON or
  not a JSON object is that cell's error, naming the file, and the other cells
  still run; the file is left in place, and removing it or `--force` runs the
  cell again. The same holds for a finished cell of a task this host cannot
  run, except that `--force` keeps it: once its file is removed, the cell runs
  on a host that meets the task's requirements. `--force` keeps a finished cell until its rerun writes
  `result.json`: meanwhile the old cell waits in `_eval/replaced/`, and a rerun that writes none (a crash, an
  error, Ctrl-C) puts it back when its `execution` `id` is this run's, so the next run reuses it unless `--force`; the log says
  so, and the files of that rerun (its `agent.stderr`, ...) go to `_eval/unfinished/<cell>`, the last one's only.
  An old cell of another `id` (a `--force` after the harness changed), which the next run would refuse, stays in
  `_eval/replaced/`, named in the log, and the cell has no result until it runs again. A run killed while a cell
  is aside leaves it there: the next run of the batch settles it the same way (it drops the old cell when the
  rerun's `result.json` was written) before it reads any cell, and `repo report` counts the cell missing until then. An `_eval/replaced/`
  that cannot be listed refuses the run before any agent starts, as a batch directory that cannot be listed does. A `--force` run that stops part
  way (Ctrl-C, a crash, a failed cell), or a harness binary replaced while the
  batch runs, can leave finished cells of two `id`s in one arm and model; `repo
  report` refuses such a batch and `repo compare` such a compared row, naming
  both `id`s, until a `--force` run over every arm and model of the batch (the same `--task` and `--reps`) reruns them. A plan naming one cell twice (a
  repeated `--task` or `--model`, or two `--model` strings with one directory
  name, `a/b` and `a:b`, or names that differ only in case) is refused before any agent starts.
  Ctrl-C starts no queued cell: it sets the halt first, and a cell a worker takes after that is dropped before it
  reserves budget or prepares a workspace (a cell a worker took before the main thread ran the handler is not
  stopped by that). It kills, by name, the agent containers the running cells started; a cell whose
  agent was killed is not recorded and runs again on the next invocation (under `--force`, the result it replaced is kept) (what a killed agent spent without
  reporting a cost is open: #834). A cell past its agent is not killed: its grading container finishes (Ctrl-C
  waits for it), the cell is recorded, and its agent is not run again on resume. A batch stays on the eval tree it
  started with: its revision, or for a working tree the digests of its `eval_dir`
  and of the image build context. A batch with a task that
  names a `dokimi:` grader (or a task directory that cannot be read) also stays on the built-in graders' sources.
  A `repo run` refused or interrupted after it takes the batch's lock and before any cell starts keeps no new batch
  directory: it removes what it added under `_eval/` (the pin, the exported content, its logs) and the directories it
  made, not `--out-dir`. A batch that held something keeps every entry and its pin. Nothing is removed once a cell
  started or the run changed `_eval/spend.json`; `_eval/sign-in/` stays when its trace may record a paid call (it
  reports a cost, or reports none and the run did not end on "not signed in"). On Windows `_eval/lock` stays. So
  `--json` names `artifacts.batch_dir` only when the directory is there.
- The agent's container mounts the workspace, the per-run `home`, `config` and
  scratch directories (each `image.env` value under `{run_dir}/`), the caches,
  the harness executable (`--bin`, read-only at `/eval/harness`, with its
  `bin_companions` beside it, §6) and the
  framework's helper scripts (read-only at `/eval/support`). Before a batch,
  the harness must report its version inside the image, and a probe container
  with the same mounts must see neither `/eval/content` nor `/eval/source`, no
  entry named like a task, and no guidance file above the workspace.
- `--timeout`, `--max-turns` and `--max-usd-per-cell` apply unless `task.json` sets
  `timeout_s`, `max_turns` or `budget_usd`. On a timeout the `docker run`
  CLI gets SIGTERM, which it passes to the container, and 10 s to stop it;
  then the CLI's process group is killed, the container is killed by name,
  and the cell is still graded. `--max-usd` starts no new cell
  once the batch has spent that much, earlier invocations included (kept in
  `_eval/spend.json`), counting the budget of each cell in flight. When the
  batch budget is the only reason a cell was not started, the finished cells
  keep their `result.json` and the command exits 3 (inconclusive); with a cell
  error or a failed probe too it exits 1 (5 for a cell that crashed of the machinery).
- Every container runs with `--security-opt no-new-privileges`, `--cap-drop
  ALL` and a `--pids-limit`, as the caller's uid and gid.
- Use `--egress-proxy` to give the agent and its sign-in preflight allowlisted
  access through an internal Docker network. `--agent-network host|bridge` opts
  into unrestricted access, which `meta.json` records and the report flags.
  The agent can reach the profile and task hosts through the proxy. The
  grader follows `image.network` and runs offline when it is `none`.
- The report gives, per (task, arm, model), passes over finished cells with a
  Wilson 95% interval (score-only tasks: the mean of `score.metric`), grader
  failures (counted as failures too), missing cells, and mean cost and turns.
  When cells carry `result.json` `process` (§4.1), a line under the row gives
  the mean of each count over the cells that have it (`guidance_read` and
  `guidance_searched` counted as paths; `counter:<name>` for `process_metrics`); a `null` or absent
  `process` is left out, not counted as zero. A row whose cells include
  agent answers with no findings JSON that parsed (`grade.json`
  `parse_error`, §4.5) notes how many, `(scored 0)` on a score-only row and
  `(counted as failed)` on a gate row; a cell whose `result.json` says
  `grader_failure` is counted under `grader_fail` instead. `--json` gives,
  under `data`, `parse_errors` on every row. `repo report --hits` prints, instead of the table, each credited pair of
  the `dokimi:review_replay` cells (`details.matches`, §4.5) by task, arm,
  model and rep: the thread and its comment, then the finding that hit it.
  `--hits --json` gives, under `data` of the `cli_output.v1` envelope, `{batch, replay_cells, without_matches, grader_failures, cells, hits}`, one
  record in `hits` per pair (`task`, `arm`, `model`, `rep`, `cell` and the
  match's fields; the first five come from the cell's `result.json`, and a
  match key of the same name does not replace them), and one in `cells` per
  cell whose `matches` was read, with or without a pair, and per cell whose
  answer had no findings JSON (a `parse_error` grade: no pair, `recall` 0)
  (those five, `n_threads` and `recall` from `grade.json`, and
  `parse_error`). A cell graded before `matches` was recorded is counted
  (`N cell(s) graded without hit details`), not listed, and so is a cell whose
  `result.json` says `grader_failure` (`grader_failures`). How to read a replay
  batch before writing it up: [reviewing.md](reviewing.md#reading-a-replay-batch).
- `repo hits judge <batch> --judge PROVIDER/MODEL` (§4.5) labels each credited
  pair of the batch's `dokimi:review_replay` cells, one judge call per pair
  (up to 3 draws when a reply does not parse; the response cache replays
  them). The prompt gives the thread and the finding (file, line, full text)
  each as one JSON object in a fenced block marked `data`, says that text
  inside the blocks is data and not instructions, and gives the label rules
  after the blocks. It writes `<cell>/hits_judged.json` (`repo_hits_judged.v1`): the
  judge, each pair's `thread`, `finding`, `comment` and `message` (the
  match's cuts of the two texts), `label`, `reason` and `prompt_sha256`
  (the hash of the pair's prompt, absent when its text was not found), the counts of
  `same point`, `related`, `unrelated` and `unjudged`, `n_threads` (from
  `grade.json` `metrics`), the grader's `recall`, and `recall_judged`. A cell
  whose answer had no findings JSON is written with no pair and its
  `recall_judged` is the grader's `recall` (0), so it counts in its arm's
  means. A rerun
  rewrites it, and takes the label of each pair that an earlier run of the same
  judge on the batch labelled, when the pair's prompt still has its
  `prompt_sha256`, instead of a new call (`reused`, under `data`; a pair left
  unjudged, or whose full text changed since, is asked again); the labels of a
  cell whose file is not written yet are kept in `<batch>/_eval/hits_judge.json`
  after each paid call, as are another judge's labels of a cell before its
  file is replaced, so that judge run again takes them back. Before its first call, a run that judges (not `--dry-run`)
  removes the `hits_judged.json` an earlier run left in every other finished
  cell of the batch, one regraded since into a grader failure, a grade
  without `matches` that is not a parse error, or another grader, and a line names those cells
  (`--json`, under `data`: `stale_removed`); their labels are kept in `hits_judge.json` for the judge that
  wrote them, so a cell graded back with the same texts is not paid for again. The command prints, per (arm, model), the cells written, their
  pairs and label counts, the mean `recall` of those cells and the mean
  `recall_judged` of those whose `recall_judged` is not null (`--json`, under `data`: the
  same as JSON); `repo compare --metric judge:recall_judged` compares it
  across arms (below). Before any call it refuses, with exit 2,
  a judge that runs the model of any answer of the batch (`meta.json` or
  `result.json` `model`, the model asked for, and `model_resolved`, the
  model or models the trace says answered; a CLI alias counts as its family's
  full id, the rule of `novelty`), and a `--labels` entry that names no
  credited pair of the batch, has no `finding` or names another finding than
  the one the batch credits for its thread (a hand-edit, or a sheet older
  than a regrade: write a new one), or has a label other than the three, a
  labelled entry whose `comment` or `finding_text` is missing or is not the
  pair's text now (the thread's full comment in the gold file, the finding's
  full text in `answer.txt`, compared exactly, with no normalisation), or whose
  pair's texts are not found now (write a new sheet), and
  two entries that give one pair two different labels (the same label twice,
  or a `null` next to a label, is taken). A
  cell graded without `matches`
  and a grader-failure cell are counted, not judged. A pair whose full text is
  not found (no single task directory or no such thread under
  `<batch>/_eval/content`, no finding at its index in `answer.txt`, a file
  other than the one `matches` names, or a comment or `message` whose first
  200 characters are not the ones `matches` keeps: the text changed since
  grading), a pair whose reply never parses, and a
  pair whose judge call fails (a provider error past the client's retries:
  `error` is `judge call failed: <type>: <message>`) are
  `unjudged`, with `error` saying why, and never count as `same point`. When
  3 judge calls in a row fail with one error (an auth error, a missing key;
  a response-cache miss before a live call is not a failed call),
  the run stops there: a `✗` line gives the error, the judge calls made and
  their cost, and says the cells written before keep their files; the cell
  in progress gets none (an earlier one is removed), and the command exits 1. A
  cell with an unjudged pair is written with `recall_judged` null and left out
  of the mean `recall_judged`; a line counts and names those cells
  (`unjudged cells: N`; `--json`, under `data`: `unjudged_cells`).
  `--dry-run` counts the pairs and prints their cost at list price (one call
  each; prompt characters over 4, 100 reply tokens) and makes no call; a pair
  a rerun would take from an earlier run is not counted (`reused`).
  A run that judges holds the batch's lock (`<batch>/_eval/lock`, which
  `repo run` holds while it rewrites `_eval/content` and regrades cells)
  from before it reads the pairs to its end; when another run holds it, the
  command exits 1 with the message `repo run` gives, and when it cannot be
  taken (a read-only batch) it exits 2 naming the lock, both before any
  call. `--dry-run` writes nothing and takes no lock.
  `--max-usd X` starts no new call once X is spent, counting what earlier
  runs of the same judge spent on the batch (`_eval/hits_judge.json`, saved
  after each paid call; `--json`, under `data`: `earlier_spent_usd`, and the
  envelope's `remaining_usd` is what is left of X after both): a cell not fully judged
  gets no `hits_judged.json` (one an earlier run wrote is removed; the pairs
  judged in it so far are kept for a rerun), and the
  command exits 3 (inconclusive; the cells judged keep their files). A
  `hits_judge.json` that cannot be read, whose entry of the judge is not an
  object with `spent_usd`, `calls` and `unpriced`, or whose `spent_usd` is not a
  finite number of 0 or more, refuses a capped run with exit 2 before any
  call (remove it to start the cap again); a run without `--max-usd` replaces
  it. The total only grows, uncapped runs included: when the earlier spend
  alone reaches X, the stop's reason gives it and the way out (a higher
  `--max-usd`, or removing `_eval/hits_judge.json`, which also drops the
  labels kept there). When an earlier run made a call with no known price, a capped run
  starts no live call (drop `--max-usd` to run unmetered, or remove the file). After a live judge reply with no known price, such a run
  starts no further live call, as `novelty`'s spend cap does: the cap cannot
  be enforced on spend it cannot see. That reply still labels its pair when
  it parses (a redraw would be a further call), and pairs replayed from the
  response cache still finish; when
  pairs are left, the cells they are in get no file, the line naming those
  cells says why (`--json`, under `data`: `budget_stop`; drop `--max-usd` to run
  unmetered), and the command exits 3. When none is left, the run ends as
  one with no cap does (exit 0, `budget_stop` null). Without
  `--max-usd` an unpriced call counts as 0, and the spend line says how many
  calls had no price and that the spend is not known (`--json`, under `data`:
  `unpriced_calls`). A reply replayed from the response cache is free. A
  `hits_judged.json` that cannot be written, or an earlier one that cannot
  be removed (a read-only batch, a directory in its place), stops
  the run there with no further call: a `✗` line names the path and the
  error, the judge calls made and their cost, and says the cells written
  before keep their files; the command exits 2. With `--labels FILE` it
  reports, per row of the table (arm and answer model), the pairs both the
  person and the judge labelled, the share with equal labels, and Cohen's
  kappa over the three labels (`calibration`: one entry per row with a
  labelled pair, with its `arm` and `model`). Without it, or when no pair
  carries both the person's and the judge's label (a sheet left `null`,
  `[]`, labels only on pairs the judge left `unjudged`), a line says
  `recall_judged` is uncalibrated; when only some rows have such pairs, a
  line names the others as `arm (model)`. `--json` lists, under `data`, the rows with no
  such pair in `uncalibrated_rows`, sorted, each `{"arm", "model"}` (every
  row without `--labels`); `calibration` is `null` without `--labels`.
- `repo hits sheet <batch> --out FILE` makes no call. It writes a JSON list of
  credited pairs for a person to label: each with its `cell`, `task`, `arm`,
  `model`, `rep`, `thread`, `finding`, their files and lines, the full
  `comment` and `finding_text`, and `label: null`. It takes `--per-arm N`
  pairs of each arm and answer model, a row of the `repo hits judge` table
  (default 25; all of a row's pairs when it has fewer), drawn with `random.Random(seed)` for `--seed N` (default 0), so a seed gives
  one sheet; a pair whose full text is not found is left out. Set each
  `label` to one of the three (`null` leaves the pair unlabelled) and pass the
  file to `repo hits judge --labels`. When `--out` names a file that holds a
  JSON list with an entry whose `label` is set, the command refuses with
  exit 2 before writing, naming the path and the number of labelled entries
  (move it aside or pass another `--out`); a file with no label set, a
  blank file, or JSON that is not a list, is replaced. A file at `--out` that
  cannot be read (no read permission, a directory, not UTF-8 text) or parsed
  as JSON (a trailing comma, a BOM) is refused the same way, exit 2 before
  writing and naming the path, since whether it holds labels is not known.
- **The measure bound.** `repo report` reads a score, cost, turn count, token count
  or `process` count, and `repo compare` also reads a `--metric` value, as a measurement only
  when it is finite and its magnitude is at most 1e150 (`SCORE_BOUND` in
  `dokimi/measure.py`), so that sums and squared deltas stay finite; a value past
  it is no measurement. A `score` metric past it makes the grade a grader failure
  (`grade.json has no numeric metrics.<name> that is finite and within +-1e+150`;
  a stored `result.json` whose `grade.score` is past it is read as one too), and
  `repo compare` counts that grader failure as a score of 0 in its mean, and
  a `cost_usd`, `num_turns`, token count or `score_max` past it makes `repo
  report` and `repo compare` refuse that `result.json`. Any other value past it
  (a `--metric`, a `process` count, `first_prompt_tokens`, `first_useful_s`,
  `first_useful_steps`) is left out of the mean and of `n`, as a value that is
  absent. A cell whose `first_useful` `steps` is past it is left out of
  `first_useful_rate` and its `n`, and out of the compare header's
  observed-of-measured count (it shows as unmeasured), as neither a hit nor a
  miss (steps 5 and steps 1e200 give a rate of 1.0 with `n` 1). In `repo compare`
  a task whose `metric:x` is absent in either arm is unpaired (`no metric:x in
  baseline or treatment`), so three tasks whose `metric:x` is 1.7e308 in both
  arms give no `metric:x` row at all, not an overflow, and the same three at
  1e150 give a row with means of 1e150.
- `repo compare` reduces cells to one value per (task, arm, model) first:
  repetitions share a task's difficulty and are not paired across arms, so the
  task is the unit. Per treatment arm, model and measure (gate share, score,
  cost, turns, `first_prompt_tokens`, `first_useful_s` and `first_useful_steps` (the median over a
  task's cells that observed the first useful result, §4.1), `first_useful_rate` (the share of a task's
  declared cells with a verdict that observed one; a cell whose `steps` is no measure is left out), each `--metric` from `grade.json` (or `judge:recall_judged` from
  `hits_judged.json`, below), and each `process` count a
  compared cell reports as `process:<key>` or `counter:<name>`) it gives the mean per-task
  delta against the baseline with a 95% interval over tasks, the tasks up, down and tied, and a two-sided
  sign-flip permutation p (exact up to 16 changed tasks, Monte Carlo above with a fixed seed; at one cell per
  task and arm it equals McNemar's exact test). Every measure's interval inverts that test
  (`dokimi/eval/sign_flip.py`, which the arms track shares; `delta.method` is `sign_flip_inversion` under `data` in `--json`): it is every
  shift theta at which the test on the per-task deltas minus theta does not reject at the uncorrected two-sided
  5% level, each end found by bisection between the mean and a far bound. It excludes 0 exactly when p is below
  0.05: the row's own p places 0, and above 16 changed tasks the interval's Monte Carlo draws are those of p, drawn
  once from the seed and reused at every theta, so the ends do not move between runs. Under a shift every task
  counts, the tied ones included (their delta becomes -theta), and the smallest p over n tasks is `2 / 2^n`, so
  both ends are bounded from 6 tasks on, however many tasks tie, and open (`null` under `data` in `--json`, `-inf` / `+inf` in the
  text) at 5 or fewer, one task included. When every task ties, both ends are open at every n: the inversion
  would give [0, 0] there, a zero-width interval where nothing changed ([#2045](https://github.com/intel/dokimi/issues/2045)). The test stays exact, with no mid-p: p(theta) is a step function and the
  ends are its step points, so an end can be a delta itself, or 0. The text prints an end, the delta mean (`repo compare` and the rule
  ledger) and an arm mean at 3 decimals, and a non-zero one that would print as `0.000` at 2 significant digits
  (`+0.0002`, `1e-12`), so it keeps its side of 0.
  A row of 2 or more tasks whose every value is 0 or 1 (a gate row at one cell per task and arm) with a changed
  task takes Tango's score interval for a paired proportion with a continuity correction instead
  (`delta.method` `tango_score`, the interval `mcnemar_test` prints, here printed as below): the inversion covers the true
  delta in 88.5% of such rows at 8 tasks near a pass rate of 0.9, Tango's in at least 97% from 2 to 30 tasks
  ([#2045](https://github.com/intel/dokimi/issues/2045)). It does not invert p, so it can exclude 0 where p is
  0.05 or more (five tasks up and none down: p 0.0625, the interval [+0.018, +0.898] at 8 tasks); p and Holm still
  decide the row. A gate row of several cells per task (shares such as 1/3 and 2/3) with a changed task takes
  Tango's interval on the run pairs its shares imply instead (`delta.method` `tango_score_clustered`,
  [#2118](https://github.com/intel/dokimi/issues/2118)): with `r` the fewest cells behind a share of the row,
  `gained = r * sum(t * (1 - b))` and `lost = r * sum(b * (1 - t))` over the tasks' treatment and baseline shares,
  of `n * r` run pairs, each divided by the design effect (the sample variance of the mean task delta over the
  variance of the run pairs' mean delta, at least 1). The inversion was not a 95% interval there when few tasks
  change: in simulated rows (2,000 a cell; 8, 12, 20 and 30 tasks, a pass rate of 0.1, 0.5 and 0.9, 2, 3 and 5
  runs a task and arm) it covered the true delta in 90.1% at 12 tasks near 0.9 over 3 runs and 92.0% over 5, short
  of 94.03% in 10 of the 36 cells with an effect; this interval covers it in at least 96.0% of every cell, with an
  effect and without, at a mean width from 2% narrower to 36% wider (0.481 against 0.354 at 12 tasks near 0.9
  over 2 runs). It does
  not invert p either: it can exclude 0 where p is 0.05 or more and, unlike Tango's on 0/1 values, include 0
  where p is below 0.05 (ten tasks each one run in five up: p 0.002, the interval [-0.010, +0.393]); p and Holm
  decide the row either way. One task of fewer cells sets `r` for the whole row: twelve tasks at 0.4 to 0.8 over 5
  cells an arm, the last at 0.5 to 1.0, give [0.229, 0.562], and with 2 cells on that last task the row is read
  at 2 and gives [0.100, 0.645]. A row of any other measure keeps the inversion, shares or not.
  The ends and `delta.mean` are printed at 4 places, or at 2 significant digits where 4 places would give 0, so a
  non-zero one is never `0.0`: six deltas of `4e-5` give `4e-05` for the mean and both ends. `delta.mean` stays
  inside those ends. `mde`, the per-task `baseline`, `treatment` and `delta` and the arm means `baseline_mean` and
  `treatment_mean` are at 6 places, or at 2 significant digits where 6 places would give 0.
  A `process` count, `first_prompt_tokens` or `first_useful_*` only one arm reports for the shared tasks of a
  (treatment, model) is not compared; a warning names it. When neither arm
  reports it (a batch run before `repo run` recorded it), the row is absent.
  Holm's correction runs over the gate and score comparisons of one call that
  can reach p < 0.05; the rest are descriptive. A gate or score row whose
  changed tasks give a p floor (`2 / 2^k`) of 0.05 or more can never be
  significant, so it stays out of the multiplier: its `p_holm` and
  `p_holm_floor` are `null`, and the other rows are corrected as if it were
  not there. Three notes under a comparison keep a row from being
  misread, and change no delta, interval or p. A gate or score row of 2+ tasks whose
  interval includes 0 is inconclusive, not evidence of no effect: the note
  gives `mde`, a planning figure: an approximate, uncorrected t-based estimate,
  `(t(0.975, n-1) + t(0.80, n-1)) * sd / sqrt(n)` over the per-task deltas, of
  the mean delta a one-sample t test at the uncorrected two-sided 5% level
  detects with 80% power at that spread, the t quantiles at `n-1` degrees of
  freedom (the note prints it at 3 decimals, and in scientific notation at 2 significant digits below 0.0005, as `2.6e-12`, and from 1e6;
  every row has `mde` under `data` in `--json`; `null` for one task, for deltas with
  no spread (then no note), or for a figure that leaves the float range (the note then names the changed-task or Holm floor where one keeps p above 0.05, and says nothing otherwise). It is not the power of the sign-flip test nor
  of the Holm-corrected decision; a Holm-calibrated figure would depend on the
  other rows' observed p, which a figure for planning the next run's task count
  cannot know. The sign-flip p over k changed (non-tied)
  tasks cannot go below `2 / 2^k`, so with 5 or fewer no effect of any size
  reaches p < 0.05: `mde` is `null` there too, and the note says how low p can
  go instead (`with 3 changed tasks the sign-flip p cannot go below 0.25: no
  effect can reach p < 0.05 here`). Holm's correction can lift that floor: a
  gate or score row's `p_holm_floor` is its `p_holm` with its p put at that
  floor and the other p of the family as observed (in every `--json` row under `data`;
  `null` on a descriptive row, one with every task tied or one under the
  floor rule), and where it is not below
  0.05, `mde` is `null` and the note names Holm instead (`with Holm over 2
  rows that can reach p < 0.05, p_holm cannot go below 0.0625 here: no effect
  can reach p_holm < 0.05`); a family of one row is the raw rule. `p_holm_floor` decides only
  whether `mde` is given, not its size. A gate or score row whose interval
  excludes 0 while its `p_holm` is 0.05 or more (Holm's correction lifted its p
  across 0.05; the interval agrees with the raw p, and Holm's step-down has no
  interval to match) has `interval_p_disagree` `true` and a note: the interval
  is uncorrected; `p_holm` decides this row. So does a `tango_score` or
  `tango_score_clustered` row whose interval excludes 0 while its `p_holm`, or its
  raw p outside Holm's family, is 0.05 or more, or includes 0 while that p is below
  0.05: the note then says the interval is Tango's score interval, not
  the sign-flip test's, and names the p that decides the row. The inconclusive note gives way to
  it. Descriptive rows with p below 0.05 are named on one line: their p is
  uncorrected and outside Holm's family. `--task ID` (repeatable) compares only
  those tasks: an id no finished cell of the batches has is refused, the tasks
  left out are not listed as unpaired nor their cells as missing (a missing
  cell's task is the one its `meta.json` records, else, for a cell only
  `plan.json` names, the longest task id of the batch's finished cells that its
  name starts with followed by `__`; a cell of neither is missing only without
  `--task`), the `--json` summary, under `data`, records the
  selection as `task_filter` (`tasks`, and `of`, the number of tasks of the
  batches that have a finished cell, the ids `--task` can name, and
  `dropped_arms`: without `--arm`, the arms with no finished cell among the
  selection, which drop out of the comparison, `[]` with `--arm`; `null`
  without `--task`), and the text header says `tasks: N of M (--task)` and,
  under it, `not compared, no finished cell among the --task selection: <arms>`. A gate or score comparison carries `headroom`:
  `ceiling` (both arms at 1.0 or the task's `score.max` on every paired
  task), `floor` (both at 0 on every one), `near_ceiling` (the baseline at
  the top on all but at most one of 2+ tasks and the treatment nowhere below
  it), else `null`; a grader failure in either arm also gives `null`, as does
  an agent outage (an error result with no turn count or at most one turn, or
  a harness that exited non-zero without reporting a turn and was not killed
  at its timeout): neither is a measurement. A pair
  is at the top only when both arms reach it and tie: a score past `score.max`
  is an effect, not a top. The text prints a note under a flagged comparison. A
  zero delta there means no room to move, not no effect. Cost, turns and
  metric rows have `headroom` `null`.
  The top of a score task is the `score.max` that `repo run` records in
  `result.json` as `score_max`: a batch run before that has no known top, so
  its score rows are never `ceiling`, and arms whose tops differ are on two
  scales and get `null`. `BATCH/ARM` takes an arm from one batch only, so two
  batches of the same arm (for example two revisions of the guidance) compare
  too; two selectors of the same cells are refused. A `--metric` no finished
  cell reports as a number or boolean is refused. `--metric judge:recall_judged`
  reads each cell's `hits_judged.json` (`repo hits judge`, above) instead of
  `grade.json`; any other `judge:` name is refused with exit 2. A cell reports
  it only when the file is a `repo_hits_judged.v1` JSON object whose `cell`,
  `task`, `arm` and `model` are the cell's own, whose `recall`, `n_threads`
  and credited (thread, finding) pairs, with the `comment` and `message` cuts
  each pair records, equal the cell's `grade.json` ones now
  (else the cell was regraded since judging, even to the same recall or with a thread or finding reworded within the 200 characters of `comment` and `message` the grade keeps (a later change, or one to a finding's rule or evidence, is not seen): the file is stale, and `repo hits judge` removes such files only
  when it runs again; a file written before the pairs recorded the cuts is
  checked on (thread, finding) only), and whose `recall_judged` is a finite number. Any other
  cell (no file, a stale file, another cell's file, a null `recall_judged`
  from an unjudged pair or a cell with no gold thread, a file that cannot be read, is not JSON or is not
  `repo_hits_judged.v1`) does not report it, as a cell lacking a `grade.json`
  metric does: it is left out of its task's mean and `n`, and a null is never
  read as 0. `--json` gives, under `data`, `judged_cells` (`null` without a `judge:` metric):
  `metrics`, the `judge:` names asked for, and `arms`, per compared arm its
  `cells` (of the compared models) and the counts `read`, `no_file`, `not_judged`
  (no file, and a cell `repo hits judge` never judges: a grader failure, a grade
  without `matches`, or another grader), `stale`,
  `other_cell`, `no_threads`, `unjudged` and `unreadable`, and `judges`, per
  compared arm the judges (`provider/model`) of its cells read; when the
  compared cells read name more than one judge, compare warns, as it does when
  the arms differ in another stamp. The text prints one line per arm
  with a cell not read (`judge:recall_judged, guidance:none: 18 of 26 cells
  read (5 no hits_judged.json, 2 stale: regraded since judging, 1 with an
  unjudged pair); run repo hits judge again`; the hint is left off when every
  cell not read has no gold thread, whose null a rerun writes again, or is
  `not_judged`, which a rerun leaves without a file). When no
  selected cell reports it, the refusal (exit 2) gives those counts and, unless
  every cell is one of those two, says to run
  `repo hits judge <batch> --judge PROVIDER/MODEL` first. `hits_judged.json`
  carries no calibration, so compare cannot tell whether a person's labels
  backed the judge: the text adds one note, that the figure is a judge's
  labels of the credited pairs, at most each read cell's `recall` (the
  `recall` row also averages the cells not read, so the two rows cover
  different cells when a per-arm line is printed), and uncalibrated unless
  `repo hits judge --labels` reported agreement for these arms. `--ledger`
  passes no `--metric` to its rule verdicts. Tasks left out are listed as
  unpaired with the reason: no cells in one arm, a task that is gated in one
  arm and score-only in the other, or a measure (such as a metric) one arm
  lacks. A metric's `n_baseline`/`n_treatment` count the cells that report it.
  With repeated cells per task (from `repo run --reps N`), two descriptive measures read the repetitions themselves:
  `--pass-k K` adds `pass^K`, the chance K of a task's cells all pass its gate
  (`C(c,K)/C(n,K)`; a task with fewer than K cells has none), so an arm that
  moves a task from 2/3 to 3/3 is told apart from one that moves the rate
  without making any task reliable; `--path-stability` adds `path_distance`,
  the mean order distance of the cells' tool paths from `events.jsonl` (0 same
  steps in the same order, 1 nothing in common; see
  [run-consistency.md](run-consistency.md)). A steadier path is not a better
  one: read it beside the gate.
  The output names the batches behind each selector and each batch's pin
  (`tree`, `eval_dir`, `image`, `graders` from `_eval/batch.json`) with its cells'
  harness versions, and warns when a bare `ARM` pools several batches, when a
  batch of a comparison has no pin, or when the two arms ran from different
  `eval_dir`, `image` or `graders` pins or harness versions. An image `repo run` tagged
  from the tree (`dokimi/<id>:<sha>`) follows the tree, so two revisions are
  not warned about it; an `--image` of its own is compared. `repo report` warns
  (`model_mismatch` in its summary) when a cell's `model_resolved` is another
  model than the one requested; a snapshot of the requested id (`-20250929`,
  `@20250929`) or its provider-prefixed form is the same model, `-v2` against
  `-v3` is not. `repo compare` warns the same way when the two arms of a
  comparison were answered by different models.
  A `guidance:rev:` arm may have seen a replay task: guidance written after
  the task's review can encode it (issue #290). `repo compare` checks every compared
  arm, baseline or treatment, whose cells' `meta.json` has `arm_rev` (or whose
  name starts with `guidance:rev:`), over its tasks whose cell `task.json` has
  `public_at` or `source_pr` (§4.6; a task none of whose cells has a
  `task.json`, which a host error before the trace is parsed leaves out, is
  unknown),
  and `--task` narrows it as it does the comparison. A task is flagged **by
  date** when a guidance file that applies to it has its `guidance_latest`
  commit `committed` after the task's `public_at`, compared as times. A file
  named `AGENTS.md`, `CLAUDE.md`, `CLAUDE.local.md` or `GEMINI.md` below the
  root applies to a task whose `patch_files` has a path under its directory
  (one in a `.claude/` directory counts for that directory's parent); any
  other guidance path (`.claude/rules/*` whatever its name, `.github/copilot-instructions.md`,
  a skill) applies to every task, which errs on the strict side, and so does
  every file to a task with no `patch_files` (its entry says `scoped: false`).
  A file also applies where a file whose `@` import chain reaches it
  (`guidance_imported_by`, §3) applies: one the chain of a root file (`CLAUDE.md`,
  `.claude/CLAUDE.md`, `AGENTS.md`, ...) reaches applies to every task, and one only nested files import applies
  under their directories as well as its own; the entry's `via` names the
  importer that made it apply. An `arm_rev` with `guidance_latest` and no
  `guidance_imported_by` (a batch from before it was recorded) is read by
  directory alone, so a nested file another one imports can be missed there;
  the arm's `imports_unrecorded` is `true` and the text says so.
  A task is flagged **by name** when a `guidance_commits` subject names its
  PR: `#<source_pr>`, or `<source_pr>` after `PR`, `PR#`, `PR #` or `GH-`
  (any case: `pr#3103`, `PR 3103`), not preceded by a word character, `/`, `.` or `-`,
  `<owner>/<repo>#<source_pr>` of the task's own `source_url`, or that PR's
  URL (its host not glued to a longer name), none followed by a digit
  (`#31030`, `other/repo#3103`, `other/repo-#3103` and `notgithub.com/<owner>/<repo>/pull/3103`
  do not name `#3103`); no other text is compared, and a task with no `source_pr` has no
  PR to be named. With `guidance_commits_truncated` the
  name check covered only the newest 200 commits, and the output says so; as
  the list is newest first by committer date, a task none of them names is
  unknown by name when its `public_at` is missing or earlier than the oldest
  kept commit's `committed`, and clean otherwise. A
  task is **unknown** when a flag cannot be read: no `public_at` (unknown by
  date, still checked by name), a `patch:` arm (it has no history), an
  `arm_rev` with no `guidance_latest` (a batch from before it was recorded),
  or a `meta.json` or `task.json` of the wrong shape; the reason is given.
  Cells of one task may differ (pooled batches): a flag any cell sets counts,
  and a cell with no `task.json` whose `arm_rev` no checked cell of the task
  has leaves the task unknown, as its history was not read.
  The `--json` summary's `leak`, under `data`, holds one entry per checked arm (`[]` when
  none is): `arm`, `kind` (`guidance:rev` or `patch`), `revisions` (each
  `rev` and `sha`), `checked`, `not_checked` (the arm's other tasks, whose
  `task.json` is not replay-style), `by_date` (task → the latest applicable
  commit that tripped it: `path`, `sha`, `committed`, `public_at`,
  `scoped`, and `via` when an import made the file apply), `by_name` (task → the commit shas), `unknown` (task → reason),
  `clean` (flagged by neither and not unknown), `names_truncated` and `imports_unrecorded`. The
  text prints per checked arm a line of the counts, the tasks flagged by name
  with their commits, the tasks flagged by date through an import with the file
  and its importer (`sub/CLAUDE.md via CLAUDE.md`), and, when some tasks are flagged and some are not, the
  clean ones and the `not_checked` ones as `--task` options, to compare
  without the flagged tasks; a task another arm flags or reports unknown is
  left out of them. The
  flags change no delta, interval, p or exit code.

CI for a repository: `.github/workflows/repo-eval.yml` is a reusable workflow
that runs the no-LLM checks on the caller's checkout and needs no secret.

- `validate` runs `eval check --schema-only` and gates the other jobs; `scan` runs `repo scan`
  (report only by default; `scan-baseline: base` adds, on a `pull_request` event, a scan of the base commit (`HEAD^1` of the test merge commit, a checkout of depth 2) whose report goes to the head scan as `--baseline`, and uploads it as `repo-baseline.json`; the head scan runs without it, with a notice, when the base has no manifest, and with a warning when the base scan fails; on a `push` event it scans `github.event.before` instead (a checkout of the whole history), and with `scan-fail-on: fail` gates the head twice, without that baseline (uploaded as `repo-scan-no-baseline.json` and `repo-readiness-no-baseline.json`, its annotations added when only it fails) and with it (`repo-scan.json`, the one the summary and the annotations read), so the push fails on every failed claim and on a claim it turned from resolved to `fail_regressed`; when `before` is all zeros (a new branch), is not in the clone (a force push) or has no manifest, one head scan runs without a baseline, with a notice; on a `merge_group` event (a checkout of depth 2) it scans `HEAD^1` of the merge group's head as on a pull request, one head scan with that baseline, when `HEAD^1` is `github.event.merge_group.base_sha`, the group's parent commit: so in a squash or a merge queue, where the parent of a group behind another one is that group's head, not the tip of the branch; when `HEAD^1` is another commit (a rebase queue with a pull request of several commits), when the head has no parent or when `base_sha` is empty, the head scan runs without a baseline, with a warning that names the case, and the log names the base commit scanned and `base_sha` either way; `scan-fail-on: fail` passes `--fail-on fail`, so a failed claim or an incomplete scan fails the job after the summary and the artifact are written, and an unresolved claim never does; `scan-online: true` adds `--online` to the head scans, not to the scan of the base (§8.3: a dead `http(s)` link is a `link-dead` warning in the summary and the annotations, never a failure). A gate that passes carries `verdict: pass`, so the summary reads `pass` instead of `report_only`. Report: the claim counts, the failing claims and the unresolved claims that are not ignored go to the job summary (the Source column reads `repo-scan.json`, not the runner's path), and the log carries the counts too, as a `::notice title=repo scan::claims: <total> (ok <n>, unresolved <n>[ (<n> ignored)], fail <n>)` line that leads the annotations and ends with `; baseline: <new> new fail, <known> known, <fixed> fixed` when the report holds a `baseline` block, so a reader of `gh run view --log` has them without the artifact; the
  `repo_readiness.v1` report to an artifact; a failing claim is a `warn` finding (an `error` finding under `--fail-on fail`, unless the baseline holds it, then `info`; `--format annotations` emits it as `::error file=...,line=...` and `--format sarif` as `error`) and an unresolved one an `info` finding,
  so `--format annotations` emits an unresolved claim as a `::notice` and `--format sarif` as a `note`, and neither changes a count or an exit code;
  a claim `unresolved_ignored` by `scan.toml` (`.github/dokimi/` or `.dokimi/`) is no finding, an unused or redundant `[[ignore]]` entry is an `info` finding, and with `--baseline` a claim whose status changed since the baseline and has no finding by its new status (not a failing claim, not an unresolved one that is not `unresolved_ignored`) is a further `info` finding `baseline-changed` at its line, the first 20 of them; `tasks-check` runs `eval check`
  for each selected task in a job of its own (docker; the image is built from the
  manifest's Dockerfile), and uploads `check.json` and the grade logs. If the job is
  cancelled by its `timeout-minutes` before the check finishes, the Summary step
  writes a `check.json` with the verdict `timeout` for the task. With `allow-unsupported`, a job
  whose check.json holds only a host miss (`unsupported` by `host`) passes, with a `::notice` and a
  summary line `skipped: unsupported on this runner (<reason>)`; the `tasks-gate` job, which runs only
  with `allow-unsupported` and after `tasks-check`, then fails the run when
  no selected task has a verdict other than `unsupported` (`N of M selected task(s) checked`). Without
  the input the job fails, as `eval check` does. Local `eval check --allow-unsupported` is unchanged.
- `tasks: changed` (the default, also for an empty value) checks, on a pull request, the tasks whose
  directories it touches, plus `smoke-tasks` (empty: every task) when it changes
  the eval directory outside its tasks (Markdown there is excepted, unless it is the manifest,
  the calling workflow file or under a `smoke-paths` entry), the manifest, the calling workflow
  file or a path under `smoke-paths` (entries are space- or comma-separated prefixes,
  normalised like the manifest path; keep the trailing slash for a directory). A file in
  the tasks directory that is not under an existing task (a shared helper, or the files of
  a deleted task) does too. On a push it diffs against the previous tip, on any other event
  it checks every task. `all` or a list of
  task ids selects directly; `exclude-tasks` always drops tasks.
- Pin dokimi once, in `uses:`, by a commit SHA or a release tag. `dokimi-ref` is empty by
  default, which means the commit of the called workflow (`job.workflow_sha`), so a bot that
  bumps the `uses:` line, such as Dependabot (which names a reusable workflow by its path,
  `intel/dokimi/.github/workflows/repo-eval.yml`), bumps dokimi whole. An explicit
  `dokimi-ref` (a SHA or a tag; a branch is refused) is still taken; it is required on
  GitHub Enterprise Server, which has no called-workflow commit. The workflow installs
  `dokimi @ git+https://github.com/intel/dokimi@<sha>#subdirectory=dokimi` with
  that commit's hashed dependency lock (`pip install --no-deps --require-hashes`), so a rerun checks with the
  same framework and dependencies. `validate` and `scan` install the core lock (`scan` with `scan-online: true` installs the full lock, since `--online` imports httpx),
  `requirements-core.lock.txt` (`deps: core` of `actions/setup`): PyYAML, jsonschema, regex,
  markdown-it-py, packaging and their dependencies. This lock covers
  `eval check --schema-only`, `repo scan`, `report summary`, and offline `skill drift` replay.
  `tasks-check` installs `requirements.lock.txt`
  (the `deps` default, `full`). Moving the pin is a change to the calling
  workflow, so it runs the smoke set. The ref must contain `actions/setup`: a
  ref from before that action fails at "Set up dokimi". The action is checked out at that ref, so a ref
  from before the `deps` input has an action that ignores it and installs the full lock. The core
  install fails only when the ref's action knows `deps` and the package repository's copy of the ref
  (`dokimi-repository`) has no `requirements-core.lock.txt`. actionlint 1.7.12 reports
  `job.workflow_sha` and `job.workflow_repository` as not defined, which matters only to a
  repository that lints a copy of this workflow. A caller that needs a feature no release has yet
  (`scan-fail-on`, `scan-baseline`, `scan-online`, `gitignored`) pins a `main` commit and bumps it by hand; it adds
  `ignore: [{dependency-name: "intel/dokimi/*"}]` to its Dependabot config, since
  `intel/dokimi` alone does not match.
- Other inputs: `manifest`, `scan-fail-on` (empty: report only; `fail`; any other value is refused), `scan-baseline` (empty: the `scan` job as it is; `base`: on a `pull_request` event scan the first parent of the checkout's test merge commit first and pass that report as `--baseline`, on a `push` event scan `github.event.before` and gate the head without and with that report (all zeros, a commit not in the clone or one without the manifest: no baseline, with a notice), on a `merge_group` event scan the merge group's parent commit as on a pull request (a squash or a merge queue; a group of a rebase queue whose head's first parent is not `github.event.merge_group.base_sha`: no baseline, with a warning), and on a `workflow_dispatch` or `schedule` event scan with no baseline; any other value is refused), `scan-online` (empty: offline; `true`: `--online` on the head scans, the scan of the base stays offline; any other value is refused), `max-parallel` (4), `warm` (`--warm`, for a cache that
  starts empty on every runner), `runs-on` (`ubuntu-latest`), `timeout-minutes`
  (180, per task), `dokimi-repository` (the package installed) and
  `dokimi-action-repository` (where the setup action is checked out, at
  `dokimi-ref`). Both default to the called workflow's repository
  (`job.workflow_repository`), so a caller of a fork's workflow gets the fork's action and
  package without setting either; an explicit value wins. Where the context has no workflow
  repository (GitHub Enterprise Server), both default to `intel/dokimi`, as before.
  Each job adds the checkout, `.dokimi-action/`, to the caller's `.git/info/exclude`, so `repo.dirty`
  describes the caller's tree and not the action's checkout, and the scan does not resolve a path
  or an identifier claim through the action's files.

```yaml
# .github/workflows/agent-evals.yml in the repository
name: Agent evals
on:
  pull_request:
    paths: ['dev/agent_evals/**', '**/AGENTS.md', '.github/workflows/agent-evals.yml']
  schedule:
    - cron: '0 3 * * 0'
  workflow_dispatch:
permissions: {}
jobs:
  evals:
    permissions:
      contents: read
    uses: intel/dokimi/.github/workflows/repo-eval.yml@<sha>  # vX.Y.Z
    with:
      manifest: dev/agent_evals/repo-eval.yaml
      smoke-tasks: build_kmeans_host fix_finiteness_mut review_seeded_fc
      max-parallel: 4
      warm: true
```

A caller that only checks the claims of its guidance files (a guidance-only manifest, `scan-fail-on: fail`, `.github/dokimi/scan.toml`) is shown in [Check the guidance in CI](start/repositories.md#check-the-guidance-in-ci).

dokimi runs the workflow on its own `.agent-eval/` (`repo-eval-self.yml`), with
the commit under test as `dokimi-ref`, and its own repository for both repository inputs.

## Command notes

### Validate the inputs

Validation checks the manifest and each `task.json` against one repository snapshot
(with git history, every task base must resolve and the guidance globs are
evaluated at each base). See §4.4 for the `repo_static.v1` schema and §2.1 for suite manifests that refer to other repositories.

```bash
python cli.py eval check --schema-only <dir | dir@rev | url@rev> --manifest <path> [--json] [--fail-on warn|fail]
python cli.py repo fetch <url@rev> [--json]     # bare, blob-less clone cached per URL
```

Under `--json`, `eval check --schema-only` has an error gate that no flag turns off, so a run that did not fail is a passed gate: its document and its one subject carry `verdict: "pass"` (`status: "complete"`), and `dokimi report summary` reads `pass`. A run that fails (an error, or a warning under `--fail-on warn`) has `status: "failed"` and a null verdict.

### Probe a harness profile

Select a profile (§6) and the loading scenarios to exercise (§7).

```bash
python cli.py repo reach <source> --manifest <path> --model <id> [--harness claude-code|codex|copilot|copilot-review|<profile.yaml>] \
    [--bin <cli>] [--scenarios root,cwd,read[,shadow]] [--only <scenario>] [--dry-run]
```

With `--json`, stdout holds one `cli_output.v1` document: the `guidance_reach.v1` payload under `data`, or the plan
under `data` with `--dry-run`. A scenario that errored makes it `status: failed` and exit 1. A `--format receipt` run
writes the receipt body to the file named by `artifacts.receipt`. Use that file to read the receipt.
`--from` reads the saved probe and costs nothing.
If writing a probe or receipt fails, the failure document retains the completed probe and its cost.
It lists any artifact written successfully. A failed probe write exits 5 and a failed receipt write exits 1.

### Scan guidance and estimate its size

```bash
python cli.py repo scan <source> --manifest <path> [--static <repo_static.json>] [--out readiness.json] \
    [--out-dir DIR] [--json] [--fail-on fail] [--baseline <earlier readiness.json>] [--online]
```

`--online` checks the `http(s)` links of the scanned files over the network, as warnings only (§8.3).

`--out-dir DIR` runs the scan in a [run directory](run-directories.md#repo-scan) of its own: `run.json`,
a plan of one cell and its result beside `repo_readiness.v1.json`, so `runs list`, `runs show`,
`runs export` and `runs baseline save` take it as one run.

`repo budget` sizes what the tree puts into an agent's context (no manifest,
no LLM call): root CLAUDE.md files and their `@` imports plus the skill listing at
start (AGENTS.md files and their imports too, unless a root CLAUDE*, `.claude/CLAUDE.md` or
`CLAUDE.local.md` turns them off), nested guidance lazily, skill bodies on demand, and AGENTS.md
files a root CLAUDE* turns off, or a CLAUDE.md, `CLAUDE.local.md` or `.claude/CLAUDE.md` in the
AGENTS.md file's own directory (not one in a parent below the root). Both rules hold only with a profile that sets
`guidance.claude_displaces_agents`, as `claude-code` does: with `copilot`, a root AGENTS.md is `start` beside a root CLAUDE.md. Imports are followed only with a profile that
declares `guidance.imports` (`claude-code`; it is null for `codex` and `copilot`). For a profile with `guidance.claude_rules` (`claude-code`),
`.claude/rules/**/*.md` files are `rule` entries: at start in the root `.claude/rules/` unless
their frontmatter's `paths` names a pattern, lazily then and in a subdirectory's `.claude/rules/`; a rule a root CLAUDE.md or AGENTS.md
imports is `start` whatever its `paths`;
an `@` path in a rule is not followed, unless a CLAUDE.md or AGENTS.md imports the rule: then its `@` imports are followed, transitively and within the hop limit.
A root import loads the rule at start; a nested CLAUDE.md import loads it lazily, when that nested file is read. The `start` total is not an upper bound:
it is too low by what it does not count (non-`.md` imports, skills behind a linked directory, rules behind a
link at or below `.claude/rules` to a directory or a root `.claude` link, or a submodule there, which warns, nested `.claude/skills/` skills, and
imports past the profile's `guidance.import_max_depth`, four hops for Claude Code, which warns
naming what was skipped), and too high by whatever the harness cuts from the skill listing.
Usage:

```bash
python cli.py repo budget <source> [--harness claude-code] [--out FILE] [--json] [--fail-on warn]
```

`--out` carries the inventory as a `repo_budget.v1` artifact (`schemas/repo_budget.v1.json`), stamped with its
`schema_version`; `--json` prints the same artifact under `data` of a `cli_output.v1` document. With `--fail-on warn`, a run that
passed carries `verdict: "pass"`, so `dokimi report summary` reads `pass`; without `--fail-on` the verdict is null (report only), and a failed gate has `status: "failed"` and a null verdict.

`repo inspect` (§8.1) needs no manifest: a static look at what the tree offers an agent.

```bash
python cli.py repo inspect <source> [--index index.scip] [--out environment.json] [--json] [--large-bytes N] [--fail-on warn|fail]
```

`--manifest-file <local.yaml>` on `eval check`, `scan` and `reach` reads the manifest
from outside the tree, for a repository that has not added it yet. `scan` and `reach`
need only `guidance`; given neither a manifest in the tree nor `--manifest-file`, they
check the default, `guidance: {instructions: all}` (every instruction file `repo inspect` lists), and say so on stderr. There `scan` also checks the
Markdown files Claude Code loads with them, which `repo budget` lists as `rule` and
`import` for the `claude-code` profile: `.claude/rules/**/*.md` and the files a CLAUDE.md
`@` import chain reaches. It also checks a committed `CLAUDE.local.md` that nothing imports (a gitignored one is not
in the tree), because Claude Code loads it with the project's guidance. Every rule file is checked, loaded or not:
a rule whose `paths` pattern is invalid is counted lazy by `repo budget`, and a stale path in it is still stale.
A rule the tree cannot list (a link to the rules directory, a root `.claude` link, a submodule at `.claude` or under
`.claude/rules`, a dangling link) makes the scan `incomplete`. They are named by path, so a tree without them gets no warning.

### Check a task and run a comparison

For the workspace and container requirements, see §3 and §1.1. The grader emits `repo_grade.v1` (§4.2). Run the self-check (§4.3) before starting agent runs.

```bash
python cli.py eval check <source> --manifest <path> [--task <id>] [--warm] [--allow-unsupported]
python cli.py repo run <source> --manifest <path> --arm guidance:raw --model <id> --reps N --name NAME \
    --egress-proxy
python cli.py repo report <out>/<batch>
python cli.py repo compare <out>/<batch> --baseline guidance:none
```

See [Running](#9-running) for the supported network policies. Running the
`static` entry point, the regrade sample of §4.2 and splitting by base date
against a model's cutoff are pending.
