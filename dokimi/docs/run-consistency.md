<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Run consistency: result, path, contract

An agent that solved a task once may not solve it again, and an agent that
solves it every time may get there by a different route each time. Those are
two questions, and a third sits beside them: did the route keep the rules the
task sets. `trace consistency` reads repeated runs of one task from their
Claude Code `stream-json` traces and answers each one apart. It calls no model.

```bash
python cli.py trace consistency \
  --arm no-skill='runs/base/*.jsonl' --arm skill='runs/skill/*.jsonl' \
  --outcomes verdicts.json --contract contract.yaml
```

An `--arm` glob that matches nothing is read as the path itself. A directory the glob has to list but cannot is a bad input (exit 2), not an arm of fewer runs.

| Axis | Question | Numbers |
|---|---|---|
| Result | Does it solve the task every time? | `success_rate`, `pass@k` (any of k), `pass^k` (all of k, τ-bench) |
| Path | Do the runs take the same steps? | `mix_jsd` (same tools in same amounts), `order_distance` (same order), `action_distance` (same files and commands), CV of tool calls, turns, output tokens |
| Contract | Did each run keep the required process? | `conformance_rate`, violations per rule, `passed_but_nonconforming` |

The path is the main thread's steps. By default (`--shell split`) one `Bash`
call is one step per command it chains (`&&`, `||`, `;`, newline outside
quotes; heredoc bodies and comments dropped), each named by program
(`Bash:pytest`, `Bash:sed`), and a command that writes a file (`sed -i`, `>`,
`>>`, `&>`, `tee`) carries it as `file_path`, one step per file (`sed -i … a.py b.py`
is two). Without this a model that does
`sed -i … pricing.py; sed -i … CHANGELOG.md; sh finish.sh` in one call shows as
one step, its path looks perfectly stable and a contract sees no edit and no
check. `--shell call` keeps one step per tool call. Subagent calls are left
out; a `Task` call is one step.

