### Fixed

- **`eval check` at `<dir>@rev` refuses a patch link that ends at a directory or submodule.** A `setup_patch`, `setup_patches` or `review_patch` entry committed as a symlink to a directory, a gitlink or nothing was counted as a file at a revision, while the working tree said `patch file does not exist`. Both sources now give the working tree's verdict (#1300). A link loop as the manifest, the image Dockerfile or a built-in grader's data file is reported as a missing file instead of aborting `eval check`.
