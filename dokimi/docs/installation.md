<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Installation

Install Dokimi from PyPI with Python 3.11 or newer. The steps below install the published package into a virtual environment and verify that the CLI starts.

**Creating a product skill?** [Use the source setup and example](start/product-skill.md#set-up-dokimi) for the current workflow and the offline pilot command.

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

### Verify a complete scan

This Python example creates a temporary test repository, checks its instructions for a missing path and checks again after the path is corrected. Save the example as `check_dokimi.py`. Run `.venv/bin/python check_dokimi.py` on Linux or `.\.venv\Scripts\python.exe check_dokimi.py` in Windows PowerShell from the directory where you created the virtual environment.

```python
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

def scan(repo, target):
    (repo / "AGENTS.md").write_text(f"Follow `{target}`.\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "dokimi", "repo", "scan", str(repo), "--json"],
        cwd=repo,
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    output = json.loads(result.stdout)
    report = output.get("data", output)
    claim, = report["claims"]
    if (claim["file"], claim["kind"], claim["claim"]) != ("AGENTS.md", "path", target):
        raise RuntimeError(f"Unexpected claim: {claim}")
    return claim["status"], report["counts"]["fail"]

with TemporaryDirectory() as directory:
    repo = Path(directory)
    (repo / "docs").mkdir()
    (repo / "docs" / "build.md").write_text("Run the build from the project root.\n", encoding="utf-8")
    before = scan(repo, "docs/old-build.md")
    after = scan(repo, "docs/build.md")
if (before, after) != (("fail", 1), ("ok", 0)):
    raise RuntimeError(f"Unexpected path check results: {before} -> {after}")
print(f"AGENTS.md path check: {before[0]} ({before[1]} failed) -> {after[0]} ({after[1]} failed)")
```

A successful run prints this line.

```text
AGENTS.md path check: fail (1 failed) -> ok (0 failed)
```
