<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Check an llms.txt index

[Feature card](features/discovery.md#49-check-an-llms-txt-index)

`llms.txt` is the agent-facing index of a docs site: the first file an agent reads to decide
whether a tool fits the task and where to look next. `dokimi docs llms-txt` checks it
statically. It makes no network or model call.

The Dokimi site publishes its own [llms.txt](https://intel.github.io/dokimi/llms.txt).
The site build copies the Markdown sources for guides and the generated CLI reference.
The [llms-full.txt](https://intel.github.io/dokimi/llms-full.txt) bundle contains those pages
with links resolved against the original published pages.
A guide at `page/` has a `page.md` copy, and a section backed by `README.md` also has an
`index.md` copy. Links into the source repository point to GitHub in these copies.
The HTML pages point to `llms.txt` and to their Markdown alternate where available.
Browse the rendered site for the API reference.

```bash
dokimi docs llms-txt site/llms.txt          # a file
dokimi docs llms-txt site/                  # a directory with llms.txt at its top
dokimi docs llms-txt site/ --json           # cli_output.v1 on stdout
dokimi docs llms-txt site/ --token-budget 4000
```

## Checks

| Check | Severity | What it wants |
|---|---|---|
| `title` | fail / warn | One `# <Product name>` H1 (warn on more than one) |
| `summary` | fail | A `> one-line summary` blockquote under the title |
| `links` | fail / warn | Markdown links to the docs; warn on a list link with no `: description` |
| `when_to_use` | warn | A `## When to use` section |
| `when_not_to_use` | warn | A heading such as `## When not to use` |
| `size` | warn | At most `--token-budget` estimated tokens (default 2000) |

Both inline and reference-style Markdown links count. Link labels may contain brackets, and a
labeled link may put its destination in angle brackets. A bare autolink such as
`<https://example.com/quickstart.md>` does not satisfy the links check. The `when_not_to_use` check looks for the heading. Name an alternative in
the section to help agents choose another tool.

Fenced examples and HTML comments do not satisfy the structure checks. A fenced example is read as CommonMark
reads it, in a block quote or a list item too, and a fence line ends a paragraph, so an HTML comment opened in
that paragraph does not run across the example. Links in code spans do
not count as documentation links. Their text still counts toward the token budget.

## Output and exit code

Text output is one tab-separated row per finding (`severity, check, file:line, message, fix`;
line 0 means the whole file), then a verdict line. With `--json` the findings are under
`data.findings` and as the subject's `findings`; `verdict` is `fail` or `pass`.

The exit code is 1 when a `fail` finding exists and 0 otherwise, so a docs CI job can gate on
it. Warnings do not fail the run. A missing file is an input error (exit 2).