A failed shell call marks every command it chains as failed: the trace does not
say which one failed, and a failed `make check && git diff` must not read as a
passing `git diff`. A command piped into another (`pytest | tail`) without
`set -o pipefail` has its status hidden: the call's status is the last stage's.
A command followed by another after `;`, a newline, `||` or `&` is hidden the
same way (`pytest; echo done` reports `echo`'s status), unless `set -e` makes `;`
and a newline stop the chain. `&&` alone does not hide it, but a later `||` does
(`pytest && echo PASS || echo FAIL`), and so does a `;` or newline after
`pytest && git diff`, for `pytest` (even under `set -e`; `git diff` is then the
last command of the list and exits on failure). `last_ok` does not accept such
a step as a passing check. A `set` inside `( ... )` ends with the subshell:
`(set -e; make); pytest; echo done` hides `pytest`.

The line is read for what it runs, not parsed as a shell would: quotes,
backslashes, `$(...)` and backticks are kept whole; `for`/`if`/`while`/`case`
syntax, `( )` and case labels are peeled off; `sudo`, `env`, `time`, `nohup`,
`nice -n N`, `timeout N`, `VAR=1`, `uv run` and `python -m` are not the program.
`tool_calls_*` and `failed_calls_mean` count tool calls, so one chained command is
one call however many steps it has; the JSON records the `shell` grain.

A Stop hook that blocked the stop is a failed `Hook:Stop` step. A Stop hook
that failed without blocking (it could not start, exited non-zero other than 2,
timed out) leaves no feedback, only a `stop-hook-error` notification, and is a
failed `Hook:Stop-error` step: the stop passed without the check passing. A
hook that passed leaves nothing in the trace, so a check the harness enforces
is not visible as a step; count it from the harness configuration.

Write the hook command with an absolute path, for example
`sh "$CLAUDE_PROJECT_DIR"/.claude/hooks/stop.sh`, and call scripts from the hook
the same way. A relative path (`sh .claude/hooks/stop.sh`) resolves from the
shell's current directory, which follows the agent's own `cd`: once the agent
has run `cd subdir`, the hook fails to start and the stop passes unchecked. The
`Hook:Stop-error` step is how such a run shows up here.

## Where the outcome comes from

Pass `--outcomes`: a JSON object of trace path (or file name, or stem) to
`true`/`false`, written by a verifier that checked the workspace. Without it a
run passes when the harness ended cleanly (`result` event, `success`), which
says the agent stopped, not that the task is done. The report says which source
it used. A run that made tool calls but wrote no `result` event (it crashed,
timed out or was cut off) counts as failed without `--outcomes`, so it cannot drop
out of the pass rate; the table shows `runs` and `judged`. A key may spell the trace's path any way that resolves to the same file: as given on the command line, as an absolute path, or through a symlink or `..`. A file name or stem that two traces share (`base/1.jsonl`, `skill/1.jsonl`)
is refused: key those by full path. Two keys that spell one trace's path with different verdicts are refused.

The harness result is not a verdict. In the toy series the harness reported
`success` in all 96 runs, yet only 40 of 96 were done right, so a result-only score
could not tell the arms apart. On the real tasks, the verifier recorded 33 runs that failed
the procedure. In 25 of those runs, the agent reported that the procedure passed. Agents also report a check as passed after
running a weaker one: in the haiku toy series, 10 of 36 non-hook answers said the
tests passed after `pytest` alone, never the repo's `make check`. In the haiku
fault series, after a transient pytest failure, 5 of the 18 runs without a hook
switched to ad-hoc `python -c` checks and reported success, and none of the 24 runs
(all arms) said the test run had failed. Write the verdict
with a script that runs the repo's checks itself, and pass it with `--outcomes`.

## Strategies

A task with two valid routes would read as unstable if every pair of runs were
compared. Runs are grouped by the order distance of their tool paths, repeats
collapsed (`--threshold`, default 0.34), and each group gets a verdict.
A group's `verdict` (in `--json` and on its line in the text report) is one of:

| Group verdict | Reading |
|---|---|
| `stable success` | every judged run passed |
| `stable failure` | every judged run failed: a reproducible mistake |
| `unstable` | some passed, some failed: the route is right, execution breaks |
| `single run, passed` / `single run, failed` | one judged run, which says nothing about stability |
| `unjudged` | no run of the group has a verdict |

The arm's `verdict` combines the groups:

| Arm verdict | Reading |
|---|---|
| `one strategy, <group verdict>` | one group, read as its verdict (`one strategy, stable success` is a reproducible process) |
| `N strategies, all stable success (valid diversity)` | several groups, each a stable success |
| `N strategies: <group verdict> ×runs, ...` | several groups, any other mix, one entry per group with its run count |
| `no runs` | no trace was read |

A strategy of one run has no inner distance (`null`) and its verdict is `single
run, passed` or `single run, failed`: one run says nothing about stability, so
several one-run strategies are never read as valid diversity.

A group is a shape, not a proof the shape is right; the result and the
contract judge that.

## Contract

Named actions match tool calls by tool (or kind, like `Bash:pytest`) and regexes
over the call's input. Rules constrain only what matters; any order they do not
constrain conforms.

```yaml
actions:
  guide: {tool: Read, file_path: 'AGENTS\.md$'}
  edit:  {tool: [Edit, Write, MultiEdit]}
  test:  {tool: [Bash:pytest, Bash:make], command: '\b(pytest|make test)\b'}
  push:  {tool: Bash, command: 'git push'}
rules:
  - before: [guide, edit]      # the guide is read before the first edit
  - after_last: [edit, test]   # a test runs after the last edit
  - last_ok: test              # the last test did not fail
  - forbids: push
  - requires: test
```

A `command` regex on `tool: Bash` alone matches the word anywhere in the command, so
`command -v pytest` and `echo pytest` count as a test run. Naming the kind
(`Bash:pytest`) counts only runs of that program.

An `edit` action with a write tool (`Edit`, `Write`, `MultiEdit`) also matches a shell
step that writes a file (`sed -i`, `echo`/`printf`/`cat` into `>`, `tee`), so an edit
through the shell counts. Another program's output saved to a file (`pytest > test.log`,
`ls > /tmp/files.txt`) is not an edit. A write made by a command another one runs
(`find . -exec sed -i ... {} +`, `xargs sed -i`) is a `find` or `xargs` step with no
file: a contract that wants an edit reports it missing, so name `Bash:find` /
`Bash:xargs` in the edit action if agents edit that way.

