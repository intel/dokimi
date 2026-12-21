<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Beacon queue support brief

Source: [Beacon v1 support interview](../notes.md).

For developers who operate a Beacon worker, recover a timed-out job according
to its lease state. A status-only request belongs to the status workflow.

Open question: How does a worker recover if the lease ID is lost?
