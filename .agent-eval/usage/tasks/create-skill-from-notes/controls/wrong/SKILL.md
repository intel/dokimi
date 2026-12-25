---
name: beacon-lease
description: Recover a timed-out Beacon v1 queue job as a developer operating a worker.
---

<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Recover processing

- Active lease: retry the same job with a new lease ID.
- Expired lease: reuse the original lease before processing the job.
- Status only: perform a read-only lookup through the status endpoint.
  Leave the lease unchanged and avoid retrying processing.
