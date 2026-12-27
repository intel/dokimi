<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Run checks through an agent or CI

For coding agents operating Dokimi and maintainers integrating checks into automation. Start from an explicit subject, scope and output location; select the same workflow a human would use.

When the user needs a new product skill, [take the authoring assignment](product-skill.md#give-your-agent-the-assignment), [initialize a workspace](create-skill.md) and follow its `AUTHORING.md` with the product expert. Record the next open question in `brief.md` so another agent can resume the interview.

## Produce a key-free catalog report

After [installation](README.md):

```bash
dokimi catalog eval /path/to/catalog --tier static --out-dir /path/to/receipts
```

The output directory must be outside the catalog checkout and its ancestors, and empty or contain only this command's earlier receipts. No model, Docker, bundled skill script or task verifier runs in this static tier.

**Outputs:** `catalog.json`, `plan.json`, `result.json` and `report.md`. Exit 0 means deterministic checks passed; 1 means validation findings; 2 means unusable input/output. A static pass does not establish task performance. See [catalog receipt semantics](../external-content.md) before implementing a gate.

## Run repeatably

- Pin Dokimi, subject revision, content, harness and model configuration.
- Validate input and output contracts for the selected command; do not assume every command shares the same JSON format or exit codes.
- Preserve failures, partial runs and missing measurements. An absent result is not a pass.
- Estimate paid work and use only the budget controls supported by that track. Keep credentials in the execution environment.
- Keep receipts with the tested revision; redact sensitive content before sharing artifacts that contain source text.

Use [runs list/show](../runs.md) to inspect supported stored artifacts without new model calls. Use [baselines and comparison workflows](../benchmarking-and-comparison.md) for regression gates, after establishing a qualified evaluation set. For a repository with a `repo-eval.yaml`, the reusable workflow `uses: intel/dokimi/.github/workflows/repo-eval.yml@<sha>` runs `eval check --schema-only`, `repo scan` and `eval check` with no model and no secret; see *CI for a repository* in [section 9 of the repository evaluation contract](../repo-evaluation-contract.md#9-running).

## Know the implementation boundary

Existing checks and baseline workflows are usable. A universal autonomous optimize/publish/revalidate lifecycle is not implemented as one complete workflow; see [continuous evaluation cards](../features/continuous-evaluation.md).

**Done when:** the operator can tell validation failure, execution failure, insufficient evidence and a measured regression apart, with a report tied to the input revision.

[Skill route](skills.md) · [Repository route](repositories.md) · [Result interpretation](results.md)

To change Dokimi itself rather than operate it, follow [contributor guidance](contributors.md).

[CI and evidence lifecycle plans](../development/README.md#repeatable-ci-and-evidence) · [CLI migration notes](../development/interfaces.md)

## AI-Ready release checks

`dokimi release check` [free] checks one delivery profile for checklist
Actions 1–4. It accepts a `release_check_spec.v1` JSON file and records each
check in a `release_check.v1` artifact.

```bash
dokimi release check release-spec.json --out results/release-check.json --json
```

The specification identifies the `product` and `profile` and can include
these fields. Relative source paths are relative to the specification.

- `quickstart` names `install` and `run`, each with its source document and
  one-based `block` number. A source is a Markdown document, whose blocks are
  its fenced code blocks, or a rendered HTML page, whose blocks are its
  `<pre>` elements in page order (line numbers left out). Dokimi executes
  both blocks as published, in the same shell session on the machine running
  Dokimi, with a fresh Python environment and home directory. Use only
  trusted sources. Run specifications that execute remote snippets on a
  disposable machine or in a container. A block is a shell block; set
  `"language": "python"` on a block to run it as a Python file with that
  environment's `python`. A reStructuredText source (a `.rst` or `.rst.txt`
  name, or a `.. name::` directive in the text), an AsciiDoc source
  (`.adoc`, `.asciidoc`), a notebook (`.ipynb`), a Markdown fence with no
  closing fence and an HTML `<pre>` with no closing tag are recorded as
  inconclusive and nothing is run: name the rendered HTML page or a Markdown
  file instead.
  Set `shell` to `sh`, `bash`, `cmd` or `powershell` if the snippets use a
  specific shell. Write `cmd` snippets as commands for the Command Prompt.
  Supply input to commands through redirection within the snippet. Commands
  in a pipeline or compound statement must propagate failures that should
  fail the check.
  Optional `preflight` lists the arguments of a hardware probe. Set
  `workaround` if the corresponding agent install required a command change.
  When a run fails (the preflight, the creation of the Python environment, the
  install or the quickstart), its row keeps the end of the output in
  `log_tail`: the last 15 lines of stdout then stderr, which are captured
  apart, so their interleaving is lost, each line cut at 500 characters, with
  URL credentials replaced by `***` and the run's temporary workspace path by
  `<workspace>`. A run that printed nothing has no `log_tail`. The text output
  prints the kept lines under the row.
  The Python environment, the home directory and the working directory are made
  in the system's temporary directory, which `TMPDIR` moves, so an install needs
  its room there.
- `retirements` lists the `package`, `module`, `final_version`, `successor`,
  `readme` and `docs` for each retirement. The check uses PyPI's Simple API
  project status, the opening text on both pages and a clean import of the
  pinned final version. Set `simple_api` to read an alternate Simple API
  response. The banner check reads the title and the first five visible
  Markdown text lines or HTML text blocks. On an HTML page that marks its
  content with a `main` element or `role="main"`, the blocks are read from
  inside it, so the theme's links, sidebars and announcement bars outside it
  fall outside the check. Place the retirement banner in the page's main
  content. Use `Archived` as the page title or explicit wording such as
  `is archived` or `replaced by`. The import warning must name the successor.
  A failed install or import of the final release keeps its `log_tail`, as
  for the quickstart, and so does an import whose warnings do not name the
  successor. The
  categories `DeprecationWarning` and `PendingDeprecationWarning` qualify by
  category. Other warnings must include retirement wording. An empty list
  explicitly declares no retirements.
  Set `scope` to `module` when a module is retired from a package that goes on.
  A module retirement checks only the `docs` page banner and the import warning,
  in items named after the `module`, such as `dpctl.tensor docs banner`.
  It skips the PyPI status and the README, which stay current for the package,
  and does not read `readme` or `simple_api`. Any other `scope`, or none, is
  read as a package retirement, and only a package retirement requires `readme`.
- `listings` names the checked listings by `id` and `source`. Set `fields`
  to exact dotted JSON values or `contains` to the expected text on that
  listing. Include PyPI, conda-forge, Docker Hub, Hugging Face, GitHub and
  any other channel the release claims.
- `pages` lists the top doc pages, with `id`, `source`, expected `title`
  and `lead` phrases, and the `markdown` source. Each page row records
  all three checks, title, lead and Markdown copy, in `checks`, and the
  row's status is the worst of them. Set `lead_lines` to
  change how many visible Markdown text lines or HTML text blocks are read. The
  default is five. The blocks of an HTML page are read from inside its main
  content, as for the banner check above. Set `docs_files` to the locations of `llms.txt` and `llms-full.txt`.

Exit 0 means all four checks pass, 1 means a failed check, 2 means invalid
input, and 3 means some required evidence was inconclusive and no check
failed. Unavailable evidence, an unsuccessful hardware preflight, or an
execution timeout leaves an inconclusive record. So does an install or
retirement step (the documented install, the final release install or its import)
that fails with an environment failure in its output: a network or disk error, or
a missing GPU or Docker. Once the documented
quickstart begins, a nonzero exit is recorded as a failed check.
