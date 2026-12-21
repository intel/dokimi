<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` reads an `[[unscanned]]` table in `scan.toml`, and each doc of `referenced_unscanned` carries the counts it would give** — an entry (`path`, an fnmatch on the tree path; a required `reason`) acknowledges a doc the guidance names and the scan does not read, or an instruction file of the `instruction file not scanned` warning, that the repository leaves out on purpose. The doc keeps its `referenced_unscanned` entry with the reason as `acknowledged` and leaves the `named by the guidance, not scanned` line and the `referenced-unscanned` finding (the `::notice` of `repo-eval.yml`); the instruction file's warning is dropped; `scan_config.unscanned` lists each entry with the files it `matched`, and the text output prints `acknowledged in .github/dokimi/scan.toml, not scanned: CHANGELOG.md`. Each listed doc also has `counts`, the claims it gives when scanned as an `also_scan` doc, in no total; a doc with no claim leaves the notice without an entry. An entry that matches no file is an `info` finding `unused_unscanned`, and one whose docs now give no `fail` and no open `unresolved` claim an `info` finding `stale_unscanned`. A `scan.toml` with this table was refused before (`unknown key(s) unscanned`, the scan `incomplete`); an entry without a `reason` or with an unknown key is an error of the file, as for `[[ignore]]`. No count, status or exit code changes (#1753).
