<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# System requirements

Dokimi requires Python 3.11 or newer. A CPU is sufficient for the CLI and local static checks. The AI-readiness install-and-help check passed on Ubuntu 24 and Windows 11 on x86-64 with Python 3.12. Execution harnesses have their own platform and runtime requirements.

| What you want to run | What you need |
| --- | --- |
| Install the package | Python with `venv` and `pip`, plus access to PyPI or a package mirror. To install from a source checkout, use Git to fetch it. |
| Scan local guidance or check a skill | Python and read access to the repository or skill files. |
| Generate or judge answers with a hosted model | Network access to the provider and credentials for the selected model. See [provider configuration](reviewing.md). |
| Use a subscription-backed model | The selected coding-agent CLI installed and signed in. See [subscription backends](subscription-backends.md). |
| Execute tasks in Docker or Harbor | A running Docker daemon and access to the required task images or their build inputs. See [supported harnesses](coding-harnesses.md#supported-harnesses) for additional tools and credentials. |

See [installation](installation.md) for setup commands and [external content](external-content.md) for the inputs each evaluation needs.
