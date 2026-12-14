<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`report eval`, `report generate`, `report model-compare`, `report opportunities`, `report summary`: `--json`.** Each prints one `cli_output.v1` document on stdout: the payload under `data` and the files it wrote under `artifacts`. The human lines go to stderr under `--json`. Each leaf is local and makes no model call, so `cost` is zero. An input error is exit 2 and names the leaf's help step. Part of #94.
