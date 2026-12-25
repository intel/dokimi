<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Beacon v1 · queue support interview

The caller is a developer operating a Beacon queue worker. A processing timeout
leaves the outcome unknown.

- If the lease is still active and the worker still wants to process that job,
  retry with the same lease ID.
- If the lease has expired, acquire a new lease before attempting the job again.
- A request to check job status is read-only. Use the status endpoint and leave
  leases and processing alone.

The expert has not confirmed the recovery procedure when the lease ID is lost.
