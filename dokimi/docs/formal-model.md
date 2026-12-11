---
depends_on:
  - dokimi/formal/**
  - dokimi/dokimi/artifacts.py
  - dokimi/dokimi/atomic_write.py
  - dokimi/dokimi/commands/arms.py
  - dokimi/dokimi/eval/arm_runner.py
  - dokimi/dokimi/eval/arms_checkpoint.py
  - dokimi/dokimi/eval/arms_run.py
  - dokimi/dokimi/eval/plugin_delta.py
  - dokimi/dokimi/harnesses/docker_solver.py
  - dokimi/dokimi/repos/batch_ledger.py
  - dokimi/dokimi/repos/report.py
  - dokimi/dokimi/repos/runner.py
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# TLA+ models of evaluation workflows

TLC explores the reachable states of each bounded model. It varies worker
order, interruptions, provider outcomes, and incompatible inputs. The
properties below specify the observable behavior checked for those cases.
External calls and file operations are represented by their outcomes, with
the assumptions in each row.

| Workflow | Model properties | Python evidence |
| --- | --- | --- |
| [Treatment-arm run](../formal/ArmsRun.tla) | An ordinary finished run judges after answering. It skips failed answers, preserves input order, and pairs only usable scores for the same question. Under weak fairness, the run publishes or aborts. | [Ordering regression](../tests/test_formal_contracts.py) and [paired-sample tests](../tests/test_stats.py) |
| [Checkpoint and resume](../formal/ArmsResume.tla) | A resumed run requires matching input identity. It reuses complete saved answers with valid judge material without paying for them again. An unsaved or incomplete question can be repeated. | [Provider stop and resume tests](../tests/test_arms_checkpoint.py) and [checkpoint mismatch and recovery tests](../tests/test_arm_runner_incremental.py) |
| [Artifact publication](../formal/ArtifactPublication.tla) | Two writers using rename publish whole validated files. A failed staging write leaves the previous file visible. Rejection cleanup preserves a concurrent rejection published after the accepted artifact. | [Concurrent writer test](../tests/test_atomic_writes.py), [atomic write failure tests](../tests/test_atomic_write_owner.py), and [sequential sidecar tests](../tests/test_artifacts.py). The concurrent rejection fix and regression are in the [implementation PR][formal-fixes]. |
| [Run comparison](../formal/RunComparison.tla) | Plugin deltas require the same run identity, matching ordered questions and rubric, and compatible sampling and judge settings. Supported legacy inputs with missing metadata carry warnings. Score pairs come from the same answer question with a usable score on both sides. | [Plugin-delta tests](../tests/test_plugin_delta.py). Rubric mismatch rejection and its regression are in the [implementation PR][formal-fixes]. |
| [Executable task](../formal/ExecutableTask.tla) | An oracle or agent task needs a verifier verdict for a pass. Timeout and setup failure reach cleanup. The harness attempts removal of any started container, including one whose startup network setup fails. Docker determines whether removal succeeds. | [Docker harness startup, verdict, and timeout tests](../tests/test_docker_solver_harness.py). Cleanup after startup network failure and its regression are in the [implementation PR][formal-fixes]. |
| [Repository evaluation batch](../formal/repo_batch/README.md) | Retries count once per cell. Crashes, resumes, cancellation, and forced reruns preserve ownership and prevent mixed execution configurations from being reported together. | [Repository lifecycle tests](../tests/test_repo_batch_lifecycle.py) |

The arm model checks two questions with a baseline and one treatment, and
three questions with a baseline and two treatments. The resume model uses
two questions, one interrupted attempt, and one resume. It
treats a checkpoint as a snapshot and represents fingerprint and material
validation by their outcomes. The publication model varies whether a rejection
already exists and assumes the directory lock and atomic rename work. The
comparison model explores combinations of mismatches and score availability
for two rows and one arm.
The task model covers the Docker oracle and agent paths through setup, solving,
verification, and container cleanup.
The repository batch CI configuration uses two tasks, two workers, and at
most two invocations. The full batch configuration allows three invocations.

## Counterexamples

The model-checking job requires each counterexample configuration to violate
its named property. Configurations for worker order and resume intentionally
relax their respective implementation rules. The comparison, task, and
publication counterexamples capture defects found while building the models.

The artifact model reproduces two publication hazards.

- **Rejection sidecar race.** Writer A publishes a valid artifact, writer B
  saves an invalid payload to `.rejected`, and A's cleanup deletes B's
  rejection. The main artifact is whole while B's diagnostics are lost.
  [Rejection race configuration](../formal/ArtifactPublicationRejectedRace.cfg)
- **In-place publication.** A writable hard link or another special target can
  take the in-place write path. A reader can observe truncation and a failed
  write can leave incomplete contents. [In-place configuration](../formal/ArtifactPublicationInPlace.cfg)
  · [Artifact implementation](../dokimi/artifacts.py)

[formal-fixes]: https://github.com/intel/dokimi/pull/1895

## Run the checks

Use Java 11 or newer and download `tla2tools.jar` from the linked release. From
the `dokimi/` project directory, set `TLA2TOOLS_JAR` to the jar's absolute path.
The checker runs every configuration for treatment arms, artifact publication,
run comparison, and executable tasks. The repository batch has its own runner.
[TLA+ release](https://github.com/tlaplus/tlaplus/releases/tag/v1.8.0)

```bash
python scripts/check_formal_models.py
bash formal/repo_batch/run.sh formal/repo_batch/cfg/fixed_ci.cfg
python -m pytest -q tests/test_formal_contracts.py tests/test_stats.py \
  tests/test_arms_checkpoint.py tests/test_arm_runner_incremental.py \
  tests/test_atomic_writes.py tests/test_atomic_write_owner.py \
  tests/test_plugin_delta.py tests/test_docker_solver_harness.py \
  tests/test_repo_batch_lifecycle.py
```

To inspect a trace, run TLC with its specific configuration.

```bash
java -XX:+UseParallelGC -cp "$TLA2TOOLS_JAR" tlc2.TLC \
  -metadir "$(mktemp -d)" -noGenerateSpecTE \
  -config formal/ArtifactPublicationRejectedRace.cfg formal/ArtifactPublication.tla
```

## Keep the models aligned with the code

Keep the models, configurations, and tests in the same repository as the
implementation. GitHub CI uses a checksum-verified TLC jar to run the models.
For the repository batch it checks the two-invocation configuration and all
counterexamples. The Python regressions run in the standard suite. Local CI
runs the TLC job when both the jar and Java are configured and reports a skip
if a prerequisite is missing. [CI workflow](../../.github/workflows/ci.yml)

The docs review check flags edits to the linked implementation paths for
review against this page. Use the table to locate the affected model and tests.
Replay any new ordering or failure through the Python entry point with
controlled I/O. Update the model and the test in the same change when an
observable guarantee changes. TLC checks the finite model. The tests check
that the corresponding implementation cases produce the modeled observations.
