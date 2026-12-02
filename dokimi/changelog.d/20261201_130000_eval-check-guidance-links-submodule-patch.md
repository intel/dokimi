### Fixed

- **`eval check` warns about guidance matches that are not files, and names a submodule behind a missing patch.** A guidance glob match that links to a directory or into a link loop is reported as `guidance file not scanned`, as `repo scan` does (#1304). At `<dir>@HEAD`, a patch below a submodule says that the submodule's contents are not part of the commit.
