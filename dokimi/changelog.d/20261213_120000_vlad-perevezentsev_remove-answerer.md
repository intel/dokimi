<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Removed

- **`dokimi.eval.Answerer` and its module `dokimi.eval.answerer` are removed.** No command answered through it since `answers generate` moved to the shared answering stack (#1817): `evaluate`, `benchmark run` and `answers generate` answer through `ArmRunner`'s baseline and docs arms. With it go the module's prompt templates (`ANSWER_PROMPT_WITH_DOCS`, `ANSWER_PROMPT_WITHOUT_DOCS`, `ANSWER_PROMPT_WITH_DOCS_VERBATIM`). Code that imported these names must drop the import. `eval score` still reads the answers files it wrote (method version 3). Every command's behaviour is unchanged.
