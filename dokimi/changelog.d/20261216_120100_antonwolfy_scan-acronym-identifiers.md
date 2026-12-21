<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` checks a CamelCase name that starts with an acronym and has one word after it as an identifier.** A code span such as `` `MKLMemory` ``, `` `HTTPServer` ``, `` `XMLParser` `` or `` `IOBase` `` (three or more capitals, the last starting a word of two or more lowercase letters) is now an `identifier` claim, `ok` when a tracked non-doc file has it, else `fail` (`unresolved_identifier` under the default `identifiers` setting); a Python builtin of that shape, such as `` `IOError` ``, is `ok_builtin`. A repository with `identifiers = "fail"` can see a new failure. Plural acronyms such as `` `CPUs` ``, `` `URLs` `` and `` `TODOs` `` stay plain text (#2075).
