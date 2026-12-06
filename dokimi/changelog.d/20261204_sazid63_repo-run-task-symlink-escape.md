<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Security

- **Reject task files outside the evaluation tree** — repo run and eval check refuse a task.json whose resolved path escapes the exported evaluation tree, preventing unrelated host files from entering run artifacts.
