### Changed

- **A bare name's reason names the match nearest its line.** `repo scan` orders the files that share a bare name: first one under a directory another code span of the same list item names, then the one that shares the most leading directories with the guidance file (a match under its own directory shares all of them), then path order. `bare name; N match(es), e.g. <match>` names the first, not the first in path order, so `.github/AGENTS.md` naming `` `ISSUE_TEMPLATE/` `` and `` `config.yml` `` reads `.github/ISSUE_TEMPLATE/config.yml`, not `ci/config.yml`. Statuses and counts do not change without `--baseline`.
- **`repo scan --baseline` fails a bare name whose meant file was deleted.** A bare name the baseline resolved to a `match` that the tree no longer holds, while it still resolves through another file of that name (`config.yml` after `.github/ISSUE_TEMPLATE/config.yml` is deleted and `ci/config.yml` remains), is now `fail_regressed`, so `--fail-on fail` exits 1 and the `baseline` block counts it under `new`; its `why` names both files. A name or suffix guess that had one match at the baseline is not read this way, and a baseline report written before `match` existed turns nothing.

### Added

- **A `match` field on a bare-name claim.** The claim of a bare name that resolved to a file or directory carries its tree path in `match` (`repo_readiness.v1`, optional). A `fail_regressed` claim keeps the baseline's file there, so a report used as the next baseline holds the claim known while that file is gone.
