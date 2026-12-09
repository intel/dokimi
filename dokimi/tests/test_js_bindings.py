# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""external-content.md, legacy model IDs: in JavaScript and TypeScript a use of a declared variable with the same
name is skipped (``dokimi.external.js_bindings``). Only a use the declaration's block can see is skipped; a type
argument, JSX text and a property stay mentions."""

from __future__ import annotations

import re

import pytest

from dokimi.external.content_checks import _legacy_hits
from dokimi.external.js_bindings import js_bindings


def _bound(name: str, text: str) -> list[int]:
    """The ``o1`` occurrences, by their order in the text, that are a binding or a use of one."""
    found = list(re.finditer(r"\bo1\b", text))
    bound = js_bindings(name, text, found)
    return [n for n, m in enumerate(found) if m.start() in bound]


@pytest.mark.parametrize(("name", "text", "bound"), [
    ("a.js", "var o1 = 1;\nuse(o1);\n", [0, 1]),
    ("a.js", "const {[a[0]]: o1} = settings;\nuse(o1);\n", [0, 1]),
    ("a.js", "const {[key]: {[o1]: value}} = settings;\nuse(o1);\n", []),
    ("a.js", "for (let count = options.of, o1 = 0; count < 3; count++) consume(o1);\n", [0, 1]),
    ("a.js", "for (const o1 of items) consume(o1);\n", [0, 1]),
    ("a.ts", "const config: Pair<string, o1> = load();\nuse(o1);\n", []),
    ("a.ts", "const first = 0, o1: number = 1;\nuse(o1);\n", [0, 1]),
    ("a.ts", "const first: Map<string, Array<number>> = load(), o1 = first;\nuse(o1);\n", [0, 1]),
    ("a.ts", "const {o1}: Options = load();\nuse(o1);\n", [0, 1]),
    ("a.js", "function preview() { const o1 = 0; return o1; }\nrequest({model: o1});\n", [0, 1]),
    ("a.js", "import { o1 } from './models.js';\nfunction fade() { const o1 = 0.5; return o1; }\n"
             "client.create({model: o1});\n", [1, 2]),
    ("a.js", "const t = `${o1}`;\nconst o1 = 1;\n", [0, 1]),
    ("a.tsx", "const o1 = 0.5;\nexport const option = <option>o1</option>;\nuse(o1);\n", [0, 2]),
    ("a.jsx", "const o1 = 1;\nconst a = <p title={o1}>hi {o1} o1<br/></p>;\nconst b = <>o1</>;\nuse(o1);\n",
     [0, 1, 2, 5]),
    ("a.jsx", "const o1 = 1;\nconst a = <p o1={o1}>x</p>;\n", [0, 2]),
    ("a.js", "import { o1 } from './models.js';\nfor (const o1 of items) consume(o1);\nrequest({model: o1});\n", [1, 2]),
    ("a.js", "for (let o1 = 0; o1 < 3; o1++) { use(o1); }\nrequest({model: o1});\n", [0, 1, 2, 3]),
    ("a.js", "for (var o1 of items) {}\nuse(o1);\n", [0, 1]),
    ("a.ts", "type o1 = unknown;\nconst o1 = 1;\nlet selected: Array<o1>;\nuse(o1);\n", [1, 3]),
    ("a.ts", "const o1 = 1;\nlet selected: number\nconsume(o1);\n", [0, 1]),
    ("a.ts", "const o1 = 1;\nlet selected: Map<\n  string, number>\n= load()\nconsume(o1);\n", [0, 1]),
    ("a.js", "for (const o1 of xs) for (const item of ys) { consume(o1); }\nrequest({model: o1});\n", [0, 1]),
    ("a.tsx", "const o1 = 'gpt';\nconst [v, setV] = useState<string>(o1);\nconsole.log(o1);\n", [0, 1, 2]),
    ("a.js", "if (x) {\n  var o1 = 'a'\n}\nconsole.log(o1);\n", [0, 1]),
    ("a.js", "try { var o1 = load(); } catch (e) {}\nuse(o1);\n", [0, 1]),
    ("a.js", "function f() { var o1 = 1; }\nuse(o1);\n", [0]),
    ("a.js", "const f = () => { if (x) { var o1 = 1; } return o1; };\nuse(o1);\n", [0, 1]),
], ids=["var", "computed-key-with-index", "nested-computed-key", "classic-for-property-of", "for-of",
        "type-argument", "annotated-declarator", "nested-type-arguments", "annotated-pattern", "other-block",
        "shadowed-import", "template", "tsx-text", "jsx-text-and-expressions", "jsx-attribute-name",
        "loop-head", "loop-block", "loop-var", "same-name-type", "annotation-without-semicolon",
        "annotation-over-lines", "nested-loop", "tsx-generic-call", "var-in-if", "var-in-try", "var-in-function",
        "var-in-arrow"])
def test_a_use_counts_only_where_a_declaration_binds_it(name, text, bound):
    assert _bound(name, text) == bound


def test_jsx_text_still_reports_a_retired_model_through_the_catalog_check():
    """A retired model shown as JSX text in a bundled model picker keeps its ``legacy-model-id`` finding."""
    text = "const o1 = 0.5;\nexport const option = <option>o1</option>;\n"
    [(code, message)] = _legacy_hits("scripts/models.tsx", text)
    assert code == "legacy-model-id" and message.startswith("scripts/models.tsx line 2: model ID 'o1'")
    assert _legacy_hits("scripts/models.tsx", "const o1 = 0.5;\nfade(o1);\n") == []