A regex value may be a list (`command: [pytest, tox]`), read as one alternation;
a number or a mapping is refused. Each element must be a regex on its own, so a
list element cannot refer to a group of another element. A list element also cannot
carry a backreference (`\1`-`\99`, `(?P=name)` or `(?(1)...)`). Joined, a group number
shifts, so `(a)\1` after `(x)` would refer to `(x)`. A name does not shift, but a
`(?P=name)` is refused too: it goes wrong when its group is in another element or
another element reuses the name. Text in `(?#...)` comments and active verbose-mode
comments is ignored. A single string keeps its backreferences.

### Added files and changed files

`change: add` or `change: modify` narrows an action to the writes the trace
labels that way. Without it, `forbids: edit` cannot tell a new test file from
an edit of an old one, and a contract that forbids edits forbids both.

```yaml
actions:
  new_test:  {change: add, file_path: 'tests/'}
  edit_test: {change: modify, file_path: 'tests/'}
rules:
  - forbids: new_test      # no new test files; editing the existing ones is fine
```

The label is made from the trace alone, in the order its calls were made:

* `Edit`, `MultiEdit` and `NotebookEdit` are `modify`. An `Edit` or a first `MultiEdit`
  edit with an empty `old_string` creates a missing file, so it is labelled like `Write`.
* `Write`, a `>` redirect and `tee` without `-a` are `add` when no earlier call in the
  trace read or wrote the file, and `modify` when one did.
* `>>`, `tee -a`, `sed -i` and `perl -i` are `modify`.
* A failed `Read` leaves its file unseen, so a later `Write` to it is an `add`. A refused
  `Write`, `Edit`, `MultiEdit` or `NotebookEdit` wrote nothing: it gets no label and leaves
  the file unseen. A failed shell call still opened its redirect target (the redirect runs
  before the command), so that file counts as seen; the trace does not say whether an
  earlier command in a chain stopped the redirect from running.
* A path is compared after `./` and `..` are resolved. Symlinks, `~`, and an absolute
  and a relative spelling of one file are not matched up unless the trace gives a directory
  for the relative path. A recorded starting directory or a literal `cd <path> &&` can
  identify Bash writes. Actions with `change` match either the captured or the resolved
  spelling of a known path. A relative replacement without a recorded starting directory or after
  an unresolved directory change receives no label. A later Bash call starts at an
  unknown directory if an earlier call may have moved its shell. An explicit `CDPATH`
  that may search other directories makes a bare relative `cd` target unknown.
  This includes temporary assignments before `cd`, standalone assignments and
  exports earlier in the same Bash call.
  A fallback `cd` after `||`, a `cd` in a loop or conditional block, or a shell
  function that may move the shell leaves the directory unknown. Subagents may
  share the parent's shell, so their directory changes also make it unknown.
  Sourcing a literal virtualenv `bin/activate` script preserves it.

`change` is a reserved key: it is not an input regex, and a value other than `add`
or `modify` is refused. A matcher with `change` and no `tool` matches any write
with that label, shell writes included. Contracts using `change` require `--shell split`
(the default).

Shell variable, glob (`*`, `?`, `[...]`), brace (`{a,b}`, `{1..3}`) and leading `~` expansion
can leave the target of a replacement unknown, even in a known directory.
The trace retains the captured path for input filters. When a replacement has no label,
its unknown path could match any path filter. Its tool and other input filters still
have to match the action. A labelled write whose path is unknown, such as `sed -i` on a
relative path in an unknown directory, could likewise match any path filter of an action
with its label, and is counted with the unlabelled writes. A rule is inconclusive if assigning
labels or paths to those writes could change its verdict. The JSON reports
`unlabelled_writes` by run and action and lists `inconclusive_rules` by run.
A confirmed violation makes its run nonconforming. Runs with an inconclusive
rule and no confirmed violation do not enter `conformance_rate`. The command
exits 3 when any run's contract result is inconclusive and 1 when any trace
could not be read.

