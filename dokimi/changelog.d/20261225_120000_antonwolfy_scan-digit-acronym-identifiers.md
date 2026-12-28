<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks a CamelCase name whose leading acronym holds a digit as an identifier.** A code span such as `` `UTF8String` ``, `` `HTTP2Server` ``, `` `X509Name` `` or `` `D3DDevice` `` gave no claim, so its rename passed under `identifiers = "fail"`. It is now an `identifier` claim, `ok` when a tracked non-doc file has it, else `fail` (`unresolved_identifier` under the default `identifiers` setting). A short form such as `` `A4Paper` `` or `` `S3Bucket` `` has the same shape and is a claim too. A repository with `identifiers = "fail"` can see a new failure; an `[[ignore]]` entry in `scan.toml` settles a name the tree does not hold. `` `UTF8` `` and `` `SHA256` `` stay ALL_CAPS claims, and `` `X86` ``, `` `H2O` ``, `` `UTF8s` `` and `` `MP3s` `` stay plain text (#2138).
