<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Removed

- **The unused `dokimi_config.v1` loader is removed.** `dokimi.repo_config` had no caller outside its own tests, so no command read a repository's `.github/dokimi/config.yaml` or `.dokimi/config.yaml`. With it go the helper modules only it used (`dokimi.repo_claims`, `dokimi.repo_links`, `dokimi.repo_glob`), `dokimi.digest_entries.target_digest` with the helpers beneath it, and the `dokimi_config` artifact kind (its `--kind` choice in the CLI). The `dokimi_config.v1` schema remains available to validate existing files. Code that imported these names must drop the import. No dokimi command wrote this kind, so the change only reaches a hand-placed `dokimi_config` file: `runs list` counts one as an unknown schema version instead of listing it, `runs show` refuses it as an unregistered kind, and a bundle whose `run.json` lists one is refused on import and export. Every other command's behaviour is unchanged.
