<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks a bold file name at the head of a task-list item (`- [ ] **build.sh** - the build script`) and of a list item in a block quote (`> - **build.sh**`) as a path, as it does in any other list item.** Such a name gave no claim, so deleting the file passed. A scan of an unchanged repository can therefore find more `path` claims than before, and one whose file was moved or deleted is `fail` or `unresolved`, so a `--fail-on fail` run or a `--baseline` comparison can turn red with no change in the repository: fix the stale name in the guidance file, or save a new baseline. The checkbox is `[ ]`, `[x]` or `[X]` with a space after it. A list item in a block quote also has its parent items now, so a bare name nested under an item that names a directory (``> - `recipe/` `` then ``>   - `build.sh` ``) is read in that directory, in a code span as in bold: `ok` there, else `fail`, where a code span was `ok_basename` for a file of that name anywhere, or `unresolved`. An ordered item that opens a block quote right after a line of text (`text` then `> 2. **build.sh**`) is an item, and its name is read, and so is one right after a reference definition or an HTML block that starts on a line of its own. A bold name that the next line of its item underlines (`- **build.sh**` then `  ---`) is a heading and gives no claim any more (#2266).
