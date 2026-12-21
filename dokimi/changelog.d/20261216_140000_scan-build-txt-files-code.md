<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` reads `meson_options.txt` and the `.txt` files pip reads as code, not as docs** — a name only `meson_options.txt` spelt (the choices of a `combo` option, such as `intel_thread`) failed under `identifiers = "fail"` while the same file named `meson.options` found it; a `.txt` file whose name ends with `requirements.txt` in any case (`dev-requirements.txt`, `ci/test-requirements.txt`), `constraints.txt` and a `.txt` file in a `requirements/` directory now count as code beside `requirements-dev.txt` and `CMakeLists.txt`, while `LICENSE.txt`, `NOTES.txt` and `docs/system-requirements.md` stay docs.
