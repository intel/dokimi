<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan`: a link whose scheme is escaped or entity-encoded is a link to another site.** The scan tested the target as written against a URI scheme, so `[a](https\://docs.acme.dev/x)` and `[b](https&#58;//docs.acme.dev/x)` were read as relative paths and gave `link` claims `fail` (`https\:/docs.acme.dev/x does not exist`, `https& does not exist`). It now decodes the target's backslash escapes and character references (decimal, hexadecimal and named, `&colon;` too) as CommonMark does before it reads it, so such a link gets no claim, as with a plain `https://`, `mailto\:` is skipped as `mailto:` is, and an escape in a relative target is decoded too (`docs/guide\.md` checks `docs/guide.md`). `https%3A//x` stays a relative path, since CommonMark does not decode a percent escape. `repo scan --online` and `catalog check --online` use the same decoder, and so do the skill checks where they read whether a link goes to a URL, so a code span that is the label of such a link is its text there, not a bundled file, and `catalog check` gives no `link-missing` warning for `[the docs](https&#58;//acme.dev/x)`. A repository whose guidance holds such a link now has fewer `fail` claims, so `--fail-on fail` may exit 0 where it exited 1, and a `--baseline` comparison against a report of an earlier version counts the claim that failed there as `fixed` and lists it as `gone` (#2278).
