<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Installation

Install Dokimi from PyPI with Python 3.11 or newer. The steps below install the published package into a virtual environment and verify that the CLI starts.

## Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install dokimi
python -m dokimi --help
```

## Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install dokimi
.\.venv\Scripts\python.exe -m dokimi --help
```

The help output lists commands including `repo`. You can run `dokimi --help` directly when the virtual environment is active.

## Install from source

Use an editable install to try features documented for `main`. Clone the repository and enter the checkout root.

```bash
git clone https://github.com/intel/dokimi.git
cd dokimi
```

On Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ./dokimi
.venv/bin/python -m dokimi --help
```

On Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ./dokimi
.\.venv\Scripts\python.exe -m dokimi --help
```

`./dokimi` is the project directory inside the checkout. Check [system requirements](system-requirements.md) before running a workflow and see [troubleshooting](troubleshooting.md) if installation or verification fails.

## Run your first check

Start in the directory where you created `.venv`. Save the path to its Python interpreter, then change to the root of the repository you want to inspect. Replace the example repository path with your own.

On Linux:

```bash
dokimi_python="$(pwd)/.venv/bin/python"
cd "/path/to/repository" && "$dokimi_python" -m dokimi repo scan .
```

On Windows PowerShell:

```powershell
$dokimiPython = (Resolve-Path -LiteralPath .\.venv\Scripts\python.exe).Path
Set-Location -LiteralPath 'C:\path\to\repository' -ErrorAction Stop
& $dokimiPython -m dokimi repo scan .
```

The scan checks the repository's agent guidance without model credentials. The [repository guide](start/repositories.md) walks through a finding and its fix.
