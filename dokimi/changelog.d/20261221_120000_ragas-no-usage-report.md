<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval score ragas` and `answers generate --ragas` no longer let ragas report usage.** With the `ragas` extra installed, ragas posts usage analytics to its own service unless `RAGAS_DO_NOT_TRACK` is set, so a run made an outbound request besides the model calls. Dokimi now sets `RAGAS_DO_NOT_TRACK=true` for its own process before it first imports ragas, on every path that imports it. A value you set yourself is left as it is: `RAGAS_DO_NOT_TRACK=false` turns the report on (#2058).
