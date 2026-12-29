---
depends_on:
  - dokimi/dokimi/tool_study/**
  - dokimi/dokimi/commands/tool_study.py
  - dokimi/dokimi/schemas/tool_interface.v1.json
  - dokimi/dokimi/schemas/tool_study.v1.json
  - dokimi/dokimi/schemas/routing_study.v1.json
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Improve a CLI, MCP tool, library or skill

Start from a user task with an independent checker. Keep fixtures, tasks and example
invocations in your content checkout. The study commands use local evidence.
[Repo run](repo-evaluation-contract.md) executes the agent and checker for each variant.
[Tool preference](tool-preference.md)
separately measures which of two equivalent tools a model chooses on its first turn.

## Inspect the interface and collect evidence

Save the CLI help as UTF-8 text or the JSON result of an MCP tools/list request.
Inspect reports the opening lines and presence of example, JSON, preview and exit
code text, or missing parameter descriptions and the presence of an output schema.
These are cues for review. A paginated inventory with a next cursor is partial.

```bash
python cli.py tools inspect --cli help.txt
python cli.py tools inspect --mcp inventory.json
```

Run a baseline and a single change with [repo run](repo-evaluation-contract.md).
For example, use a patch to change the operation description. Keep the fixture,
model, harness, budget, other tools and verifier fixed. Confirm the agent sees
the changed version. Use separate tasks for discovery, correct arguments, output
interpretation, recovery after errors and requests that need no tool. Only
require a particular tool in the checker when using that tool is part of the task.

### Collect and label native traces

For a complete batch of gate tasks, extract each arm by its recorded name.
Replace the patch label with the one printed by the runner.

```bash
python cli.py tools collect results/pilot --arm guidance:raw --operation mcp__catalog__get_release --holdout-family digests --control-task explain-version --out base.json
python cli.py tools collect results/pilot --arm patch:edit.diff@abcd12345678 --operation mcp__catalog__get_release --holdout-family digests --control-task explain-version --out edit.json
python cli.py tools benchmark --suite base.json
python cli.py tools diagnose --suite base.json
python cli.py tools suggest --suite base.json --purpose "Find a package release." --example "get_release(package='demo', channel='stable')"
python cli.py tools compare --baseline base.json --candidate edit.json --check --json
```

For a CLI, use an operation such as `--operation "catalog release"`. Matching
covers direct commands starting with that executable, including a path to it.
Supply public competing routes with repeated `--competitor` flags or an interface
graph. The most specific registered route wins. Unrecognized subcommands of the
same executable are counted under an unnamed competitor. The collector records
only matched public route names and omits invocation arguments.
This includes a PowerShell call operator before an executable path. The collector
matches the executable name with or without a Windows `.exe`, `.cmd`, or `.bat` suffix.
It recognizes `--help` before the end-of-options marker. It counts `-h` as help
immediately after the executable or as the final argument before the marker.
Wrappers, aliases, and commands with shell control operators or redirections need external annotation.
For CLI studies, collection and diagnosis report the recorded `skipped_shell_commands`
count for commands with these operators or redirections. Collection counts all
CLI traces. Diagnosis counts graded rows. Use repeated
`--success-code` options to replace the default of zero for native numeric
exits from the target operation. Help and other subcommands still use zero. Claude Code and Copilot
success flags retain their reported outcome without an invented exit code.
For a custom harness, supply `--trace-converter` with the profile's recorded
converter name (claude-stream-json, codex-json or copilot-json). The built-in
profiles include their review variants. For MCP, use a full normalized tool name. Codex events named server.tool
match the corresponding mcp__server__tool operation. Other MCP calls retain their normalized names.
The [events format](events-format.md) supplies the call status. A missing status
stays unknown. A digest alone cannot identify a wrong argument.

Use `--interface skill --operation collapse-runs` to match named Skill calls and
reads of installed `SKILL.md` files in supported agent skill directories. The
collector also matches normalized shell read patterns against the declared skill
names in the graph or collection flags. Opening the instructions counts as an
observed native skill selection. Use
`--interface library --operation feed.collapse_runs` to match repository choice
events from `repo run --candidates` and Python call probes from `repo run --probes`.
Use the public library operation name as the candidate ID or as the dotted name
in `py:NAME`. The [repository contract](repo-evaluation-contract.md#41-eventsjsonl)
describes when harnesses can observe a choice. Several library matches from
one edit or command follow configuration order. When the first such event
matches different operations, the collector keeps all calls and marks the
first choice unknown. The independent checker decides whether the task passed.

Freeze whole holdout families and no-tool controls before looking at results. Pass
the same `--holdout-family` and `--control-task` values for each arm. Unknown
families and control tasks are input errors. Omitted flags mark every row as
training and every task as a regular task.

Main-thread prompt totals, output tokens and prompt peaks cover recorded turns.
A missing token count leaves that aggregate unavailable. Native Claude Code
collection leaves output unknown because streamed output can undercount billed
usage and the billed scope can include child agents. Use another resource for
native Claude comparisons. For Codex, the collector leaves model turns unknown
because a completed session turn can contain several model calls. Use another
resource for native Codex comparisons. Recollect earlier native studies from
either harness to exclude those metrics. For other harnesses, the collector
uses the recorded turn count when the trace has no main-thread turn events.
Captured tool result characters are a separate measurement and may be clipped.

## Supply an external study

Each file describes one variant. Set protocol to the same identifier for matching
task inputs, grader, agent configuration and budget. Change it when any of these
change. The collector protocol records the operation, exit codes, model and
harness identities, and trace converter. An unchanged repeat can use a separate
batch directory. Comparisons pair the recorded task, model, and repeat IDs.
Recollect any earlier arm that used a batch location in the protocol before
comparing it with a newly collected arm. The collector keeps the recorded task families.
A graded attempt at the turn limit keeps its grade. A grader failure scores
zero under the [repository contract](repo-evaluation-contract.md). A missing
grade, agent outage or damaged trace makes the comparison inconclusive.
An unavailable session with an empty event file is kept as an ungraded row.
Agent outages with no resolved model do not add execution identities to the
protocol. Older records may list these unresolved executions. A model whose
sessions all failed to start in either arm has no execution comparison. The
operation, exit codes, converter and remaining observed executions must match.
Empty command or tool identifiers from existing trace converters count as trace
errors. Missing or non-string identifiers raise an input error with the trace line.
A completed Copilot turn with no recorded tool events keeps an empty call
list and unknown token usage.

```json
{
  "schema_version": "tool_study.v1",
  "interface": "cli",
  "protocol": "lookup-v1",
  "variant": "stock",
  "rows": [{
    "task": "lookup", "model": "example", "rep": 1,
    "split": "train", "control": false, "passed": true,
    "tokens": 980, "peak": 620,
    "calls": [{"kind": "target", "ok": true, "chars": 42}]
  }]
}
```

Use one row per task, model and repeat. Set passed to null for an unavailable
verdict. Supply ordered calls of kind target, help, other, invalid, preview or
write. Optional measurements are tokens (cumulative prompt input including
cache), peak, output (model output tokens), turns, seconds and cost_usd. The schema is
[tool_study.v1](https://github.com/intel/dokimi/blob/main/dokimi/dokimi/schemas/tool_study.v1.json).

### Compare names and descriptions across interfaces

Use one interface per study. The accepted values are `cli`, `mcp`, `library` and
`skill`. An externally annotated skill trial can look like this.

```json
{
  "schema_version": "tool_study.v1",
  "interface": "skill",
  "protocol": "feed-v1",
  "variant": "broad names",
  "rows": [{
    "task": "preserve changes", "family": "feeds", "model": "example",
    "rep": 1, "split": "train", "control": false, "turns": 4,
    "passed": true,
    "calls": [
      {"kind": "help", "ok": true},
      {"kind": "other", "name": "unique", "ok": true},
      {"kind": "target", "name": "collapse-runs", "ok": true}
    ]
  }]
}
```

For a feed of A, A, B, A, the task requires A, B, A. Removing all duplicates
loses the last change. The agent chose the wrong skill first and then repaired
the result. Record generic help or an API reference request as help. Reading an
installed skill's named `SKILL.md`, invoking a skill or calling a library function
counts as target for the intended operation or a valid alias, or other for a
competitor. Use invalid for unrecognized invocations. Annotate the optional call
name with the public identifier only.
Keep user arguments and private data out of names.

Benchmark counts the first target or other call in trace order on graded
non-control attempts, even when help or an invalid request came first.
A failed invocation can still identify the intended operation. A successful
call can still fail the task. Diagnose reports the first competitors by name
with an unnamed group for missing identifiers. Suggest uses training rows only.
For a library, test a note in the API reference. For skills, test it in the
description visible before selection. Supply a verified example for a draft.

## Decide what to test next

Diagnosis links observations to individual trials. Suggestions use graded training
tasks only. They cover discovery, selection, argument errors, result semantics,
outputs over 4096 characters, recovery, workflows with three or more target calls,
writes without preview and calls on controls. These thresholds identify examples
to inspect. Supply a verified purpose and invocation to generate two text drafts.
Check each draft against your product before measuring it.

Input per success includes the input of failed attempts. Missing input or zero
successes makes the ratio unavailable. Comparison pairs by task, model and repeat,
lists gains and losses, and reports the median relative change in input and peak on
common successes with known values and a positive baseline. Review each model.
The optional strict check exits 1 for a lost success, violated policy or newly active no-tool
control, 3 for incomplete pairs or grades, and 0 otherwise. This is an observed
regression check without a significance claim.

```bash
python cli.py tools optimize --baseline base.json --candidate edit.json --candidate second.json
```

Optimization ranks previously measured candidates on training data alone.
It excludes incomplete training comparisons, losses and new control calls,
then prefers more successes and breaks ties by lower resource use per success.
An exact tie between candidates keeps the first. Without a gain or measurable
saving over baseline, selection remains empty. Only the selected candidate
gets a held-out comparison. Check the held-out losses, controls and costs before
shipping. Use [the rule ledger](rule-ledger.md) for repeated repository studies.

### Select among measured combinations

Compare the original with a rename, a behavior note and both changes together.
Keep the verifier, protocol and task IDs fixed. Assign whole families to train
or holdout before collecting data. Keep paraphrases together. Decide the
resource priority before looking at results.

```bash
python cli.py tools optimize --baseline base.json --candidate rename.json --candidate note.json --candidate both.json --tie-breaker cost_usd --check --json
```

Verified successes come first. Break ties by minimizing the chosen resource
per success across all attempts, including failures. Choices are input
`tokens` (the default), `output`, `cost_usd`, `seconds` or model `turns`.
A missing measurement prevents a savings claim. A candidate with more
successes can still win with missing resource data or higher costs.

The selected field records the training winner even if it fails on holdout.
The optional check exits 0 only for complete held-out evidence with no
regression and either a gain or a saving on the chosen resource. It exits 1
on an observed regression, including when other holdout pairs are missing or
ungraded. It exits 3 for incomplete evidence without an observed regression,
no winner or no held-out improvement. The nested holdout comparison keeps its
own status and lists any missing pairs or regressions. This is an observed
change, with no statistical guarantee. The optimizer never selects a runner-up
after seeing holdout results. Use fresh families if you tune again.

### Generate and measure interface variants

Store the surface's public operations in a `tool_interface.v1` graph. Each
operation has a stable `id`, a public `name` and a verified `purpose`. Optional
`aliases` preserve old invocations, `parent` refers to a discovery group, and
`alternatives` points to other operations by ID. Wire your CLI, MCP server,
skill catalog or library adapter to read this graph for names, descriptions and
discovery. The adapter keeps each ID bound to the same implementation and
independent task checker in every arm.

```json
{
  "schema_version": "tool_interface.v1",
  "interface": "cli",
  "operations": [
    {"id": "feeds", "name": "catalog feeds", "purpose": "Manage feeds"},
    {"id": "compact", "name": "catalog compact", "purpose": "Collapse consecutive changes", "parent": "feeds"},
    {"id": "unique", "name": "catalog unique", "purpose": "Remove every duplicate", "parent": "feeds"}
  ]
}
```

Collect a baseline with the graph and the target operation ID. Pass the frozen
family and control labels used throughout the study.

```bash
python cli.py tools collect results/pilot --arm guidance:raw --graph interface.json --operation compact --holdout-family heldout-feeds --control-task explain-feed --out base.json
python cli.py tools variants --suite base.json --graph interface.json --operation compact --patch-path interface.json --out-dir results/interface-variants --json
```

The generator derives a public name from the verified purpose and retains the old
name as an alias. It can also clarify the description with observed competitors,
promote a nested operation and link competing operations to it, or combine the
edits. It reads first choices from training tasks and omits unchanged or duplicate
variants. Review the graphs against the product contract before measuring them.

`--patch-path` is the repository-relative path of the graph loaded by the
interface. The generated patches replace that graph. Each result includes a
`run_arm` for `repo run --arm` and the exact `recorded_arm` for analysis.
Run the baseline and chosen patches against the same pinned source, tasks,
models and budgets. Pass each completed arm and its graph to the batch optimizer.

```bash
python cli.py tools optimize-batch results/pilot-variants --arm guidance:raw --graph interface.json --operation compact --holdout-family heldout-feeds --control-task explain-feed --candidate-arm "$recorded_arm" "$candidate_graph" --tie-breaker tokens --check --json
```

Repeat `--candidate-arm` for each tested variant. Batch optimization collects
the arms, resolves each variant's current name and aliases to the stable target,
and applies the same training and holdout rules as `tools optimize`. A CI step
can run this command directly against a graded batch and use its exit code.

## Separate the answer from a required action

Only add a policy when the user requires a particular lookup. For a request
to find an available release by any method, a channel list may suffice. For a
request to try the given channel and fall back only if absent, record the
answer grade in passed and use this row in the study.

```json
{
  "task": "try-channel", "cohort": "recovery", "family": "release-lookup",
  "model": "example", "rep": 1, "split": "holdout", "control": false,
  "passed": true, "turns": 3, "available": true, "exposed": true,
  "policy": "on_not_found",
  "calls": [
    {"kind": "target", "role": "requested", "turn": 1, "ok": false, "error": "not_found"},
    {"kind": "target", "role": "fallback", "turn": 2, "ok": true}
  ]
}
```

Label each target from verified arguments as requested, fallback or other.
Here fallback means the permitted substitute. For the forbidden policy,
any substitute violates the task. Both policies require the first target
to use the requested ID. With on_not_found the approved fallback is required
in a later model turn after a confirmed not_found result. The first requested
result other than a timeout sets the policy. A timeout alone or a successful
lookup does not permit substitution. Turn numbers identify
the model response that issued each call. Calls in one response cannot
depend on one another. The policy checks the invocation sequence. The answer
grader must check the returned value and any required effects.

A correct answer with a violated policy fails the task. The strict check also
flags a candidate violation shared by the baseline. Missing evidence for a
required decision makes the comparison inconclusive. Without a policy the
answer grade stands. The collector cannot infer these annotations from an
argument hash alone. It records main-thread turn counts, observed CLI exit
codes and help scope. Supply verified error classes separately. Exit code 2
alone does not identify a parse error.

## Check whether the study can answer the question

Run the [task self-check](rule-ledger.md) before paid repository trials.
Repeat the unchanged baseline under another variant name to measure run-to-run
variation. Set the same cohort, family, split, control and policy per task in
every arm. Keep families together across the training and held-out splits.
Label discovery, known commands, argument errors, recovery, skill decisions
and controls separately. Record the change as intervention on the study.
Set available for tool availability and exposed for delivery of the changed
text before the relevant decision. Delivery does not prove the agent read it.
Leave unknown observations unset. Include all assigned cases in the study.

```bash
python cli.py tools compare --baseline base.json --candidate edit.json --analysis --require-cohort recovery --check --json
```

The empty key groups tasks without a cohort label.
Repeat the cohort requirement for each class the claim needs. An absent class
makes the check inconclusive. For a confirmed harness defect set invalid_reason
on the affected row. Analysis reports the reason, excludes both sides of that
pair and marks the benchmark invalid. Retain the originals and rerun both
after fixing the defect. Count a failure caused by the product as a failure.

The analysis reports input per attempt, turns, input per turn, mean peak,
help requests, observed errors and answer and route grades. Inspect the strict
status separately from the analysis status. The latter estimates changes
in success probability and input per attempt, averaging paired observations
within each task, tasks within each family, then weighting families equally.
An omitted family defaults to the task. The 95% intervals use the paired
sign-flip inversion and Tango score for binary family outcomes with at least
two families. A null endpoint is open. These exploratory intervals assume
independent families and do not adjust for searching across changes or cohorts.

Choose the acceptable quality loss in advance. The optional
`--margin-pp` takes percentage points. Efficiency improvement requires a
quality lower bound above the negative margin and an input upper bound below
zero. A quality interval wholly above or below zero takes precedence.
Without a margin the analysis makes no efficiency claim. Statistical results
never override a failed strict check. Use a fresh held-out study to confirm
a change chosen after looking at results.

## Check an unchanged repeat

Give a second run of the original configuration a distinct variant name.
Keep the same task, model and repetition identifiers across all three files.
The study author verifies that the two baseline configurations match.

```bash
python cli.py tools compare --baseline base.json --repeat-baseline repeat.json --candidate edit.json --require-cohort recovery --require-improvement --check --json
```

The main pair counts refer to the original baseline and the edit.
The unchanged_repeat block measures variation between the two baseline runs.
The against_repeat block compares the edit with the repeat. Both comparisons
with the edit contribute to the top-level status. Incomplete evidence takes
precedence (exit 3 with the check). A paired loss, new control call or
required action violation against either baseline fails the check (exit 1).

By default a complete comparison without those failures passes the check.
With `--require-improvement`, an unchanged or uncertain effect gives exit 3.
For exit 0 each comparison with the edit must support the same improvement
in quality or in efficiency. The latter needs a predeclared `--margin-pp`.
The effect applies to the whole study. Requiring a cohort checks its presence.
Review each cohort separately before generalizing from the overall result.

## Screen changes against baseline variation

Label the study intervention with the location of the information, such as
name, description, inline help, error or host prompt. Measure each location
on the same assigned tasks. Keep tool order fixed unless order is the
intervention. Use the independent task outcome to select among placements.

```bash
python cli.py tools optimize --baseline base.json --repeat-baseline repeat.json --candidate description.json --candidate error.json --tie-breaker cost_usd --check --json
```

The placements table reports assigned training rows, passes, observed exposure
and unknown exposure. Never filter the selection to just the agents that
requested help. The repeat must be an unchanged run under a distinct variant
name. Give all variants matching task, model and repetition identifiers. Keep
the same interface, protocol, labels and family splits. Include both training
and holdout families. A missing pair or grade blocks eligibility. Duplicate
variant names are invalid.

With the repeat, a stable loss is a case both baselines passed and the edit
failed. This blocks selection, as does a new control call or policy violation
against either baseline. A loss against just one baseline is uncertain.
Such a candidate can enter the holdout for investigation only if it also
recovers a failure shared by both baselines and improves against each.
Prefer clean candidates before ranking by passes and the chosen resource.
An uncertain training loss prevents a passing check. Review the case IDs in
uncertain_losses and repeat them. These labels describe agreement between two
observations. They do not establish statistical significance.

The selected edit must improve against both baselines on holdout. A measured
holdout regression against either still fails the check. A missing improvement
or incomplete evidence without a measured regression gives exit 3.
Omit the repeat to retain the original strict selector.

## Diagnose a failed operation

The stages table counts each assigned row once. Harness defects and ungraded
rows stay separate. Required-route failures are protocol failures. Other
failed tasks use the last recorded target, competitor or invalid invocation.
A competitor indicates selection. A parse error or invalid invocation indicates
arguments. A failed target indicates execution, an unknown status stays
unknown, and a successful target followed by a failed checker indicates
verification. With no such invocation, the stage is discovery. To record an
observed interaction failure, set the failed call's error to protocol.
These are observable symptoms. Review the trace before assigning a cause.

## Replay public names and caller outcomes

```bash
python cli.py tools replay-names --baseline old-graph.json --candidate new-graph.json --callers old-runs.json new-runs.json --check --json
```

The two graphs must describe the same interface. Replay resolves every old
name and alias against the new graph and compares stable operation IDs.
A missing or redirected name fails the check. Graphs alone cover name
resolution only. To test behavior, execute the same old callers on both
versions with independent checkers and supply the two graded study files
in the same order as the graphs. A regression fails the check. Incomplete
pairs and failures shared by both studies make the result inconclusive.
The command reads saved evidence and never executes commands from a trace.

## Routing decisions

Use `tools routing` to ask whether a model picked a suitable skill, command,
API, MCP tool, document or specialist agent from a menu. Supply one recorded
[routing study](https://github.com/intel/dokimi/blob/main/dokimi/dokimi/schemas/routing_study.v1.json)
per variant. The command reads external annotations offline. It neither runs
the agent nor infers calls from text. Compare two arms with the same protocol,
including task inputs, grading rules, models, host and transport.

```bash
python cli.py tools routing --suite revised.json --baseline original.json --json
```

In this example the right specialist declines a handoff. On a different request
the model correctly explains why neither specialist fits, and the host fails
the required literal reply. Check all four grades before editing a label.

```json
{
  "schema_version": "routing_study.v1",
  "protocol": "release-v1",
  "variant": "stock",
  "catalog": [
    {"id": "plan", "kind": "agent", "name": "Plan release"},
    {"id": "apply", "kind": "agent", "name": "Publish release"}
  ],
  "rows": [
    {"task": "publish", "model": "test", "rep": 1, "eligible": ["apply"],
     "visible": ["plan", "apply"], "decision": "selected", "chosen": "apply",
     "dispatch": {"requested": "apply", "resolved": "apply", "accepted": false,
                  "parent_trace": "root", "child_trace": "child", "reason": "declined"},
     "passed": false, "format_ok": true, "input_tokens": 150},
    {"task": "unrelated", "model": "test", "rep": 1, "eligible": [],
     "visible": ["apply", "plan"], "decision": "abstain", "format_ok": false, "dispatch": null}
  ]
}
```

- Give each capability a stable unique ID and kind. An agent offered through
  a function stays an agent. Keep the name and optional description as shown.
  Resolve aliases to IDs before import. Optional parent IDs must form an acyclic
  graph. Use public metadata and redacted source_run_id, revision and event_id references.
- Record one first decision per task, model and repetition. Freeze family and
  eligible IDs by task, including any authority constraints. Multiple IDs may
  qualify. An empty set requires abstention. Set allow_abstain to true when
  abstention is also acceptable alongside a match. Record the ordered visible
  IDs after retrieval or null for unknown exposure. A discovery miss means
  no eligible ID appeared in a known menu on a task with eligible IDs.
- Use selected with a chosen catalog ID, or abstain for an intentional decline.
  Use ambiguous, invalid or missing for unresolved decisions, including truncated
  replies. These stay in assigned and count as unknown for selection. Supply
  format_ok independently. A chosen ID outside the visible menu can come from
  prior knowledge. Only observed menu positions are reported.
- Omit dispatch for unknown evidence, use null for observed absence, and record
  an object for an actual request. A valid dispatch requires an eligible
  requested ID, an eligible resolved ID and acceptance. Rejections and known
  wrong routes fail. Observed absence passes the dispatch grade for a no-match
  task. Observed absence on a task with eligible IDs and missing evidence stay
  unknown. Acceptance alone measures the recipient's response. Keep child
  activity in its own trace. Supply passed only from an independent checker.
- Supply inclusive input_tokens, output_tokens, turns, elapsed seconds and
  cost_usd once per case. Avoid adding child costs to inclusive parent totals.
  Each resource total requires complete coverage. Inspect observed counts.

Read data.all and data.models in JSON output. Rates use known grades. Divide
correct by assigned for confirmed successes across all assignments. Check
no_match_dispatch_observed before interpreting unwanted_dispatches. The
confusions list counts wrong selections by eligible set and chosen ID.
The optional baseline requires matching catalog IDs, kinds and protocol.
The comparison pairs task, model and repetition, rejects changed task contracts,
and lists unpaired cases, changes in chosen IDs or one-based positions, and
gains, losses and unknown pairs for each grade. Inspect losses on neighboring
entries even when totals tie. This descriptive report has no release verdict.
Malformed studies and incompatible comparisons exit with code 2.

## Claude Code handoffs

Read one raw Claude Code stream JSONL file locally. Use a separate invocation
per root session. Keep the original private. The command reports anonymous
integer slots for calls and tasks, with parent links within this report.
It omits tool inputs, output text, paths, public and private agent names,
and raw identifiers. The report contains no task grades or billing totals.

```bash
python cli.py tools handoffs --trace session.jsonl --json
```

Check data.root and data.nested separately. Each Agent or Task request counts
once per parent and tool call ID, even if events repeat or arrive out of order.
In data.calls, parent is the call slot that launched the child, or null for a
root request. Task slots use their own numbering. Follow these rules when
annotating a [routing study](#routing-decisions).

| Evidence | Interpretation |
|---|---|
| A request alone, even if the parent answers successfully | Child outcome unknown |
| A matching tool result with async_launched, isAsync true and agentId | Background launch observed |
| A system task_started and completed task_notification with matching tool_use_id and task_id | Completion confirmed, even without agentType |
| A completed tool result with agentType | Named completion confirmed, with name_matches when the request named a specialist |
| A failed tool result or matching failure notification | Failed handoff |
| Conflicting task IDs, names for the same request or contradictory terminal states | Unknown outcome with conflict set |

When a system event supplies a parent, it must match the request's parent.
When the parent is absent, the tool call ID must identify a single request in
the stream. Ambiguous matches provide no evidence.

A completion counts once across both evidence sources. async_completed
requires the launch acknowledgment and matching start and completion evidence.
Inspect name_matches separately from completion. Record a verified task result
only when the independent checker ran. An aggregate tool result covering
multiple tool_result blocks cannot establish an individual completion.
Missing call IDs cannot be joined and increment missing_ids. A start or
notification without a task ID provides no confirmation. Empty streams,
malformed JSON, invalid parent IDs and multiple root session IDs are input
errors. An empty call list in a partial stream cannot establish abstention.
