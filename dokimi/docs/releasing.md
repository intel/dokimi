---
depends_on:
  - dokimi/scripts/check_release.py
  - dokimi/scripts/release_notes.py
  - dokimi/scripts/prepare_release.py
  - dokimi/scripts/release_pr.py
  - dokimi/scripts/check_release_gate.py
  - dokimi/scripts/smoke_installed.py
  - .github/release-gate.yml
  - .github/workflows/release.yml
  - .github/workflows/release-pr.yml
  - .github/workflows/gate.yml
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Versioning and releases

How dokimi is versioned, how a change reaches the changelog, and how a release
is cut. The first release is 0.1.0.

## Version numbers

The version lives in `project.version` in `pyproject.toml`, with a copy in
`package.version` of `../conda-recipe/meta.yaml` that `tests/test_conda_recipe.py`
keeps equal to it. `dokimi --version`, `dokimi.__version__` and the `dokimi_version` field of the
`dokimi docs check` manifest, of the subject scorecard `run_manifest` and of each `catalog check --jsonl` row all read it. A source checkout reads `pyproject.toml` itself, an
installed wheel its package metadata.

dokimi follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before
1.0 the minor number is the breaking one:

| Bump | When |
|---|---|
| minor, `0.1.0` → `0.2.0` | anything a user may have to react to: a command, flag or output field removed or renamed; a changed default; a metric, judge prompt or scoring change that moves scores for the same inputs; a dropped Python version; new features |
| patch, `0.1.0` → `0.1.1` | fixes that change no interface and no score for inputs that already worked; docs; packaging |

A scoring change is a minor bump even when no interface changes: results from
two versions are comparable only when the scoring is the same, and the version
in the `dokimi docs check` manifest or the scorecard is how a reader tells.

Artifact formats are versioned separately, by the `schema_version` of each file
under `dokimi/schemas/` and the `schema_compat vs the PR base` step in `ci.yml`'s
`static` job; a package release does not
replace that.

Between releases `main` keeps the version of the last release; the release PR
bumps it.

## Changelog

`CHANGELOG.md` is generated: each PR that changes the package adds a fragment to
`changelog.d/`, and the release PR collects them. See
[changelog.d/README.md](../changelog.d/README.md) for how to write one and when
the `Fragment for package changes` step in `ci.yml`'s `static` job asks for it.
Each entry opens with a bold lead-in: a long category is shortened to its
lead-ins in the GitHub Release (below).

## The release gate

Nothing is tagged or uploaded until the **release gate** has passed on the
commit being released. The gate (`.github/workflows/gate.yml`) calls every
workflow of the repository that tests code, each with `release: true`, which
turns on every leg a pull request skips: the test suite on every supported
Python, the newest dependency releases with the `ragas` extra, random seeds,
the conda packages and wheels with the latest conda-forge releases, Windows,
the install of each optional extra (`pip install dokimi[extra]`, `pip check`, its
import), the conda-forge solve, the docs build, CodeQL, pip-audit, the dependency review
and the CLI diff against the last release, fuzzing, the agent checks and the
repository self-eval. One failure stops nothing else: every check runs and the
run lists every failure. A check that cannot run fails in the gate, where a pull
request would only report it: a CLI diff that cannot dump the last release fails.

