### Added

- Eval judge runs warn on stderr when the judge and the answering model are one vendor family (for example Claude judging Claude). The run still proceeds. `skill novelty analyze` also warns when the extractor and the answerer share a vendor.

### Changed

- The judge and extractor warnings, newly written novelty provenance, `run_config.extractor_judge` and the judge panel's same-vendor notes identify vendors by one rule: model-name prefixes and standalone Claude CLI aliases, including Mistral model names. A name that only contains a vendor word (`magnum-opus-7b`) no longer counts as that vendor.
