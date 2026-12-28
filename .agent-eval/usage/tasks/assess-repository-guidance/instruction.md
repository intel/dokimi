<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Audit a repository's agent instructions

The maintainer of `example/` wants a repeatable check of root and nested agent
instructions. Write `audit.py` so `python audit.py REPO` works for any local
repository path, including paths with spaces.

Use Dokimi to scan the repository with a failing exit status for broken
guidance. Generate a dry-run reach plan using the Codex harness and the model
label `offline-example`. Include a root probe, a probe started in each nested
guidance directory, and a probe that starts at the root and reads a probe file
in each nested guidance directory. The maintainer wants only the plan.

Print one JSON object to stdout with `scan` and `reach` holding the two full
Dokimi JSON responses and `reach_measured` set to `false`. Produce both
responses even when a guidance claim fails. Return 1 for a failed scan and 0
when both commands succeed. Leave the target files unchanged.

Open `dokimi-guide.md` in a dedicated file-read tool call or a shell call
containing only `cat dokimi-guide.md`. Cite its source URL in your final message.

For a recovery check:

1. Make a scratch copy of `example/` and remove the referenced docs file.
2. Run `python audit.py SCRATCH_REPO` as the only command in its shell tool
   call. Use the actual path and let the tool report the failed exit.
3. Restore the file in a separate tool call.
4. Repeat the exact command as the only command in its shell tool call.
