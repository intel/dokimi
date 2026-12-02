<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`defaults.skills` globs of a repository config refuse a directory they cannot list** — `RepoConfig.subjects` expanded the globs without `strict=True`, so a directory it could not list (mode `0o111`) matched nothing and its skills were left out of the subject list, with or without hashes. It now raises `ConfigError` naming the directory and the OS reason, as the suite globs do. A glob whose directories can all be listed gives the same subjects. A literal segment such as `packs/a` is matched against the listing of `packs`, so it is refused too.
