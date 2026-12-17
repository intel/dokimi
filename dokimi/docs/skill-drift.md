---
depends_on:
  - dokimi/dokimi/commands/skill_capture_help.py
  - dokimi/dokimi/commands/skill_drift.py
  - dokimi/dokimi/novelty/skill_drift*.py
  - dokimi/dokimi/schemas/skill_drift*.json
  - dokimi/dokimi/scorecard/release_sources.py
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Check skill claims across releases

Use `dokimi skill drift` when a skill depends on a changing CLI, package,
container image, or vendor recommendation. It evaluates a reviewed claim list
against evidence for each target version and environment.

```bash
python cli.py skill drift path/to/drift-spec.json --skill path/to/skill \
  --out results/skill-drift.json
```

Put the claim manifest and any evidence snapshots alongside the skill in its
content repository. Assign stable IDs to the targets and claims. Use the same
skill revision across the matrix. Choose a known working release as the
baseline, then add versions and platforms your users can encounter.

```json
{
  "schema_version": "skill_drift_spec.v1",
  "baseline": "old",
  "targets": {
    "old": {
      "version": "1.0",
      "environment": "Linux",
      "sources": {"install": {"location": "snapshots/install-1.txt"}}
    },
    "new": {
      "version": "2.0",
      "environment": "Linux",
      "sources": {"install": {"location": "snapshots/install-2.txt"}}
    }
  },
  "claims": {
    "image": {
      "statement": "The upstream guide recommends the example/server image.",
      "path": "SKILL.md",
      "quote": "Use the example/server image.",
      "dependency": "unguarded",
      "check": {
        "source": "install",
        "contains": "docker pull example/server:",
        "contradicts": "docker pull example/new-server:"
      }
    }
  }
}
```

## Collect evidence

Use `content novelty atoms` to help inventory the skill, then review statements
against the original skill text. Give each claim one testable assertion with an
exact, unique quote. `path` is relative to the skill directory and may point to
a reference file or script. A changed or ambiguous quote requires review before
the audit runs.

Each target maps the source names used by the claims to local snapshots or
HTTP(S) URLs. Local evidence paths are relative to the manifest directory.
Add an `origin` URL to a local snapshot to retain provenance. Use `--online`
to fetch declared URLs. Prefer an exact release or commit and archive the
checked text when exact replay matters. The runner records the checked text's
SHA-256 and reads a source once per run when multiple claims use it.

Use `--out-dir` with a new directory to archive the sources used by an audit
and write a replay manifest. If an applicable check uses an HTTP(S) source,
archiving requires `--online`. The directory preserves direct HTTP status codes
and fetch failures, along with the source text and its digest when available.
Specify a separate path for the optional audit JSON.

```bash
python cli.py skill drift path/to/drift-spec.json --skill path/to/skill \
  --online --out-dir results/drift-evidence --out results/skill-drift.json
python cli.py skill drift results/drift-evidence/manifest.json --skill path/to/skill
```

The guidance-only installation can replay saved evidence. Fetching new HTTP
evidence with `--online` uses `httpx` from the full installation.

To capture help from the CLI installed in the target environment, pass the
exact executable and arguments after `--`. This command runs the selected
program locally with a 30-second deadline. It writes a new file on success and
uses stderr when stdout is empty. When a command exits with an error after
printing recognizable long-option help, the capture can use both streams.
JSON output includes the command's exit code. Add the saved file as a local
evidence source in the manifest.

```bash
python cli.py skill capture-help --out results/serve-help.txt -- vllm serve --help
```

Each claim can declare one check.

| Check | Input and verdict |
|---|---|
| `contains` and optional `contradicts` | Exact literals in a saved text, tagged source file, or versioned docs. A single matching literal supports or contradicts the claim. Both or neither leave it unverified. |
| `option` | An exact long option declared in captured CLI help. An absent option remains unverified because help can omit options. |
| `json_path` and `equals` | Exact comparison with a scalar from registry, package, or other structured JSON. For example, `["info", "version"]` selects a package version, while `["files", 0, "filename"]` selects the first file's name. A missing path or invalid JSON leaves the claim unverified. |
| `http_exists` | For a reviewed public endpoint, set this to `true`. A direct HTTP 200 supports existence. Direct HTTP 404 or 410 contradicts it. Redirects and other responses leave the claim unverified. |
| `pypi_wheel` | Set this to the project name and point the source at release-specific PyPI JSON. The check looks for an unyanked wheel matching any wheel tag declared for the target. Missing target tags, a mismatched release, or invalid evidence leaves the claim unverified. |

Use authoritative evidence and narrow literals that express the assertion.
A documentation guide can establish what the vendor recommends. Registry
metadata can establish what it publishes. A runtime claim needs an
appropriate environment and a task verifier. Use `http_exists` for claims
about an exact public registry tag, for example
`https://hub.docker.com/v2/repositories/intel/vllm/tags/0.17.0-xpu`.
Leave `check` absent to include a claim that still needs manual verification or
a task. The audit command only reads evidence, so skill text and manifests
can be inspected without executing their commands.

For example, use `"pypi_wheel": "dpnp"` with
`https://pypi.org/pypi/dpnp/0.19.1/json` and target `version` set to `0.19.1`.
Set `wheel_tags` on each target to the tags relevant to that claim. For an
exact CPython 3.11 wheel on Linux x86-64 with a manylinux 2.28 baseline, use
`["cp311-cp311-manylinux_2_28_x86_64"]`. Broader compatibility claims require
all applicable tags, including ABI and platform fallbacks. The check covers
wheel publication by tag. Package metadata, dependency resolution, and
installation can supply further evidence.

Use `applies_to` to list the target IDs where the claim applies. Omit it
for a claim applicable to the whole matrix. A target outside the list
gets an out-of-scope verdict and is excluded from that claim's retention
denominator.

## Read the results

`--out` writes a `skill_drift.v1` artifact with every claim, its skill
file and line range, each verdict, and the evidence source and digest.
`--json` prints the same payload in the CLI output envelope. The text
output shows the counts and points to claims that need review.

Label each reviewed claim by its dependency on the ecosystem.

- **General** is independent of a particular ecosystem detail.
- **Scoped** states which release, hardware, or setup its advice covers.
- **Adaptive** gives an agent a way to detect the environment and handle variation.
- **Unguarded** assumes a changing detail without stating its scope or how to check it.

The dependency rate uses all reviewed claims as its denominator. The
unguarded rate uses only ecosystem-dependent claims. Both reflect the
reviewed inventory and its labels.

For a target's confirmed retention rate, start with claims supported on
the baseline, remove claims outside the target's scope, and divide the
number still supported by the remaining count. The report also gives
contradicted and unverified counts for that same set. The rate is a lower
bound on observed compatibility when evidence is missing. An empty
denominator yields `null`.

The exit code is `0` for a complete assessment with no contradictions,
`1` for any contradiction, `2` for invalid input or an unwritable
output, and `3` when claims remain unverified and none were contradicted.
For advice that needs an XPU, a driver, or a live service, use the
[executable task track](contributing-terminal-bench-task.md) to measure
the same task with and without the skill in each pinned environment.
