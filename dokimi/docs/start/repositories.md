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

Try this in a POSIX shell after installing Dokimi. The example creates a temporary repository tree with a real build guide and one stale reference in its instructions.

```bash
sample=$(mktemp -d)
mkdir "$sample/docs"
printf '%s\n' 'Run the build from the project root.' > "$sample/docs/build.md"
printf '%s\n' 'Follow `docs/old-build.md`.' > "$sample/AGENTS.md"
dokimi repo scan "$sample"
```

Look for `FAIL AGENTS.md:1 [path] docs/old-build.md`. The scanner found the directory and identified the missing file. In your own repository, check where the guide actually lives before changing the instruction. In this example the correct target is `docs/build.md`:

```bash
printf '%s\n' 'Follow `docs/build.md`.' > "$sample/AGENTS.md"
dokimi repo scan "$sample"
```

The claim summary changes from `ok 0, unresolved 0, fail 1` to `ok 1, unresolved 0, fail 0`. The temporary tree contains `AGENTS.md` and `docs/build.md`, so the scan reads one guidance file and has nothing to warn about. You now have evidence that the referenced path resolves. To see whether your coding agent actually receives the instruction, continue with the reach probe below.

## 2. Check that instructions reach the agent

Use the [repository reach probe](../repo-evaluation-contract.md#7-reach-probe-guidance_reachv1) and [review workflow](../reviewing.md#a-repositorys-agent-setup) to select a supported harness, model and budget. Begin with a dry run:

```bash
dokimi repo reach /path/to/your/repository --harness claude-code --model YOUR_MODEL_ID --dry-run
```

`--harness` takes a built-in profile (`claude-code`, the default, `codex` or `copilot`) or a profile YAML. Replace `YOUR_MODEL_ID` with a model supported by that harness. `--dry-run` validates and prints the plan; it calls no harness and produces no loading evidence. After reviewing the plan, credentials and budget, rerun without `--dry-run` to execute the paid probe. The [conformance matrix](../reach-matrix.md) tests fixture scenarios and is background evidence, not a substitute for probing your own repository. Loading depends on harness, file location and task activity; seeing a file in the repository is not evidence of delivery.

**Result of the executed probe:** loading evidence for the tested scenarios. Fix discovery before judging whether unseen content helps.

## 3. Measure the effect on real work

Prepare the repository's task manifest, environment, reference solutions and graders using the [repository evaluation contract](../repo-evaluation-contract.md). Before paid agent runs, check the manifest with `dokimi eval check --schema-only /path/to/your/repository`, then run `dokimi eval check /path/to/your/repository` (it needs Docker and an `image` in the manifest) to confirm that each task fails untouched and passes with its reference solution. Compare guidance conditions on the same tasks; use the [rule ledger](../rule-ledger.md) to retain reasons for instructions.

If validation reports `guidance file not scanned`, inspect the matched link. A link to a directory or a link loop cannot supply the guidance file the manifest expects. If validation at a pinned commit reports a missing patch beneath a submodule, check where the patch is stored: the parent commit records the submodule revision and does not contain its files.

**Result:** task outcomes and comparison evidence. Without tasks, report a static/loading review, not an outcome improvement.

**Done when:** actionable guidance findings are resolved or explained, loading is tested for the chosen harness, and any claimed improvement is backed by representative task comparisons.

[Prepare a repository](../preparing-a-repository.md) · [Repository feature cards](../features/repositories.md) · [Read results](results.md)

[Instruction-effectiveness development](../development/README.md#instruction-delivery-and-adherence) · [Current limitations](../development/limitations.md)
