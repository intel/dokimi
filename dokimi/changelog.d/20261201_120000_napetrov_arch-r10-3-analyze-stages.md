### Changed

- **Internal: the novelty `analyze` pipeline runs as one helper per stage.** `_analyze` in `novelty/analyze.py` calls `_extract_and_sample`, `_verify_and_probe`, `_measure_and_judge`, `_classify_and_attribute`, `_shorten_and_confirm` and `_assemble` in the same order, and each stage passes its results on as a small typed record instead of shared locals. The `progress` writes happen where they did, so the artifacts, the partial records after a `--max-usd` stop, and the warnings are identical except `generated_at` and `git_commit`; this has no user-visible effect.
