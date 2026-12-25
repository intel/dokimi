<!--
A new changelog entry must be created by running `scriv create`.
See the "Adding an entry" section of changelog.d/README.md.
-->

### Added

- **`dokimi repo run --egress-proxy` puts the agent behind an egress proxy.** The agent's container gets a per-cell network with no route out, and the only exit is an egress sidecar that runs the proxy of the solver sandbox and allows the profile's and task's `egress` hosts. Every request, allowed or denied, is written to the cell's `egress.jsonl`, so `dokimi repo security` can report `egress-denied`. The sidecar and network are removed on every exit path. Off by default: runs without the flag keep their execution ids and cells. It cannot be combined with `--agent-network`.