`.github/release-gate.yml` lists every workflow file as `gate` or with the
reason the release does not need it, the jobs that do not run in release mode,
and the job names (one per matrix leg) that must pass.
`scripts/check_release_gate.py check` runs on every PR (`static`): a new
workflow or job the list does not account for fails the PR that adds it. The
gate's last job, `Release gate verdict`, reads every job of the run and fails
unless each one the list expects passed: GitHub counts a job its condition
skipped as passed, which is how a leg could otherwise escape. Every leg of a
matrix written out in a workflow file must be in `required`, every leg of one
computed at run time (the repository's eval tasks) is listed by `computed_legs`
from the files it is computed from, a workflow a gate job calls is held job by
job, and a run whose failed jobs were re-run is read
at each job's newest attempt.

## Cutting a release

Every `RELEASE_INTERVAL_DAYS` (repository variable, default 14), on a weekday
morning, `release-pr.yml` opens the release PR from the branch `release/next`:

1. `scripts/prepare_release.py` picks the version from the categories of the
   waiting fragments (`scripts/release_notes.py`, the table above: before 1.0,
   `Breaking`, `Removed`, `Changed`, `Deprecated` or `Added` make it a minor
   release), writes it to `pyproject.toml` and `../conda-recipe/meta.yaml`, runs
   `scriv collect`, builds the release notes and runs
   `scripts/check_release.py`.
2. The PR description gives the version and why, the entries per category, the
   size of the release notes and the link to the gate's dry run on the branch,
   which the workflow starts. Read the collected `CHANGELOG.md` section as a user
   would and edit it in the PR.
3. While the PR is open the workflow rebuilds it from main when a fragment is
   merged on main and on each weekday when main has fragments it lacks, so it
   holds every fragment merged since and its checks run again; the gate's dry
   run on the new head cancels the one on the old head. Once a person
   has pushed to the branch (an edit of the notes) it is never rebuilt: the
   workflow comments instead. It reminds the code owners after three
   working days without a review and labels the PR `release-overdue` after a
   whole cycle. It never merges. To skip a cycle, close the PR with the label
   `skip-release`. A maintainer can start one at any time with **Run workflow**.
4. A maintainer approves and merges. The merge sets a `project.version` that has
   no tag yet, which starts `release.yml`: the readiness checks (below) and the
   gate run side by side on the merge commit, then the sdist and wheel are built
   and smoke-tested, and the GitHub Release is created with the notes. The run
   that publishing the Release starts finds the gate's verdict for the commit,
   signs the files, attaches them with their provenance and uploads them to
   PyPI once the `pypi` environment is approved. Runs that release main's
   version wait for each other, so two pushes before the tag release it once.

There is only ever one release PR. A PR on `release/next`, titled `release: ...`
or labelled `release` counts, whoever opened it: while one is open no other is
opened. A release PR opened by hand (from a fork, with
`python scripts/prepare_release.py --notes-out notes.md --summary-out summary.json`
in `dokimi/`, committed with `git commit -s`) is never pushed to; the workflow
comments when main has fragments it does not hold. Any PR that changes
`project.version` gets the `Release readiness (release PRs)` step of `static`,
which runs `check_release.py` on the merge with main. A fragment merged after
the collect starts a refresh, so the workflow's release PR holds it and is
checked again; a hand-opened one gets the comment and is checked again only
when rebased. A release PR merged before that can still miss a fragment: then
the release run's readiness stops on it, as below.

**Merging on current main.** A PR's checks ran on main as it was when they ran;
main does not re-run them when it moves, so two PRs that each passed can fail
together once both are merged (a fragment merged after the collect, or a test
tightened after the PR's last run). `ci.yml` and `intel-ci.yml` also run on
`merge_group`: with GitHub's merge queue on for `main`, each PR's legs run again
on the tip main will have, the release readiness step among them, and a PR that
fails there is not merged. The queue is a ruleset setting of the repository
(**Require merge queue** on `main`, squash), and it holds only the checks the
ruleset requires: `Static checks …`, `Linux Python 3.14` and `Tests (py3.14)`
should be among them.

**Readiness** (`release.yml`, every check runs and all failures are listed):
`check_release.py` (the tag matches `project.version` and the conda recipe, the
`CHANGELOG.md` section has entries, no fragment is left, the notes fit, and the
version is not below what the notes call for after the last tag: a `Changed`
entry in a patch release fails; a bigger bump is a choice; and no line of the
READMEs or `docs/` sets main against the last release, such as "on main, not in
0.2.0" or "needs a source checkout of main", which the release makes untrue: say
"after 0.2.0" or "0.2.0 and earlier" instead; the release PR lists each line),
the release notes fit GitHub's limit, the tag and the PyPI version are not
taken (PyPI must answer 404; any other answer fails the check), and no issue labelled
`release-blocker` is open, bar the `Release vX.Y.Z is blocked` issue of this or
of an untagged older version whose notes this release carries.

**The release branch.** A refresh pushes only over the commit the workflow read
when it decided. With no release PR open, it replaces a left-over `release/next`
only when the App wrote every commit on it that main lacks, or a closed or
merged release PR ended on that commit; otherwise the run stops and asks a
person to open its PR or delete the branch.

**Release notes.** A GitHub Release holds at most 125,000 characters.
`scripts/release_notes.py body X.Y.Z` writes the `CHANGELOG.md` section in the
first of four forms that fits 100,000: everything; `Breaking`, `Removed`,
`Changed`, `Deprecated` and `Security` in full and the rest as their bold
lead-ins; the same with `Fixed` as a count and a link to the full section; the
same with `Added` and `Documentation` as counts too. `CHANGELOG.md` always keeps
every entry. When even the last form is too long, the readiness check and the
release PR's summary give the characters per category; shorten the longest
must-read entries in the PR. Text a category opens with, above its first entry
(an upgrade warning, say), is kept in every form; an entry may be indented up
to three spaces.

**When something fails**, nothing that has not passed goes out. A failed check
shows in the run's summary with every other result; after a merge, the run
opens (or comments on) one issue titled `Release vX.Y.Z is blocked`, labelled
`release-blocker`, for the code owners. Fix on main, then run `release.yml` on
main with `release` ticked: it releases main's untagged version. If fragments
were merged meanwhile, the next release PR instead turns the untagged
`CHANGELOG.md` section back into a fragment and releases it with them, under the
version they call for after the last tag; text above the section's first
category stops it, to be moved under a category on main first. The issue, and
that of a version folded in, closes when the release is uploaded. A failure
after the tag (signing, the upload, PyPI) is finished from that run with
**Re-run failed jobs** within 30 days, which uploads the build that passed: the
dispatch refuses a tagged version, and **Re-run all jobs** stops at readiness
once PyPI has the version. A check that fails on a hand-published Release's
commit spends the version, as below.

**The release App.** Pushing `release/next`, opening the PR and publishing the
Release need a GitHub App's token (`vars.RELEASE_APP_CLIENT_ID`,
`secrets.RELEASE_APP_PRIVATE_KEY`): events of the workflows' own `GITHUB_TOKEN`
start no other workflow, so its PR would get no CI and its Release no upload.
The App needs contents, pull requests, issues and actions write on this
repository, and the branch ruleset must let it create `release/next`. Without
it, `release-pr.yml` opens an issue with the version and the command above, and
`release.yml` creates the Release as a draft: publishing the draft on the
Releases page starts the upload.

A manual run of `release.yml` (`workflow_dispatch`) is a dry run: the readiness
checks and the gate on the dispatched ref, nothing created. On a fork every run
is: `release` ticked is refused there, and a Release published there is only
checked. A Release published
by hand on a commit the gate has not passed gets the gate in its own run before
anything is built; if it fails there, the Release stays without files and the
version is spent: release the next patch version.

## Verifying a release

Each release carries, next to the sdist and wheel:

- `<file>.sigstore.json`: a [Sigstore](https://www.sigstore.dev/) bundle per
  file, signed keyless with the identity of `release.yml` on the release tag.
- `dokimi-X.Y.Z.intoto.jsonl`: a SLSA build-provenance attestation for both
  files (which workflow run, commit and runner built them), also stored in the
  repository's attestations.

```bash
gh release download vX.Y.Z -R intel/dokimi
# signature: signed by release.yml on the tag
python -m pip install sigstore
python -m sigstore verify github dokimi-X.Y.Z-py3-none-any.whl \
  --bundle dokimi-X.Y.Z-py3-none-any.whl.sigstore.json \
  --repository intel/dokimi --ref refs/tags/vX.Y.Z --name release
# provenance, from the attached file (offline) or the repository's attestations
gh attestation verify dokimi-X.Y.Z-py3-none-any.whl -R intel/dokimi \
  --signer-workflow intel/dokimi/.github/workflows/release.yml \
  --bundle dokimi-X.Y.Z.intoto.jsonl
```

The same commands check the sdist (`dokimi-X.Y.Z.tar.gz`).
Releases before this (v0.1.0) are unsigned.

## Enabling PyPI

The `pypi` job of the release workflow is off until a maintainer, once:

1. On PyPI, adds a *pending trusted publisher* for project `dokimi`: owner
   `intel`, repository `dokimi`, workflow `release.yml`, environment `pypi`.
   Trusted Publishing authenticates the upload with the workflow's OIDC token,
   so no API token is created or stored. A pending publisher does not reserve
   the name: the first upload does.
2. In `intel/dokimi` settings, creates the environment `pypi`, limited to tags
   `v*`, optionally with required reviewers so each upload waits for approval.
3. Sets the repository variable `PYPI_PUBLISH` to `true`.

The next published release then goes to PyPI too.

## conda-forge

conda-forge packages are built by a feedstock repository under
`conda-forge/`, not from this repository. After the first PyPI release:

1. Generate a recipe from the PyPI sdist (`grayskull pypi dokimi`), make it
   `noarch: python` with `python {{ python_min }}.*` in host and test and
   `python >={{ python_min }}` in run, where `python_min` is `3.11` unless the
   conda-forge global value is already at least that (see conda-forge's
   [noarch guide](https://conda-forge.org/docs/how-to/basics/noarch/)), test with
   `dokimi --version` and `dokimi --help`, add the maintainers, and open a PR to
   [conda-forge/staged-recipes](https://github.com/conda-forge/staged-recipes).
   The sdist is the source because it is the project directory alone (this
   repository's `dokimi/`), with `LICENSE` at its root for `license_file`.
2. Once merged, conda-forge creates `conda-forge/dokimi-feedstock`. From then on
   its bot opens a version-bump PR for every new PyPI release; a maintainer
   checks the dependency changes in it and merges.

Every runtime dependency in `pyproject.toml` must be on conda-forge, in a
version inside its range: the `conda-forge.yml` workflow checks this on every
PR that changes `pyproject.toml`, and weekly for drift on conda-forge, so a dependency conda-forge lacks is found
while the PR is open, not on the feedstock's version-bump PR after the release.
A new dependency it fails on goes to staged-recipes first; one whose
conda-forge name differs from its PyPI name goes in `CONDA_NAMES` of
`scripts/conda_forge_specs.py`. The recipe's `run:` list is a copy of the
dependencies: a change to them goes into the version-bump PR by hand. An optional extra
(`ragas`, `ocr`, `mcp`, `embeddings`, `gepa`, `typed-scorer`) is not part of the conda package.
