<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo run --max-usd` exits 3 (inconclusive) when the batch budget is the only reason a cell was not started** — the finished cells keep their `result.json`, as the other spend-capped commands keep a partial output; it exited 1. A batch with a budget stop and also an error or a failed probe still exits 1, and a cell that crashed of the machinery still exits 5. A batch whose budget starts no cell keeps nothing and still exits 1.
