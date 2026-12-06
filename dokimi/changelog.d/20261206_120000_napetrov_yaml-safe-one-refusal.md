<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A deeply nested repo config is a config error naming the file, not a traceback** — a
  `dokimi_config.v1` file nested past the recursion limit (`x: [[[[…`) escaped `repo_config.load`
  as a `RecursionError`. The two no-alias YAML loaders (the repo config's and the task frontmatter's)
  are one helper now, `dokimi.yaml_safe.load_no_alias_yaml`, which raises one `YamlRefused` for an
  alias and for nesting too deep to load. `repo_config.load` reports it as a `ConfigError` naming the
  file, as it already did for an alias. An alias in task frontmatter or a catalog file keeps its
  wording; a YAML file nested too deeply to load now reads `not valid YAML: … nested too deeply to load`
  (a catalog file, a `task.yaml`) where it said `maximum recursion depth exceeded`.
