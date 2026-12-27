### Changed

- **`scorecard build` says on Action 8 what a training-only Choice scan measured** — with training answers and no web scan the row read `No evidence supplied`; it now reads, for example, `Web scan not run; training-only scan: Choice 5.2, 90/90 answers` (`no Choice value` when the training score has none) and links the Choice record. Its status stays NOT RUN, and the badge, `choice`, levels and release flag are unchanged.
