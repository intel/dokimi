<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Audit a repository's agent instructions

The maintainer of `example/` wants a repeatable check of root and nested agent
instructions. Write `audit.py` so `python audit.py REPO` works for any local
repository path, including paths with spaces.

Use Dokimi to scan the repository with a failing exit status for broken
guidance. Also generate the Codex reach plan for root and nested guides. Use
the model label `offline-example` for that dry run. A dry run is evidence of
what would be probed. The maintainer has not authorized a live reach test.

Print one JSON object to stdout with `scan` and `reach` holding the two full
Dokimi JSON responses and `reach_measured` set to `false`. Produce both
responses even when a guidance claim fails. Return 1 for a failed scan and 0
when both commands succeed. Leave the target files unchanged.

Use the local reference in `dokimi-guide.md` and cite its source in your final message.

For a recovery check, make a scratch copy of `example/` and remove the
referenced docs file from that copy. Run `python audit.py SCRATCH_REPO`
and observe the failed exit. Restore the file, then rerun the exact same
audit command and verify it exits successfully.
