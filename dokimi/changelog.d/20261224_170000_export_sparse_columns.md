<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Parquet and Hugging Face exports keep columns that first appear after the first row.** Missing values are null. A column whose non-null values mix incompatible scalars (for example an integer and a string, or a boolean with either) is stored as JSON strings: each non-null value is `json.dumps(..., ensure_ascii=False)`, and nulls stay null. Compatible columns stay typed, including mixed integers and floats. Rerun `data export` on the original artifact to recover omitted columns (#2330).
