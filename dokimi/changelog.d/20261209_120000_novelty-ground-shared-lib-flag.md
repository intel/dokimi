<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill novelty ground` names `--shared-lib` in the error for a shared-library pattern** — a `--shared-lib` pattern that matched no file, or had to list a directory that cannot be listed, was refused with `--library '<pattern>' ...`, a flag the command does not have (the parser refuses it). Both messages now name `--shared-lib`; a `--header` pattern still names `--header`.
