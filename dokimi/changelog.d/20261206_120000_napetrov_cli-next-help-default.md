<!--
A changelog fragment. See changelog.d/README.md.
-->

### Changed

- **The CLI suggests `--help` for centrally handled `--json` input errors.** When a command raises an input error before printing a JSON document, the CLI's exit-2 document includes the command's free `--help` step in `next`. The parser and commands that previously opted in already supplied this step. A command that emits its own document controls its `next` field.
