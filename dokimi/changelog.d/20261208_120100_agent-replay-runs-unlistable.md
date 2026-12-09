### Fixed

- **`agent replay --profile toolkit-manager` refuses a pilot `runs` folder it cannot list.** The sessions were found with a glob, which gives nothing for a folder without list permission, so the archive replayed with no sessions at all. It now exits 2 with `cannot read the toolkit-manager pilot archive (ValueError)`, raised from an error that names the folder (`cannot list <dir>: <reason>`). A missing `runs` folder still has no sessions, and a `session.json` that is a directory or a dangling link still refuses the archive ([#1626](https://github.com/intel/dokimi/issues/1626)).
