### Fixed

- **`skill novelty view` refuses an `--atoms` file from another revision.** An atoms file whose `bundle.measured_digest` differs from the novelty artifact's `artifact.ref_digest` now exits 2 and names both digests; before, only a run with `--atom-verdicts` checked it. The sweep guide in `docs/skill-novelty.md` now says the summary's first line is the count and spend and the second line holds the known and new shares. (#1305, #PR_NUMBER)
