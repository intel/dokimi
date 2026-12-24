# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Package the fictional ParcelBridge example from the product skill walkthrough."""

from __future__ import annotations

import re
from io import BytesIO
from zipfile import ZipFile, ZipInfo

ASSET_PATH = "assets/parcelbridge-example.zip"
README = """<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# ParcelBridge example

ParcelBridge is a fictional shipping API. The skill and development evals in
this archive come from Dokimi's "Create and evaluate a product skill" walkthrough.

Install Dokimi using the [product skill guide](https://intel.github.io/dokimi/start/product-skill/).
Extract the archive outside the Dokimi checkout, open a terminal in the
`parcelbridge-example` directory, and run these offline checks.

```bash
dokimi skill check --root . parcelbridge --strict
dokimi eval import evals.json --out questions.json
dokimi eval leak skills/parcelbridge questions.json

dokimi skill pilot --skill skills/parcelbridge --questions questions.json --model openai/gpt-4.1-mini --judge anthropic/claude-sonnet-4-6 --out-dir results/pilot
```

The import writes three questions with six judge criteria to `questions.json`.
The pilot plans six answers and 24 judge requests. These commands make no
model calls. The preview leaves `results/pilot` unused.
"""


def _guide_block(guide: str, language: str) -> str:
    blocks = re.findall(rf"^```{language}\n(.*?)^```[ \t]*$", guide, re.MULTILINE | re.DOTALL)
    if len(blocks) != 1 or not blocks[0].strip():
        raise ValueError(f"docs/start/create-skill.md must contain exactly one nonempty {language} example block")
    return blocks[0]


def example_zip(guide: str) -> bytes:
    """Build the archive with fixed paths, timestamps, and file modes."""
    members = {
        "README.md": README,
        "evals.json": _guide_block(guide, "json"),
        "skills/parcelbridge/SKILL.md": _guide_block(guide, "markdown"),
    }
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for path, content in members.items():
            info = ZipInfo(f"parcelbridge-example/{path}")
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    return output.getvalue()
