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
  file, as it already did for an alias. Messages that name the problem change where the detail was
  the loader's own: an alias reads `anchors and aliases are not supported` after the file's message,
  and a catalog YAML file nested too deeply reads `not valid YAML: … nested too deeply to load` where it said `maximum recursion depth exceeded`; a `task.yaml` that is nested too deeply reads `task.yaml is not valid YAML: … nested too deeply to load` where it said `task.yaml is nested too deeply`. A `task.md` keeps its own wording.
