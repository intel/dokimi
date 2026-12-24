<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Parquet and Hugging Face exports keep columns that first appear after the first row.** Missing values are null. Rerun `data export` on the original artifact to recover omitted columns (#2330).
