### Fixed

- **`report model-compare`** counts a question as common only when its text is the same in
  every run that records text (also with `--pool-replicates`); an id reused for a different
  question is left out (#1308).
- **`report generate`** groups `Performance by Topic/Persona` by the `topics` and `personas`
  of the question file, as `topic / persona`, instead of one `unknown` row (#1308).
