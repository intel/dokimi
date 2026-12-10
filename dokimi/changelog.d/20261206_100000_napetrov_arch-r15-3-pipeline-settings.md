<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`EvaluationPipeline` takes the run's inputs only as `settings=EvaluationSettings(...)`.** The Python API no longer accepts the fields as keyword or positional arguments: `EvaluationPipeline(product="lib", output_dir=out, description="d")` now raises `TypeError`, and the same run is `EvaluationPipeline(settings=EvaluationSettings(product="lib", output_dir=out, description="d"))`. The `EvaluationSettings` fields, their defaults and the refusal for a run with neither `repo` nor `description` are unchanged; the CLI (`evaluate`, `benchmark run`, `orchestrate`) is unchanged. Scripts that build the pipeline directly move their arguments into `EvaluationSettings(...)`.
