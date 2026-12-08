<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A host agent, its isolation probe and a host example start a relocatable Python** — an
  interpreter that finds its `libpython` through `LD_LIBRARY_PATH` (macOS: `DYLD_LIBRARY_PATH`), as
  `actions/setup-python`'s does on a CI runner, did not start there: `libpython3.14.so.1.0: cannot
  open shared object file`. The allowlisted environment of the `docker-claude-host*` agents, of
  `catalog trigger-probe`'s `claude` and of the `docker-probe-host` probe dropped both names, so a
  `python3` the agent ran failed, and the probe's `python3` fallbacks (used without `curl`, `wget`
  or `getent`) counted a fetch and a DNS lookup that never ran as blocked. The `subprocess` backend
  of example execution kept `LD_LIBRARY_PATH` but not `DYLD_LIBRARY_PATH`. Both names are now passed
  on; the agent in a container still gets neither. On macOS a `python3` started through `/bin/sh` or
  `/bin/bash` (the probe, the agent's Bash tool) still loses `DYLD_LIBRARY_PATH`: SIP strips `DYLD_*`
  when a protected binary starts.
