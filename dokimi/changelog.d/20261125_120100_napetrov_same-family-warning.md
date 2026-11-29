### Added

- Eval judge runs warn on stderr when the judge and the answering model are one vendor family (for example Claude judging Claude). The run still proceeds. `skill novelty analyze` also warns when the extractor and the answerer share a vendor.

### Changed

- Identity helpers (`model_identity`, `same_model`, `same_evaluator`, `warn_judge_independence`) move to `dokimi.model_identity`; `dokimi.utils` re-exports them. No change to vendor matching.
