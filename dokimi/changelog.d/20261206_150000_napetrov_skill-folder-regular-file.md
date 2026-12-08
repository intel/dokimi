### Fixed

- **The content check reads a folder whose only `SKILL.md` is a directory**, as the command and script checks already did. Only a regular `SKILL.md` file makes a folder another skill, so the three checks now agree on the same tree. Before, the content check skipped the files of such a folder as if they belonged to another skill. A skill with such a folder inside may therefore get content findings it did not get before, from the files in that folder.
