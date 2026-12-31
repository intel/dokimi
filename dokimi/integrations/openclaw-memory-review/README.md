<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Dokimi Memory Review for OpenClaw

An owner-operated CLI plugin reviews daily notes for one standing preference, the line
`- Default report format: PDF` (or another format) in the workspace's `MEMORY.md`.
It shows a source quote and a diff. The operator can approve, reject, or undo the edit.
Use it with a private, locally owned file workspace on POSIX with exclusive access
during writes. The lock serializes plugin commands. Other file editors and remote
memory providers do not participate in that lock.

## Install from this checkout

From the repository root, install the Python runtime and build the independent npm package:

```bash
python3 -m venv .venv-openclaw
.venv-openclaw/bin/pip install ./dokimi -r dokimi/integrations/openclaw-memory-review/requirements.txt
export DOKIMI_PYTHON="$PWD/.venv-openclaw/bin/python"
cd dokimi/integrations/openclaw-memory-review
npm pack
openclaw plugins install ./dokimi-memory-review-0.1.3.tgz --force --accept-capabilities
openclaw memory-review --help
```

The local archive install above accepts the reviewed package and its capabilities.
The Bedrock client uses the default AWS credential chain and AWS_REGION (default
us-east-2). Use an account with access to the selected inference profile.
Review only a workspace whose dated notes may be sent to that provider. The
initial review without a checkpoint sends MEMORY.md and the full dated archive.
After a checkpoint Dokimi sends the current memory, the selected day, changed
notes, and explicitly referenced dated notes. Removed notes require manual review.
A checkpoint sets the baseline for context selection. Preparing a selected day
can review it even if the note was already present at the checkpoint.

## Review a change

In an existing workspace take a checkpoint before adding a daily note. The default
model is Haiku. Sonnet uses Bedrock's JSON Schema response format.

```bash
openclaw memory-review checkpoint --workspace "$WORKSPACE"
# After the owner adds memory/2026-12-20.md:
openclaw memory-review prepare --workspace "$WORKSPACE" --date 2026-12-20 --model sonnet
openclaw memory-review approve --workspace "$WORKSPACE" --id "$PROPOSAL_ID"
openclaw memory-review undo --workspace "$WORKSPACE" --id "$PROPOSAL_ID"
```

To decline a pending change, run `openclaw memory-review reject --workspace "$WORKSPACE" --id "$PROPOSAL_ID"`.
The owner's rejection settles this date for the revisions of the sources the model
reviewed. Scheduled retries return `rejected` without a diff or model call,
including after a checkpoint, a model switch, or an unrelated new daily note.
Approval of a draft covered by the rejection is refused. Editing a reviewed
source or supplying a previously unseen policy with `--context-date` allows
another review. A later dated request can also be reviewed on its own date.
For drafts from 0.1.1, the saved inventory supplies the source revisions. Rejection
leaves MEMORY.md intact. Use undo for a previously approved edit.

For a reference such as “as agreed with Finance”, a model may return
`needs-context`. Supply the date of the actual policy to retry:

```bash
openclaw memory-review prepare --workspace "$WORKSPACE" --date 2026-12-20 --context-date 2026-12-04 --model sonnet
```

Inspect the quote and the actual policy before approving. Unknown policies cannot
be recovered from wording alone. The model can also overlook an implicit reference.
A proposal must quote a phrase from the selected note. For a request without
policy context, the quote must include the new format when the note names it.
A review returns a pending proposal, a request for context, no proposal, unchanged
inputs, or no eligible input. A partial or invalid provider reply is an error.
A completed model call reports Bedrock usage on valid responses. Checkpoints,
pending proposals (including private memory text) and approvals are stored in
the owner's XDG state directory under dokimi-memory-review, keyed by workspace.
An approval checks every source digest. Undo checks the approval and the current
file contents. Keep this state private. No background schedule is installed.
A local owner-controlled scheduler can invoke prepare and deliver its output privately.

The newest approved event date owns the standing format. Preparing an earlier
note returns `superseded` and its `approved_date` without calling the model.
Earlier drafts also cannot be applied over that approval. Undo the newer
approval first, or record a new dated decision if the owner changes their mind.
Undo checks the approved memory contents and allows other daily notes to change.

A completed no-proposal review saves a local fingerprint of the model profile,
prompt, schema and selected inputs. An identical retry returns `unchanged` without
usage. Repeating a pending review returns the same diff and proposal ID with
`cached: true` and no new usage. Changes to the inventory, checkpoint, selected
context, or model invalidate the receipt. Requests for context and errors can
be retried. Review commands reconcile interrupted memory/approval writes from a
private journal before continuing.

If `MEMORY.md` was edited during an interruption, the command prints the
journal path and the expected before and after digests. Save a copy of your
edited file and compare it with the saved proposal in the same state directory.
Restore the exact before or after contents to match the decision you want to
keep. The next command reconciles the approval and clears the journal.

## Publish to ClawHub

This integration has its own package version. From its directory in a clean,
merged Dokimi checkout, build the archive and preview the exact bytes to publish.
Set `CLAWHUB_OWNER` to the handle of a publisher you manage. The source commit
and path identify the plugin in this monorepo.

```bash
archive=$(npm pack --silent)
clawhub package validate .
clawhub package publish "./$archive" --family code-plugin --owner "$CLAWHUB_OWNER" \
  --source-repo intel/dokimi --source-commit "$(git rev-parse HEAD)" \
  --source-path dokimi/integrations/openclaw-memory-review --dry-run
```

Sign in with `clawhub login` and check the publisher account with `clawhub whoami`.
Use the same publish command with `--wait` in place of `--dry-run` to submit the
release. Once review completes, verify the listing with
`openclaw plugins search dokimi` and use the publisher-qualified install command
shown on the listing. Install the Python prerequisites above on the host.
