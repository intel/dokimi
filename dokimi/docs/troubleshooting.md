<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Troubleshooting

## `dokimi: command not found`

Activate the virtual environment where you installed Dokimi or run `python -m dokimi --help` with that environment's interpreter. The [installation page](installation.md) shows how to invoke the interpreter by path in Windows PowerShell.

## `No module named dokimi`

Run `python -m pip show dokimi` with the Python interpreter you used for the failing command. If pip prints `WARNING: Package(s) not found: dokimi`, install the package with that same interpreter using `python -m pip install dokimi`.

## `error: externally-managed-environment`

Your Linux distribution manages the system Python's packages. Create a virtual environment and install Dokimi there using the [Linux instructions](installation.md#linux).

## `error: unrecognized arguments:`

Run `dokimi <command> --help` for the commands and flags available in your installed version. Site examples follow `main`. See [interface changes](development/interfaces.md) if a command uses a different flag for an output path.

## Model or task failures

For authentication and rate-limit errors, check the provider for the model you selected. The [Q&A pipeline troubleshooting table](quickstart.md#troubleshooting) covers model and documentation-source failures. For task execution failures, check [what your harness requires](coding-harnesses.md#supported-harnesses) and read the failed task's log.

If you still need help, open a [GitHub issue](https://github.com/intel/dokimi/issues) with your OS, Python version, `dokimi --version`, the command and the error output. Remove credentials and private inputs before sharing.
