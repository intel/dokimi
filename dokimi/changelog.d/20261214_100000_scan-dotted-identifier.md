<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks a backticked dotted name `pkg.name` whose first segment is a package of the tree** (#1922) — a span such as `pkg.is_patched`, `pkg.is_patched()` or `pkg.sub.is_patched` gave no claim, so `identifiers = "fail"` passed a function the code had renamed. When the first segment is a top-level package or module of the tree (`pkg/__init__.py` or `pkg.py`), the module part is resolved against the tree and the last segment is checked as an identifier. A module part the tree lacks (`pkg.gone.is_patched`) is `fail`, with the two paths tried. A name the tree holds whole as a module (`pkg.sub`) is `ok`. Any other first segment (`github.head_ref`, `os.path.join`) and a package under `src/` still give no claim. A segment may be non-ASCII (`pkg.café_name`). A subpackage may be a tracked directory with no `__init__.py`, and a module may be a `.pyi` or `.pyx` file. A dotted name that starts at a package keeps `fail` under the default `identifiers = "unresolved"`; one that starts at a top-level module (`app.log` next to `app.py`) is `unresolved_identifier` there, as a bare name is. A file named as the dotted text does not make it `ok_stem`. A name whose first segment is a declared dependency and whose last segment is a common file extension (`gunicorn.conf`) gives no claim. The word list of the tree for the identifier check joins a combining mark to its word, and not a separator such as `·`.