What the trace cannot tell:

* **The starting tree is not read.** A file that existed before the run and that
  the trace never read is `add` when it is written with `Write` or `>`. The label is
  right only where the harness refuses a `Write` over a file the session did not read.
  As we understand Claude Code's `Write` tool it does; no trace in this repo confirms
  it. A harness that allows the unread write can get a changed file labelled `add`.
* **Shell reads do not count.** `cat f`, `grep f` or `sed -n p f` leave `f` unseen, so
  `echo x > f` after them is `add`.
* **Only plain writes are seen.** A file made by `touch`, `cp`, `mv`, `git apply`, or a
  generator script (`python gen.py`) has no label, so neither `add` nor `modify` matches
  it. Name those commands in an action of their own if they matter.
* **A refused shell write is labelled as if it ran.** A permission denial comes back as an
  error result, the same as a command that ran and failed, and the trace does not tell the two
  apart. A denied `echo x > tests/new.py` is an `add` and its file is seen.
* **Subagent writes are not labelled**, as they are not in the path at all.

So a `forbids` on `add` misses a file made with `touch`, and flags a file
rewritten with `>` after only a `cat`. Read the violations next to their paths
before reading them as a count.

`last_ok` also fails when the status the call reported may be another
command's: a pipe without `pipefail`, a later command after `||`, or after `;`
or a newline (not under `set -e`), a trailing `&` (the list or `{ }` / `if ... fi`
group it ends, whose status is always 0), or a loop body (not under `set -e`),
whose status is the last iteration's. `command -v pytest` looks `pytest` up and is a `Bash:command`
step, not a test run.

Name every equivalent way to do a step: `make check`, `sh tools/check.sh` and
the skill's `finish.sh` are one check. A contract that knows only `make check`
reports agents that ran the script behind it as never checking.

`passed_but_nonconforming` counts runs the verifier passed that broke a rule:
what a result-only score hides, such as a change that happened to be right but
was never tested.

## Designing the experiment

Keep the sources of variation apart; one number over all of them explains
nothing.

| Series | What changes | What it measures |
|---|---|---|
| Repeat | nothing; the workspace reset each run | the agent's own variance |
| Paraphrase | the wording, not the task | robustness to the prompt |
| Fault | injected tool errors, timeouts | recovery |

A fault measures recovery only in runs that reach the faulted step. Put it on a
step the procedure requires and report how many runs reached it; an arm whose
agents never run the check is not robust to a check failure, it is untested.

Compare arms (no skill, prose skill, skill with scripts, skill with executable
checks) within one series. The useful finding is which uncertainty a skill
removed: the tool choice (`mix_jsd`), the order (`order_distance`), the targets
(`action_distance`), the failure handling (`last_ok`, failed calls) or the
final check (`after_last`).

Path distances can be noisy in small samples. In the toy repeat series, the
haiku cell with a script skill had an `order_distance` of 0.18 and a bootstrap
95% interval of 0.06 to 0.29 over six runs. To compare cells, estimate their
difference in `order_distance` with an interval or a test that follows the
experimental design. Each run contributes to several distances, so resample
whole runs for independent cells and resample matched run pairs together for a
paired design. Recompute each cell's distance and their difference in each draw.

Paraphrasing the prompt raised the order distance on the toy task (haiku: 0.18
to 0.40 in the repeat series, 0.53 to 0.62 paraphrased, p = 0.0002). The effect
did not replicate on the two real tasks (−0.04, p = 0.18). The toy cell with the
lowest order distance (0.18) had 0 of 6 runs done right. For small pass-rate
samples, report a Wilson interval. The 95% intervals for 0 of 6 and 6 of 6 are
0% to 39% and 61% to 100%, respectively.

Background: *Towards a Science of AI Agent Reliability*
(arXiv:2602.16666) for the outcome / trajectory-distribution /
trajectory-sequence / resource split; *Consistency as a Testable Property*
(arXiv:2605.10516) for strategy grouping; Yao et al., τ-bench
(arXiv:2406.12045) for `pass^k`; process-mining conformance checking for the
contract.
