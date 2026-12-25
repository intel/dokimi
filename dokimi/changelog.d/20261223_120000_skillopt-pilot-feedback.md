### Changed

- **SkillOpt requires the question snapshot for failed reference verdicts.** Pass the pilot's matching `questions.json` to `skill propose` with `--training-questions` alongside `--training`.

### Fixed

- **Pass failed pilot criteria to SkillOpt.** `skill propose --training-questions` supplies SkillOpt with failed reference check criteria from the matching pilot question snapshot, including failed verdicts with aggregates of 80 or higher.
