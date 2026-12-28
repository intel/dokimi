<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Check repository guidance

For maintainers who want coding agents to navigate, build, test or review their repository more reliably.

## 1. Run a free scan

After [installation](README.md):

```bash
dokimi repo scan /path/to/your/repository
```

**Input:** your local repository. **Cost:** no LLM calls. **Result:** findings about paths, commands and identifiers referenced by guidance. The text output lists only the `fail` claims and counts the `unresolved` ones; add `--json` to list every claim with its file, line and reason. Review `fail` and `unresolved` claims against the actual repository, correct stale instructions, and rerun. The scan does not establish that every instruction is semantically true or that the agent follows it.

A manifest is not required for the initial scan. See [the review workflow](../reviewing.md#a-repositorys-agent-setup) for default guidance discovery and an explicit manifest.

### Follow one finding through a fix

After installing Dokimi, create a temporary repository tree with a real build guide and one stale reference in its instructions. Run the commands in the same shell session so the second scan can reuse the directory.

Run this in a POSIX shell with `dokimi` on your path.

```bash
sample=$(mktemp -d)
mkdir "$sample/docs"
printf '%s\n' 'Run the build from the project root.' > "$sample/docs/build.md"
printf '%s\n' 'Follow `docs/old-build.md`.' > "$sample/AGENTS.md"
dokimi repo scan "$sample"
```

In Windows PowerShell, run this from the directory where you installed Dokimi into `.venv`.

```powershell
$sample = Join-Path ([System.IO.Path]::GetTempPath()) ("dokimi-scan-" + [guid]::NewGuid())
$docs = Join-Path $sample 'docs'
New-Item -ItemType Directory -Path $docs -Force | Out-Null
Set-Content -LiteralPath (Join-Path $docs 'build.md') -Value 'Run the build from the project root.' -Encoding Ascii
Set-Content -LiteralPath (Join-Path $sample 'AGENTS.md') -Value 'Follow `docs/old-build.md`.' -Encoding Ascii
& .\.venv\Scripts\python.exe -m dokimi repo scan $sample
```

Look for `FAIL AGENTS.md:1 [path] docs/old-build.md`. The scanner found the directory and identified the missing file. In your own repository, check where the guide actually lives before changing the instruction. In this example the correct target is `docs/build.md`. Fix the reference and rescan.

```bash
printf '%s\n' 'Follow `docs/build.md`.' > "$sample/AGENTS.md"
dokimi repo scan "$sample"
```

Use these commands for the same fix in Windows PowerShell.

```powershell
Set-Content -LiteralPath (Join-Path $sample 'AGENTS.md') -Value 'Follow `docs/build.md`.' -Encoding Ascii
& .\.venv\Scripts\python.exe -m dokimi repo scan $sample
```

The claim summary changes from `ok 0, unresolved 0, fail 1` to `ok 1, unresolved 0, fail 0`. The scan confirms that the corrected path in `AGENTS.md` resolves. To see whether your coding agent actually receives the instruction, continue with the reach probe below.

### Check the guidance in CI

To check the claims of your `AGENTS.md` files on every pull request, with no model and no secret, call the reusable `repo-eval.yml` workflow with a guidance-only manifest. The manifest names the guidance files and nothing else:

```yaml
# .github/dokimi/repo.yaml
schema: repo_manifest.v1
id: <repo>
source: {url: https://github.com/<owner>/<repo>}
guidance:
  instructions: all                # every instruction file `dokimi repo inspect` lists
  also_scan: ["CONTRIBUTING.md"]   # docs the guidance points to for its steps
```

For a repository that wants fewer files, replace `instructions: all` with `globs` (for example `globs: ["**/AGENTS.md"]`). Keeping both only adds files: `globs` beside `instructions: all` is read together with every instruction file.

List under `also_scan` the docs your guidance sends an agent to for setup, build, test or CI steps (`CONTRIBUTING.md`, `ci/README.md`). The scan checks their claims too, without counting them as guidance files (the first line of the scan says `1 guidance file and 2 also_scan docs`), and a missing one makes the scan incomplete.

The caller:

```yaml
# .github/workflows/agent-guidance.yml
name: Check agent guidance (dokimi)
on:
  push:
    branches: [main]
  pull_request:
  workflow_dispatch:
permissions: {}
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}
  cancel-in-progress: true
jobs:
  dokimi:
    permissions:
      contents: read
    uses: intel/dokimi/.github/workflows/repo-eval.yml@<sha>  # vX.Y.Z
    with:
      manifest: .github/dokimi/repo.yaml
      scan-fail-on: fail
      scan-baseline: base   # optional: on a pull request or in a merge queue, fail only on the claims it brings; on a push, also on the names it breaks
```

`scan-fail-on: fail` fails the job on a `fail` claim or an incomplete scan; without it the scan only reports. An `unresolved` claim never fails the job. A guidance-only manifest has no tasks, so the task jobs have nothing to check.

The scan makes no request, so a dead `http(s)` link in the guidance, such as a page of the documentation site that moved, passes it. Add `scan-online: true` to have the job probe those links: a link that answers 404 or 410 is then a `link-dead` warning at its file and line in the job summary and the annotations. It is a warning only, whatever `scan-fail-on` says, so a site that is down for a minute fails no pull request. The request carries no credentials: pages of the repository that `source.url` names are skipped, but a link to another private repository answers 404 and is reported. The scan of the base commit that `scan-baseline` makes stays offline. The same check runs locally as `dokimi repo scan . --manifest .github/dokimi/repo.yaml --online` ([what it requests](../repo-evaluation-contract.md#83-links-over-the-network-repo-scan---online)).

With `scan-fail-on: fail` alone, a pull request fails on every failed claim of the tree, whether it brought the claim or not. For a required check that fails a pull request only on the drift it brings, add `scan-baseline: base`. On a `pull_request` event the job then scans the base commit (the first parent of the test merge commit that the checkout holds) and passes that report to the head scan as `--baseline`; the log's claims notice ends with `; baseline: <n> new fail, <n> known, <n> fixed`, the summary shows ``baseline of `repo-scan.json`: <n> new fail, <n> known, <n> fixed``, and the baseline report is uploaded beside the scan report. On a `push` event the job scans `github.event.before`, the commit the branch held before the push, checking out the whole history for it, and with `scan-fail-on: fail` scans the head twice: without that baseline, so a push to the default branch still fails on every failed claim, and with it, so the push also fails on a claim that resolved before it and resolves nowhere after it. That catches two pull requests that each pass and break a name together once both are merged, such as one that adds `helpers.py` to the guidance and one that renames the file. The log's claims notice, the summary and the uploaded `repo-scan.json` are those of the scan with the baseline, as on a pull request, with the scan of `before` uploaded as `repo-baseline.json`; the scan without the baseline is uploaded as `repo-scan-no-baseline.json`, and when only it fails, its annotations follow, since the baseline report shows a failure the commit before held as a notice. When `before` is all zeros (a push that opens the branch), is not in the clone (a force push removed it) or has no manifest, the head scan runs once without a baseline, with a notice. A merge queue gets the baseline too, once the caller has a `merge_group:` trigger of its own, which the sample above leaves out: on a `merge_group` event the job scans the merge group's parent commit (`github.event.merge_group.base_sha`: the tip of the branch, or the group ahead in the queue) and gives the head scan that report, so a required check judges the drift the queue entry brings, as on `pull_request`. That holds for a queue that squashes or merges. In a queue that rebases, the first parent of a pull request of several commits is its own previous commit, so the head scan runs without a baseline, with a warning that names both commits, and fails on the base's known failed claims too. On a `workflow_dispatch` or a `schedule` event the input changes nothing. When the base commit has no manifest (the pull request that adds the caller), or its scan fails, the head scan runs without a baseline, with a notice or a warning. The gate counts failed claims: a claim that resolved at the base and resolves nowhere at the head, such as a path under a renamed directory, is a new failure (`fail_regressed`). The other limits of `--baseline` apply: a claim that changes to `unresolved_ignored`, `unresolved_identifier` or another unresolved status the gate does not count, and a pin bump or a manifest change that adds, drops or reopens claims, leave no trace in it (#1886).

Settle the claims that are not stale in `.github/dokimi/scan.toml`, next to the manifest. The scan reads one file: `.github/dokimi/scan.toml`, or `.dokimi/scan.toml` only when the first is absent. When both exist, the settings of `.dokimi/scan.toml` are not applied and the report warns; the files are not merged, and a broken first file does not fall back to the second:

```toml
# a backticked name that no tracked non-doc file has is a failed claim, not unresolved_identifier
identifiers = "fail"

# a name the guidance gives that a tracked .gitignore ignores (a build output)
gitignored = "ignore"

# a path that starts with a declared dependency
dependencies = "ignore"

# an output that a tracked build file declares (a custom command, a configured file, an executable), or a file the root pyproject.toml declares as generated
generated = "ignore"

# a claim no .gitignore rule covers: an external identifier, a path in a sibling repository
[[ignore]]
pattern = "../sibling/*"   # fnmatch on the claim text
kind = "path"              # optional
reason = "lives in the sibling repository"   # required

# a doc the guidance names, or an instruction file, that the scan leaves out on purpose
[[unscanned]]
path = "CHANGELOG.md"      # fnmatch on the tree path
reason = "release history, old paths on purpose"   # required
```

A claim settled this way is counted as `unresolved` and `ignored`, not as `fail`. An `[[unscanned]]` entry keeps the file in the report with its reason and drops it from the `named by the guidance, not scanned` notice or the `instruction file not scanned` warning; a doc that gives no claim leaves the notice without one. A key the file does not know, or an `[[ignore]]` without a `reason`, discards the whole file and makes the scan incomplete, so `scan-fail-on: fail` fails until it is fixed. A `scan.toml`, `scan.yaml` or `scan.yml` directly in `dokimi/`, `.dokimi/`, `.github/dokimi/` or `.github/` (other than the two paths above) is not read, and the report names it in a warning.

Nothing requires the file unless the manifest names it: a pull request that deletes it scans with the defaults, and with `scan-baseline: base` the report only warns (`scan settings weaker than at the baseline: .github/dokimi/scan.toml removed; ...`) and counts the base failures that the defaults no longer fail as `demoted`. Once the file is in the tree, name it in the manifest, under `guidance`:

```yaml
guidance:
  instructions: all
  scan_config: .github/dokimi/scan.toml   # or .dokimi/scan.toml: the file the scan must have read
```

A pull request that deletes the file, or moves it to another path, then gives an incomplete scan, and `scan-fail-on: fail` fails the job, with or without a baseline: `scan incomplete: guidance/scan_config is not the settings file read: the manifest expects .github/dokimi/scan.toml, the scan read none (defaults)`. The key does not cover a pull request that removes the key together with the file, nor one that keeps the file and drops a setting from it; with `scan-baseline: base` the report still warns when the settings are weaker than at the base, as above.

A dokimi older than the key refuses a manifest that has it. There, name the file by its path in a guidance file, for example ``Settle a claim in `.github/dokimi/scan.toml`.`` in `AGENTS.md`: that path claim then fails at the head (`.github/dokimi/ exists but .github/dokimi/scan.toml does not`), with or without a baseline.

To get the counts the CI job reports, run the same scan locally: `dokimi repo scan . --manifest .github/dokimi/repo.yaml --fail-on fail`. That is the job without a baseline. With `scan-baseline: base` the job's result can differ both ways: a claim that is `fail_regressed` in the job is only `unresolved` locally, and a failure the base already had is known in the job and fails locally. For those counts, scan the branch the pull request targets first and pass its report as the baseline:

```bash
git fetch origin main
dokimi repo scan .@origin/main --manifest .github/dokimi/repo.yaml --out ../base.json
dokimi repo scan . --manifest .github/dokimi/repo.yaml --fail-on fail --baseline ../base.json
```

The job scans the test merge commit and its first parent, the target branch's tip when the job ran, while `.` is the working tree with its uncommitted changes, so a branch behind its target or a local edit can still give other counts. The first command exits 2 when the target branch has no manifest yet (the pull request that adds the caller), where the job scans without a baseline. Write `base.json` outside the tree, as above: a file inside it makes the head scan report the tree as dirty.

Pin the workflow in `uses:` to the commit of a release tag; Dependabot bumps that line. `scan-fail-on`, `scan-baseline`, `scan-online`, `instructions: all`, `guidance.scan_config` and `scan.toml` (its path `.github/dokimi/scan.toml` and every setting of the sample above) are in the workflow and package only from the commit they were added in, so a caller that needs one that no release has yet pins a `main` commit and bumps it by hand, with `ignore: [{dependency-name: "intel/dokimi/*"}]` in its Dependabot config (`intel/dokimi` alone does not match, because Dependabot names a reusable workflow by its path). The full input list is in [CI for a repository](../repo-evaluation-contract.md#9-running).

## 2. Check that instructions reach the agent

Use the [repository reach probe](../repo-evaluation-contract.md#7-reach-probe-guidance_reachv1) and [review workflow](../reviewing.md#a-repositorys-agent-setup) to select a supported harness, model and budget. Begin with a dry run:

```bash
dokimi repo reach /path/to/your/repository --harness claude-code --model YOUR_MODEL_ID --dry-run
```

`--harness` takes a built-in profile (`claude-code`, the default, `codex` or `copilot`) or a profile YAML. Replace `YOUR_MODEL_ID` with a model supported by that harness. `--dry-run` validates and prints the plan; it calls no harness and produces no loading evidence. After reviewing the plan, credentials and budget, rerun without `--dry-run` to execute the paid probe. The [conformance matrix](../reach-matrix.md) tests fixture scenarios and is background evidence, not a substitute for probing your own repository. Loading depends on harness, file location and task activity; seeing a file in the repository is not evidence of delivery.

The default `--scenarios root,cwd,read` includes a root probe and two probes for each nested guidance directory. One starts in the nested directory. The other starts at the root and reads a probe file in that directory.

**Result of the executed probe:** loading evidence for the tested scenarios. Fix discovery before judging whether unseen content helps.

## 3. Measure the effect on real work

Prepare the repository's task manifest, environment, reference solutions and graders using the [repository evaluation contract](../repo-evaluation-contract.md). Before paid agent runs, check the manifest with `dokimi eval check --schema-only /path/to/your/repository`, then run `dokimi eval check /path/to/your/repository` (it needs Docker and an `image` in the manifest) to confirm that each task fails untouched and passes with its reference solution. Compare guidance conditions on the same tasks; use the [rule ledger](../rule-ledger.md) to retain reasons for instructions.

If validation reports `guidance file not scanned`, inspect the matched link. A link to a directory or a link loop cannot supply the guidance file the manifest expects. If validation at a pinned commit reports a missing patch beneath a submodule, check where the patch is stored: the parent commit records the submodule revision and does not contain its files.

**Result:** task outcomes and comparison evidence. Without tasks, report a static/loading review, not an outcome improvement.

**Done when:** actionable guidance findings are resolved or explained, loading is tested for the chosen harness, and any claimed improvement is backed by representative task comparisons.

[Prepare a repository](../preparing-a-repository.md) · [Repository feature cards](../features/repositories.md) · [Read results](results.md)

[Instruction-effectiveness development](../development/README.md#instruction-delivery-and-adherence) · [Current limitations](../development/limitations.md)
