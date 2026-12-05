### Changed

- **The evaluation pipeline's `run` is split into phase helpers.** No output, flag or file changes. The question-set helpers `resolve_questions_from_path`, `compute_question_set_hash` and `load_questions_payload` now live in `dokimi.orchestrator.question_sets`; they are still importable from `dokimi.orchestrator.pipeline`.
