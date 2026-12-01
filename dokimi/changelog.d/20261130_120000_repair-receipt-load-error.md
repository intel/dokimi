<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`catalog repair-receipt` counts a skill that failed to load as a `load-error` row.** A skill whose report row has an `error` and no findings gave no row, so fixing the load failure showed nothing in the receipt; it is now one `error` row with the code `load-error` that the edit clears (or adds). A report whose `error` is not a string is refused as not a `catalog check` report. Receipts made before this change differ on such skills.
